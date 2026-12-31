"""기상청 단기예보를 받아 site/forecast.json 을 만든다. 인증키는 환경변수 KMA_KEY."""
import json, math, os, re, shutil, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

API = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getVilageFcst"
KST = timezone(timedelta(hours=9))
FIELDS = ["precipitation", "precipitation_probability", "wind_speed_10m", "temperature_2m", "relative_humidity_2m"]


def to_grid(lat, lon):
    """위경도 -> 기상청 격자(nx, ny). 기상청이 공개한 람베르트 정각원추도법."""
    re_, grid, rad = 6371.00877, 5.0, math.pi / 180
    slat1, slat2, olon, olat = 30 * rad, 60 * rad, 126 * rad, 38 * rad
    r = re_ / grid
    sn = math.log(math.cos(slat1) / math.cos(slat2)) / math.log(
        math.tan(math.pi / 4 + slat2 / 2) / math.tan(math.pi / 4 + slat1 / 2))
    sf = math.tan(math.pi / 4 + slat1 / 2) ** sn * math.cos(slat1) / sn
    ro = r * sf / math.tan(math.pi / 4 + olat / 2) ** sn
    ra = r * sf / math.tan(math.pi / 4 + lat * rad / 2) ** sn
    theta = (lon * rad - olon) * sn
    return int(ra * math.sin(theta) + 43 + 0.5), int(ro - ra * math.cos(theta) + 136 + 0.5)


def base_time(now):
    """발표(02시부터 3시간 간격) 후 15분이 지난 가장 최근 회차."""
    t = now - timedelta(minutes=15)
    while t.hour % 3 != 2:
        t -= timedelta(hours=1)
    return t.strftime("%Y%m%d"), t.strftime("%H00")


def amount(text):
    """'강수없음', '1mm 미만', '3.0mm', '30.0~50.0mm', '50.0mm 이상' -> mm"""
    if "없음" in text:
        return 0.0
    if "미만" in text:
        return 0.5
    found = re.search(r"\d+(\.\d+)?", text)
    if not found:
        raise ValueError("알 수 없는 강수량 표현: " + text)
    return float(found.group())


def build_series(items):
    """응답 항목 목록 -> {시각: {항목: 값}}. 1시간 간격이 끊기기 전까지만 쓴다."""
    names = {"PCP": "precipitation", "POP": "precipitation_probability", "WSD": "wind_speed_10m",
             "TMP": "temperature_2m", "REH": "relative_humidity_2m"}
    rows = {}
    for it in items:
        key = names.get(it["category"])
        if key:
            d, t = it["fcstDate"], it["fcstTime"]
            stamp = f"{d[:4]}-{d[4:6]}-{d[6:]}T{t[:2]}:00"
            value = it["fcstValue"]
            rows.setdefault(stamp, {})[key] = amount(value) if key == "precipitation" else float(value)
    out, prev = {}, None
    for stamp in sorted(rows):
        now = datetime.fromisoformat(stamp)
        if (prev and now - prev != timedelta(hours=1)) or len(rows[stamp]) < len(FIELDS):
            break
        out[stamp], prev = rows[stamp], now
    return out


def to_arrays(series):
    """화면은 'i시~i+1시의 비 = i+1번 값'으로 읽는다. 기상청 시각 표기가 어느 쪽이든
    놓치지 않도록 앞뒤 시각 중 큰 값을 넣는다."""
    times = sorted(series)
    out = {"time": times}
    for f in FIELDS:
        values = [series[t][f] for t in times]
        if f == "precipitation":
            out["precipitation_raw"] = values  # 병 알림의 비 합계와 다음 회차 이어받기용
        if f.startswith("precipitation"):
            values = [max(values[max(i - 1, 0)], v) for i, v in enumerate(values)]
        out[f] = values
    return out


def request(key, nx, ny, date, hour):
    query = urllib.parse.urlencode({"pageNo": 1, "numOfRows": 2000, "dataType": "JSON",
                                    "base_date": date, "base_time": hour, "nx": nx, "ny": ny})
    encoded = key if "%" in key else urllib.parse.quote(key, safe="")
    for attempt in range(4):
        try:
            with urllib.request.urlopen(f"{API}?serviceKey={encoded}&{query}", timeout=30) as res:
                body = res.read().decode("utf-8")
            data = json.loads(body)["response"]
            if data["header"]["resultCode"] != "00":
                raise RuntimeError(data["header"]["resultMsg"])
            return data["body"]["items"]["item"]
        except Exception as e:  # 주소에 인증키가 있으므로 주소는 출력하지 않는다
            reason = type(e).__name__ + " " + str(getattr(e, "code", ""))
            if isinstance(e, RuntimeError):
                reason = str(e)
            elif isinstance(e, json.JSONDecodeError):
                found = re.search(r"<(?:returnAuthMsg|errMsg)>([^<]+)<", body)
                reason = found.group(1) if found else "JSON이 아닌 응답"
            print(f"  시도 {attempt + 1} 실패: {reason}", flush=True)
            time.sleep(5 * (attempt + 1))
    sys.exit("기상청 예보를 받지 못했습니다. 이전에 올린 예보가 그대로 유지됩니다.")


def main():
    key = os.environ.get("KMA_KEY", "").strip()
    if not key:
        sys.exit("KMA_KEY 비밀값이 없습니다.")
    html = open("index.html", encoding="utf-8").read()
    block = re.search(r"const REGIONS = \[(.*?)\n\];", html, re.S).group(1)
    regions = [(n, float(a), float(b)) for n, a, b in re.findall(r'\["([^"]+)",([\d.]+),([\d.]+)\]', block)]

    # 직전에 올린 예보: 지난 몇 시간을 이어받고, 새로 못 받으면 그대로 다시 올린다
    last = None
    url = os.environ.get("SITE_URL")
    if url:
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/forecast.json", timeout=20) as res:
                last = json.load(res)
        except Exception:
            print("이전 예보 없음")

    try:
        result = build(key, regions, last["places"] if last else {})
    except SystemExit as failed:
        if not last:
            raise
        # 발표 시각(issued)은 그대로라, 오래되면 화면에 경고가 뜬다
        print(f"::warning::{failed} 직전 예보를 그대로 두고 화면만 올립니다.")
        result = last

    os.makedirs("site", exist_ok=True)
    shutil.copy("og.png", "site/og.png")  # 링크 공유 썸네일
    with open("site/forecast.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))


def build(key, regions, old):
    """지역별 새 예보를 받아 forecast.json 내용을 만든다. old 는 직전 예보의 지역별 값."""
    now = datetime.now(KST)
    date, hour = base_time(now)
    keep_from = (now - timedelta(hours=48)).strftime("%Y-%m-%dT%H:00")
    cache, places = {}, {}
    for name, lat, lon in regions:
        grid = to_grid(lat, lon)
        if grid not in cache:
            cache[grid] = build_series(request(key, *grid, date, hour))
        series = cache[grid]
        if len(series) < 24:
            sys.exit(f"{name}: 예보가 {len(series)}시간뿐이라 올리지 않습니다.")
        prev = old.get(name)
        past = {}
        if prev:
            for i, t in enumerate(prev["time"]):
                if keep_from <= t < min(series):
                    past[t] = {f: prev[f][i] for f in FIELDS}
                    # 늘려 잡기 전 값을 이어받아야 회차마다 비가 번지지 않는다
                    past[t]["precipitation"] = prev.get("precipitation_raw", prev["precipitation"])[i]
        places[name] = to_arrays({**past, **series})
        print(f"{name} 격자 {grid}: {len(series)}시간")

    return {"issued": f"{date[:4]}-{date[4:6]}-{date[6:]}T{hour[:2]}:00", "places": places}


if __name__ == "__main__":
    main()
