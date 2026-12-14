"""地番の位置検索と、土砂災害警戒区域の判定。

判定の手順（区域タイルの色、筆の内側の調べ方、特別警戒区域を優先すること）は
ハザード自動判定ツール（別フォルダ sanrin-tool）と同じです。
sanrin-tool のファイルは読み取るだけで、書き換えません。
地番の手元データも、そのフォルダの data/parcels を参照します。
"""

from __future__ import annotations

import functools
import io
import json
import math
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from PIL import Image

USER_AGENT = "sanrin-sihoushosi-quote/1.0 (local streamlit)"
GSI_URL = "https://msearch.gsi.go.jp/address-search/AddressSearch"
GEONEX_LOOKUP_URL = "https://geonex-maps.com/lookup"
GEONEX_API_URL = "https://geonex-maps.com/api"
GEOLONIA_TOWN_URL = "https://japanese-addresses-v2.geoloniamaps.com/api/ja"
GEONEX_API_KEY = "ab5eddf53320d70f0cf0c908d6b69e9179e14296752eb226c699fcbd6fa8874e"

_KANA_ROWS = (
    ("あ", "ぁあぃいぅうぇえぉお"),
    ("か", "かがきぎくぐけげこご"),
    ("さ", "さざしじすずせぜそぞ"),
    ("た", "ただちぢっつづてでとど"),
    ("な", "なにぬねの"),
    ("は", "はばぱひびぴふぶぷへべぺほぼぽ"),
    ("ま", "まみむめも"),
    ("や", "ゃやゅゆょよ"),
    ("ら", "らりるれろ"),
    ("わ", "ゎわゐゑをん"),
)
_GOJUON_RANK = {
    char: index
    for index, char in enumerate("".join(chars for _, chars in _KANA_ROWS) + "ー・")
}
_DIGITS = "0123456789０１２３４５６７８９"
_CHIBAN_TAIL = re.compile(r"[0-9０-９]+(?:[-－−ー‐―][0-9０-９]+)*")
_KANJI_DIGITS = {"〇": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_LOCATION_PATTERNS = (
    r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)",
    r"@(-?\d+\.\d+),(-?\d+\.\d+)",
    r"#\d+(?:\.\d+)?/(-?\d+\.\d+)/(-?\d+\.\d+)",
    r"[?&]lat=(-?\d+\.\d+)&(?:lon|lng)=(-?\d+\.\d+)",
    r"[?&](?:ll|q|query|center)=(-?\d+\.\d+)(?:,|%2C)(-?\d+\.\d+)",
    r"(-?\d+\.\d+)\s*[,\s]\s*(-?\d+\.\d+)",
)
HAZARD_LAYERS = (
    ("土石流", "05_dosekiryukeikaikuiki"),
    ("急傾斜地の崩壊", "05_kyukeishakeikaikuiki"),
    ("地すべり", "05_jisuberikeikaikuiki"),
)
HAZARD_ZOOM = 17
CHIBAN_LIMIT = 30


def parcel_data_dir() -> str:
    """登記所備付地図の索引。環境変数、隣の sanrin-tool、このフォルダの順に探す。"""
    configured = os.environ.get("SANRIN_PARCEL_DIR", "").strip()
    if configured:
        return configured
    sibling = os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sanrin-tool", "data", "parcels")
    )
    if os.path.isdir(sibling):
        return sibling
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "parcels")


_PARCEL_DIR = parcel_data_dir()


def _ttl_cache(seconds: int):
    """引数ごとに、決めた秒数だけ結果を覚える。切れたあとは取り直す。"""

    def decorator(func):
        stored: dict = {}

        def wrapper(*args):
            now = time.monotonic()
            hit = stored.get(args)
            if hit is not None and now - hit[0] < seconds:
                return hit[1]
            value = func(*args)
            stored[args] = (now, value)
            return value

        def cache_clear() -> None:
            stored.clear()

        wrapper.cache_clear = cache_clear
        return wrapper

    return decorator


class GeocodeError(Exception):
    """住所から座標を取得できなかったときに使う。"""


def _compact(text: str) -> str:
    return "".join(text.split())


def _fetch_json(url: str):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise GeocodeError(
            f"位置情報サービスがエラーを返しました（HTTP {exc.code}）。しばらく待ってから再度お試しください。"
        ) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise GeocodeError(
            "位置情報サービスに接続できませんでした。ネットワークを確認して再度お試しください。"
        ) from exc
    except json.JSONDecodeError as exc:
        raise GeocodeError("位置情報サービスの応答を読み取れませんでした。") from exc


def _point_from_parcel_page(page_url: str) -> tuple[float, float] | None:
    """地番ページのリダイレクト先から、筆の代表点（緯度, 経度）を読む。"""

    class _StopRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_StopRedirect)
    request = urllib.request.Request(page_url, headers={"User-Agent": USER_AGENT})
    try:
        with opener.open(request, timeout=20) as response:
            final_url = response.geturl()
    except urllib.error.HTTPError as exc:
        if exc.code not in {301, 302, 303, 307, 308}:
            return None
        location = exc.headers.get("Location")
        if not location:
            return None
        final_url = urllib.parse.urljoin(page_url, location)
    except (urllib.error.URLError, TimeoutError):
        return None

    query = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)
    try:
        if "selpt" in query:
            lon_text, lat_text = query["selpt"][0].split(",")
            return float(lat_text), float(lon_text)
        if "fbbox" in query:
            lon1, lat1, lon2, lat2 = (float(value) for value in query["fbbox"][0].split(","))
            return (lat1 + lat2) / 2, (lon1 + lon2) / 2
    except (ValueError, IndexError):
        return None
    return None


def _geolonia_city_name(city: dict) -> str:
    name = (city.get("city") or "").strip()
    ward = (city.get("ward") or "").strip()
    county = (city.get("county") or "").strip()
    if ward:
        return f"{name}{ward}"
    if county:
        return f"{county}{name}"
    return name


def _read_json(url: str):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


@functools.lru_cache(maxsize=256)
def _geolonia_directory() -> dict:
    """登記所の一覧が取れないとき、住所データから都道府県と市区町村を組み立てる。"""
    try:
        payload = _read_json(f"{GEOLONIA_TOWN_URL}.json")
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeError) as exc:
        raise GeocodeError("住所の一覧を取得できませんでした。") from exc
    prefectures = []
    cities: dict[str, list[dict]] = {}
    for row in payload.get("data") or []:
        name = (row.get("pref") or "").strip()
        code = str(row.get("code") or name)
        if not name:
            continue
        prefectures.append({"code": code, "name": name})
        city_rows = []
        for city in row.get("cities") or []:
            city_name = _geolonia_city_name(city)
            if not city_name:
                continue
            city_rows.append({"code": str(city.get("code") or city_name), "name": city_name})
        cities[name] = city_rows
    if not prefectures:
        raise GeocodeError("住所の一覧を取得できませんでした。")
    return {"prefectures": prefectures, "cities": cities}


@functools.lru_cache(maxsize=256)
def _address_prefectures() -> list[dict]:
    payload = _fetch_geonex_api("/cascade/prefectures")
    items = []
    if isinstance(payload, dict):
        items = [
            {"code": str(item["code"]), "name": item["name"]}
            for item in payload.get("prefectures") or []
            if item.get("name") and item.get("code")
        ]
    if not items:
        items = _geolonia_directory()["prefectures"]
    if not items:
        raise GeocodeError("都道府県の一覧を取得できませんでした。")
    return items


@functools.lru_cache(maxsize=256)
def _address_cities(pref_code: str, pref_name: str) -> list[dict]:
    payload = _fetch_geonex_api(f"/cascade/cities?pref_code={urllib.parse.quote(pref_code)}")
    items = []
    if isinstance(payload, dict):
        items = [
            {"code": str(item["code"]), "name": item["name"]}
            for item in payload.get("cities") or []
            if item.get("name") and item.get("code")
        ]
    if not items:
        items = _geolonia_directory()["cities"].get(pref_name) or []
    if not items:
        raise GeocodeError("市区町村の一覧を取得できませんでした。")
    return items


def _town_names_from_rows(rows: list) -> list[str]:
    """町名（大字・町）の一覧を作る。

    住所データに大字・町の行がある場合は、小字だけの行（甑島の「阿母」「芦浜」など）を除く。
    """
    dicts = [item for item in rows if isinstance(item, dict)]
    has_town_rows = any(item.get("name") or item.get("oaza_cho") for item in dicts)
    names = []
    seen = set()
    for item in dicts:
        name = (item.get("name") or item.get("oaza_cho") or "").strip()
        if not name and not has_town_rows:
            name = (item.get("koaza") or "").strip()
        if not name or name == "（地区なし）" or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


@functools.lru_cache(maxsize=256)
def _geolonia_towns(prefecture_name: str, city_name: str) -> list[str]:
    """住所データから町名（大字・町）の一覧を取る。小字だけの行は含めない。"""
    path = f"{urllib.parse.quote(prefecture_name)}/{urllib.parse.quote(city_name)}.json"
    try:
        payload = _read_json(f"{GEOLONIA_TOWN_URL}/{path}")
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeError) as exc:
        raise GeocodeError("町名の一覧を取得できませんでした。") from exc
    names = _town_names_from_rows(payload.get("data") or [])
    if not names:
        raise GeocodeError("町名の一覧を取得できませんでした。")
    return names


@functools.lru_cache(maxsize=256)
def _address_towns(city_code: str, prefecture_name: str, city_name: str) -> list[str]:
    """町名の一覧。geonex が使えないときは住所データ（大字・町のみ）で代用する。"""
    payload = _fetch_geonex_api(f"/cascade/oaza?city_code={urllib.parse.quote(city_code)}")
    names = _town_names_from_rows(payload.get("oaza") or []) if isinstance(payload, dict) else []
    if not names:
        names = _geolonia_towns(prefecture_name, city_name)
    if not names:
        raise GeocodeError("町名の一覧を取得できませんでした。")
    return names


@functools.lru_cache(maxsize=256)
def _area_readings() -> dict:
    """都道府県と市区町村の読み。市区町村名は登記所データの表記に合わせる。"""
    request = urllib.request.Request(
        f"{GEOLONIA_TOWN_URL}.json",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeError):
        return {"prefectures": {}, "cities": {}}
    prefectures = {}
    cities: dict[str, dict[str, str]] = {}
    for row in payload.get("data") or []:
        prefecture_name = (row.get("pref") or "").strip()
        prefecture_kana = (row.get("pref_k") or "").strip()
        if prefecture_name and prefecture_kana:
            prefectures[prefecture_name] = prefecture_kana
        city_readings = {}
        for city in row.get("cities") or []:
            name = (city.get("city") or "").strip()
            reading = (city.get("city_k") or "").strip()
            ward = (city.get("ward") or "").strip()
            county = (city.get("county") or "").strip()
            if ward:
                name = f"{name}{ward}"
                reading = f"{reading}{(city.get('ward_k') or '').strip()}"
            elif county:
                name = f"{county}{name}"
            if name and reading and name not in city_readings:
                city_readings[name] = reading
        if prefecture_name:
            cities[prefecture_name] = city_readings
    return {"prefectures": prefectures, "cities": cities}


def _choice_index(options: list[str], preferred: str) -> int:
    if preferred in options:
        return options.index(preferred)
    return 0


def _to_hiragana(text: str) -> str:
    chars = []
    for char in text:
        code = ord(char)
        if 0x30A1 <= code <= 0x30F6:
            chars.append(chr(code - 0x60))
        else:
            chars.append(char)
    return "".join(chars)


def _kana_row(reading: str) -> str | None:
    hiragana = _to_hiragana(reading)
    if not hiragana:
        return None
    first = hiragana[0]
    for label, chars in _KANA_ROWS:
        if first in chars:
            return label
    return None


def _reading_key(reading: str) -> tuple[int, ...]:
    return tuple(_GOJUON_RANK.get(char, 10_000 + ord(char)) for char in _to_hiragana(reading))


@functools.lru_cache(maxsize=256)
def _town_readings(prefecture_name: str, city_name: str) -> dict[str, str]:
    """町名の公式な読み（カタカナ）を、住所ベースレジストリ由来のデータから取る。"""
    path = f"{urllib.parse.quote(prefecture_name)}/{urllib.parse.quote(city_name)}.json"
    request = urllib.request.Request(
        f"{GEOLONIA_TOWN_URL}/{path}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeError):
        return {}
    readings = {}
    for row in payload.get("data") or []:
        name = (row.get("oaza_cho") or row.get("koaza") or "").strip()
        kana = (row.get("oaza_cho_k") or row.get("koaza_k") or "").strip()
        if name and kana and name not in readings:
            readings[name] = kana
    return readings


def _town_reading(name: str, readings: dict[str, str]) -> str:
    recorded = readings.get(name)
    if recorded:
        return recorded
    if _kana_row(name):
        return name
    return ""


def _group_towns(names: list[str], readings: dict[str, str]) -> dict[str, list[str]]:
    grouped = {label: [] for label, _ in _KANA_ROWS}
    unread = []
    ranked = []
    for name in names:
        reading = _town_reading(name, readings)
        row = _kana_row(reading)
        if row is None:
            unread.append(name)
            continue
        ranked.append((row, _reading_key(reading), name))
    ranked.sort(key=lambda item: (item[1], item[2]))
    for row, _, name in ranked:
        grouped[row].append(name)
    if unread:
        grouped["他"] = sorted(unread)
    ordered = [label for label, _ in _KANA_ROWS if grouped[label]]
    if grouped.get("他"):
        ordered.append("他")
    return {label: grouped[label] for label in ordered}


def _town_label(name: str, readings: dict[str, str]) -> str:
    reading = _to_hiragana(_town_reading(name, readings))
    if not reading or reading == _to_hiragana(name):
        return name
    return f"{name}（{reading}）"


@_ttl_cache(120)
def _geonex_online() -> bool:
    """GEONEXに今つながるか。つながらないときは、2分間は問い合わせを止めて、待ち時間を減らす。"""
    request = urllib.request.Request(
        f"{GEONEX_API_URL}/cascade/prefectures",
        headers={"User-Agent": USER_AGENT, "X-Geonex-Api-Key": GEONEX_API_KEY},
    )
    try:
        with urllib.request.urlopen(request, timeout=4):
            return True
    except urllib.error.HTTPError:
        return True  # サーバーは応答している
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _fetch_geonex_api(path: str):
    if not _geonex_online():
        return None
    request = urllib.request.Request(
        f"{GEONEX_API_URL}{path}",
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "X-Geonex-Api-Key": GEONEX_API_KEY,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeError):
        _geonex_online.cache_clear()  # 次の問い合わせで、つながるかをもう一度確かめる
        return None


def _open_ring(ring: list) -> list[tuple[float, float]]:
    points = [(float(point[0]), float(point[1])) for point in ring if len(point) >= 2]
    if len(points) >= 2 and points[0] == points[-1]:
        points = points[:-1]
    return points


def _signed_area(points: list[tuple[float, float]]) -> float:
    if len(points) < 3:
        return 0.0
    origin_x, origin_y = points[0]
    area = 0.0
    shifted = [(lon - origin_x, lat - origin_y) for lon, lat in points]
    for index, (x1, y1) in enumerate(shifted):
        x2, y2 = shifted[(index + 1) % len(shifted)]
        area += x1 * y2 - x2 * y1
    return area / 2


def _point_inside(lon: float, lat: float, points: list[tuple[float, float]]) -> bool:
    inside = False
    previous = len(points) - 1
    for index, (xi, yi) in enumerate(points):
        xj, yj = points[previous]
        if (yi > lat) != (yj > lat):
            x_cross = (xj - xi) * (lat - yi) / (yj - yi) + xi
            if lon < x_cross:
                inside = not inside
        previous = index
    return inside


def _interior_point(
    points: list[tuple[float, float]], fallback: tuple[float, float]
) -> tuple[float, float]:
    """筆の内側にある重心を返す。重心が外なら fallback（緯度, 経度）。"""
    area = _signed_area(points)
    if area == 0:
        return fallback
    origin_x, origin_y = points[0]
    shifted = [(lon - origin_x, lat - origin_y) for lon, lat in points]
    centroid_x = 0.0
    centroid_y = 0.0
    for index, (x1, y1) in enumerate(shifted):
        x2, y2 = shifted[(index + 1) % len(shifted)]
        cross = x1 * y2 - x2 * y1
        centroid_x += (x1 + x2) * cross
        centroid_y += (y1 + y2) * cross
    divisor = 6 * area
    lon = centroid_x / divisor + origin_x
    lat = centroid_y / divisor + origin_y
    if _point_inside(lon, lat, points):
        return lat, lon
    return fallback


def _outer_ring(geometry: dict | None) -> list[tuple[float, float]] | None:
    if not isinstance(geometry, dict):
        return None
    coordinates = geometry.get("coordinates") or []
    if geometry.get("type") == "Polygon":
        polygons = [coordinates]
    elif geometry.get("type") == "MultiPolygon":
        polygons = coordinates
    else:
        return None
    rings = []
    for polygon in polygons:
        if not polygon:
            continue
        points = _open_ring(polygon[0])
        if len(points) >= 3:
            rings.append(points)
    if not rings:
        return None
    return max(rings, key=lambda ring: abs(_signed_area(ring)))


def _refine_parcel(lat: float, lon: float, expected_chiban: str) -> dict | None:
    """代表点の下にある筆ポリゴンを読み、筆の内側の中心へ寄せる。"""
    detail = _fetch_geonex_api(f"/parcels/at-point?lng={lon}&lat={lat}")
    if not isinstance(detail, dict) or not detail.get("id"):
        return None
    found_chiban = str(detail.get("chiban") or "")
    if expected_chiban and found_chiban and _compact(expected_chiban) != _compact(found_chiban):
        return None

    geometry = _fetch_geonex_api(f"/parcels/geom?pk={detail['id']}")
    ring = _outer_ring(geometry.get("geometry") if isinstance(geometry, dict) else None)
    if ring is None:
        return None

    center_lat, center_lon = _interior_point(ring, (lat, lon))
    return {
        "lat": center_lat,
        "lon": center_lon,
        "polygon": [[point[0], point[1]] for point in ring],
        "area_m2": detail.get("area_m2"),
        "full_address": detail.get("full_address") or "",
    }


def _choose_candidate(query: str, candidates: list[dict]) -> dict:
    normalized_query = _compact(query)

    def score(candidate: dict) -> tuple[int, int]:
        address = candidate.get("address") or ""
        chiban = candidate.get("chiban") or ""
        rank = 2
        if address and _compact(address) in normalized_query:
            rank = 0
        elif chiban and chiban in normalized_query:
            rank = 1
        return rank, abs(len(_compact(address + chiban)) - len(normalized_query))

    return min(candidates, key=score)


def _lookup_parcel(query: str) -> dict | None:
    """登記所備付地図から地番の位置を探す。見つからなければ None。"""
    if not _geonex_online():
        return None
    url = f"{GEONEX_LOOKUP_URL}?{urllib.parse.urlencode({'q': query})}"
    try:
        payload = _fetch_json(url)
    except GeocodeError:
        return None
    if not isinstance(payload, dict) or payload.get("status") not in {"found", "ambiguous"}:
        return None

    candidates = list(payload.get("candidates") or [])
    if payload.get("url") and not any(item.get("url") == payload["url"] for item in candidates):
        candidates.insert(0, {"url": payload["url"], "address": "", "chiban": ""})
    if not candidates:
        return None

    if payload.get("status") == "found" and payload.get("url"):
        chosen = next(
            (item for item in candidates if item.get("url") == payload["url"]),
            candidates[0],
        )
        page_url = payload["url"]
    else:
        chosen = _choose_candidate(query, candidates)
        page_url = chosen.get("url")
    if not page_url:
        return None

    point = _point_from_parcel_page(page_url)
    if point is None:
        return None

    lat, lon = point
    matched_address = chosen.get("address") or query
    matched_chiban = chosen.get("chiban") or ""
    exact = payload.get("status") == "found" and payload.get("exact") is not False
    refined = _refine_parcel(lat, lon, matched_chiban)
    polygon = None
    area_m2 = None
    if refined is not None:
        lat, lon = refined["lat"], refined["lon"]
        polygon = refined["polygon"]
        area_m2 = refined["area_m2"]
        if refined.get("full_address"):
            display_name = refined["full_address"]
        else:
            display_name = f"{matched_address} {matched_chiban}".strip()
    else:
        display_name = f"{matched_address} {matched_chiban}".strip()
    return {
        "lat": lat,
        "lon": lon,
        "display_name": display_name,
        "precision": "parcel" if exact else "nearby",
        "polygon": polygon,
        "area_m2": area_m2,
    }


def _choose_gsi_feature(query: str, features: list[dict]) -> dict:
    normalized_query = _compact(query)
    for feature in features:
        title = _compact(feature.get("properties", {}).get("title", ""))
        if title == normalized_query:
            return feature
    contained = [
        feature
        for feature in features
        if normalized_query.startswith(_compact(feature.get("properties", {}).get("title", "")))
    ]
    if contained:
        return max(
            contained,
            key=lambda feature: len(_compact(feature.get("properties", {}).get("title", ""))),
        )
    return features[0]


def _lookup_town(address: str) -> dict:
    """地番が見つからないとき、国土地理院の町名代表点を返す。"""
    url = f"{GSI_URL}?{urllib.parse.urlencode({'q': address})}"
    payload = _fetch_json(url)
    if not isinstance(payload, list) or not payload:
        raise GeocodeError(
            "この住所の緯度経度を見つけられませんでした。都道府県から町名までを入れ直してください。"
        )
    feature = _choose_gsi_feature(address, payload)
    lon, lat = feature["geometry"]["coordinates"]
    title = feature.get("properties", {}).get("title", address)
    return {
        "lat": float(lat),
        "lon": float(lon),
        "display_name": title,
        "precision": "town",
        "polygon": None,
        "area_m2": None,
    }


def _lookup_banchi(address: str, chiban: str) -> dict | None:
    """備付地図に位置が無い地番のとき、国土地理院の住所検索で「同じ番号の番地」の位置を探す。

    地番そのものの位置ではなく、同じ番号の番地の代表点（近似）。町名の代表点よりずっと近い。
    """
    normalized = unicodedata.normalize("NFKC", _normalize_chiban(chiban))
    head = re.match(r"\d+", normalized)
    if not head:
        return None
    number = head.group(0)
    prefix = unicodedata.normalize("NFKC", address.strip())
    try:
        payload = _fetch_json(f"{GSI_URL}?{urllib.parse.urlencode({'q': f'{address.strip()}{number}'})}")
    except GeocodeError:
        return None
    if not isinstance(payload, list):
        return None
    for feature in payload:
        title = str(feature.get("properties", {}).get("title", ""))
        flat = unicodedata.normalize("NFKC", title)
        if not flat.startswith(prefix):
            continue
        rest = flat[len(prefix) :]
        if not re.match(rf"{number}(?!\d)", rest):
            continue
        lon, lat = feature["geometry"]["coordinates"]
        return {
            "lat": float(lat),
            "lon": float(lon),
            "display_name": title,
            "precision": "banchi",
            "polygon": None,
            "area_m2": None,
        }
    return None


def _normalize_chiban(chiban: str) -> str:
    """全角数字と各種ハイフンを、検索用の半角表記にそろえる。"""
    return chiban.translate(str.maketrans("０１２３４５６７８９－−ーｰ‐―", "0123456789------")).strip()


def _chiban_stems(chiban: str) -> list[str]:
    """3302-4 のように枝番が付く地番から、親の地番を長い順に返す。"""
    current = _normalize_chiban(chiban)
    stems = []
    while current:
        cut = max((current.rfind(sep) for sep in ("-", "番", "の")), default=-1)
        if cut <= 0:
            break
        head = current[:cut].strip()
        if not head or not any(character.isdigit() for character in head):
            break
        if head not in stems:
            stems.append(head)
        current = head
    return stems


def _parcel_queries(address: str, chiban: str) -> list[str]:
    queries = []
    if chiban and chiban not in address:
        queries.append(f"{address}{chiban}")
        queries.append(f"{address} {chiban}")
    return queries


def _kanji_to_int(text: str) -> int | None:
    if not text:
        return None
    if all(ch in _KANJI_DIGITS for ch in text):
        return int("".join(str(_KANJI_DIGITS[ch]) for ch in text))
    total = 0
    current = 0
    for ch in text:
        if ch == "十":
            total += (current or 1) * 10
            current = 0
        elif ch in _KANJI_DIGITS:
            current = _KANJI_DIGITS[ch]
        else:
            return None
    return total + current


def _name_key(text: str) -> str:
    """所在の表記ゆれ（全角半角・「四丁目」と「4丁目」・ヶ/ケ）をそろえる。"""
    flat = unicodedata.normalize("NFKC", text or "")
    flat = re.sub(r"\s+", "", flat).replace("ヶ", "ケ").replace("ヵ", "カ").replace("大字", "")
    flat = re.sub(
        r"([〇一二三四五六七八九十]+)丁目",
        lambda m: f"{_kanji_to_int(m.group(1))}丁目" if _kanji_to_int(m.group(1)) is not None else m.group(0),
        flat,
    )
    return flat


def _chiban_key(chiban: str) -> str:
    flat = unicodedata.normalize("NFKC", _normalize_chiban(chiban or ""))
    flat = re.sub(r"\s+", "", flat)
    return flat.replace("番地", "").replace("番", "-").replace("の", "-").strip("-")


@functools.lru_cache(maxsize=256)
def _parcel_cities() -> dict:
    """{市区町村名: 市区町村コード} を、data/parcels の .name ファイルから作る。"""
    cities = {}
    try:
        for file_name in os.listdir(_PARCEL_DIR):
            if file_name.endswith(".name"):
                with open(os.path.join(_PARCEL_DIR, file_name), encoding="utf-8") as handle:
                    name = handle.read().strip()
                if name:
                    cities[name] = file_name[:-5]
    except OSError:
        pass
    return cities


@functools.lru_cache(maxsize=256)
def _parcel_rows(city_code: str, town: str) -> dict:
    """指定した所在（町名）の筆だけを読み出す。{地番キー: (緯度, 経度, 面積, 外形の文字列)}。

    data/parcels/<コード>.pcl は町名ごとに別々に圧縮してあり、.towns.json の位置から該当部分だけを読む。
    """
    import csv
    import gzip

    found = {}
    try:
        span = _parcel_town_spans(city_code).get(town)
        if not span:
            return {}
        with open(os.path.join(_PARCEL_DIR, f"{city_code}.pcl"), "rb") as handle:
            handle.seek(span[0])
            blob = handle.read(span[1])
        text = gzip.decompress(blob).decode("utf-8")
    except (OSError, ValueError):
        return {}
    for row in csv.reader(text.splitlines()):
        if len(row) >= 4:
            found.setdefault(
                _chiban_key(row[0]),
                (float(row[1]), float(row[2]), float(row[3]), row[4] if len(row) > 4 else ""),
            )
    return found


@functools.lru_cache(maxsize=256)
def _parcel_town_spans(city_code: str) -> dict:
    """{町名: [開始位置, 長さ]}。"""
    try:
        with open(os.path.join(_PARCEL_DIR, f"{city_code}.towns.json"), encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def _parcel_town_names(city_code: str) -> tuple:
    return tuple(sorted(_parcel_town_spans(city_code)))


def _decode_shape(lat: float, lon: float, shape: str) -> list | None:
    """外形の文字列（代表点からの差、10万分の1度）を [[経度, 緯度], ...] に戻す。"""
    numbers = shape.split()
    if len(numbers) < 6 or len(numbers) % 2:
        return None
    try:
        ring = [
            [round(lon + int(numbers[i + 1]) / 1e5, 6), round(lat + int(numbers[i]) / 1e5, 6)]
            for i in range(0, len(numbers), 2)
        ]
    except ValueError:
        return None
    return ring


def _lookup_local_parcel(address: str, chiban: str) -> dict | None:
    """手元の備付地図データから地番の位置を探す。無ければ None。"""
    flat = _name_key(address)
    city_code = ""
    rest = ""
    variants = []
    for city_name, code in _parcel_cities().items():
        key = _name_key(city_name)
        variants.append((key, code))
        short = re.sub(r"^.+?郡", "", key)  # 「薩摩郡さつま町」→「さつま町」（住所に郡が無い場合）
        if short and short != key:
            variants.append((short, code))
    for key, code in sorted(variants, key=lambda item: -len(item[0])):
        index = flat.find(key)
        if index >= 0:
            city_code = code
            rest = flat[index + len(key) :]
            break
    if not city_code or not rest:
        return None
    all_names = _parcel_town_names(city_code)
    names = [name for name in all_names if _name_key(name) == rest]
    exact_name = bool(names)
    if not names:
        # 所在が「樋脇町塔之原○○」のように住所より長いとき
        names = [name for name in all_names if _name_key(name).startswith(rest)]
    key = _chiban_key(chiban)
    if not key:
        return None
    hits = []
    for name in names:
        hit = _parcel_rows(city_code, name).get(key)
        if hit:
            hits.append(hit)
    # 住所が曖昧（複数の所在に同じ地番）なら当てずっぽうにせず、見つからない扱いにする
    if not hits or (not exact_name and len(hits) != 1):
        return None
    hit = hits[0]
    return {
        "lat": hit[0],
        "lon": hit[1],
        "display_name": f"{address} {chiban}".strip(),
        "precision": "parcel",
        "polygon": _decode_shape(hit[0], hit[1], hit[3]) if len(hit) > 3 else None,
        "area_m2": hit[2] if hit[2] > 0 else None,
        "source": "local",
    }


def geocode_address(address: str, chiban: str) -> dict:
    """住所と地番から、筆の内側の中心座標を返す。枝番が無ければ親の筆、それも無ければ町名の代表点。

    手元の備付地図データは、毎回その場で調べる（記憶しない）。外部サービスに聞く部分だけ記憶する。
    こうしておくと、データや判定を直したあと、古い結果が残らない。
    """
    address = address.strip()
    original = chiban.strip()
    normalized = _normalize_chiban(original)
    search_chibans = []
    for candidate in (original, normalized):
        if candidate and candidate not in search_chibans:
            search_chibans.append(candidate)

    for value in search_chibans:
        local = _lookup_local_parcel(address, value)
        if local is not None:
            return local

    remote = _geocode_address_remote(address, chiban)
    if remote["precision"] in ("parcel", "parent"):
        return remote
    for stem in _chiban_stems(normalized or original):
        local = _lookup_local_parcel(address, stem)
        if local is not None:
            parent = dict(local)
            parent["precision"] = "parent"
            return parent
    return remote


@_ttl_cache(60 * 30)
def _geocode_address_remote(address: str, chiban: str) -> dict:
    """手元のデータに無い地番を、GEONEX・国土地理院で探す。"""
    address = address.strip()
    original = chiban.strip()
    normalized = _normalize_chiban(original)
    search_chibans = []
    for candidate in (original, normalized):
        if candidate and candidate not in search_chibans:
            search_chibans.append(candidate)

    def find_exact(value: str) -> tuple[dict | None, dict | None]:
        exact = None
        nearby = None
        for query in _parcel_queries(address, value):
            parcel = _lookup_parcel(query)
            if parcel is None:
                continue
            if parcel["precision"] == "parcel":
                exact = parcel
                break
            nearby = nearby or parcel
        return exact, nearby

    nearby = None
    for value in search_chibans:
        exact, fallback = find_exact(value)
        if exact is not None:
            return exact
        nearby = nearby or fallback

    for stem in _chiban_stems(normalized or original):
        exact, _fallback = find_exact(stem)
        if exact is None:
            continue
        parent = dict(exact)
        parent["precision"] = "parent"
        parent["display_name"] = exact.get("display_name") or stem
        return parent

    banchi = _lookup_banchi(address, normalized or original)
    if banchi is not None:
        return banchi

    if nearby is not None:
        return nearby
    return _lookup_town(address)


class HazardLookupError(Exception):
    """土砂災害の区域タイルを読めなかったときに使う。"""


def _tile_pixel(lat: float, lon: float, zoom: int) -> tuple[int, int, int, int]:
    scale = 2**zoom
    x = (lon + 180) / 360 * scale
    lat_rad = math.radians(lat)
    y = (1 - math.log(math.tan(lat_rad) + 1 / math.cos(lat_rad)) / math.pi) / 2 * scale
    tile_x = math.floor(x)
    tile_y = math.floor(y)
    pixel_x = min(255, int((x - tile_x) * 256))
    pixel_y = min(255, int((y - tile_y) * 256))
    return tile_x, tile_y, pixel_x, pixel_y


def _classify_hazard_pixel(red: int, green: int, blue: int, alpha: int) -> str | None:
    """塗りつぶされた区域だけを見る。薄い縁や透明は区域外。"""
    if alpha < 160:
        return None
    # 特別警戒区域: 急傾斜地は赤(250,40,0)、土石流は暗い赤(165,0,33)なので、赤みが強ければ拾う。
    if red >= 140 and green <= 160 and red > green + 40:
        return "red"
    # 警戒区域: 黄(250,230,0)・土石流の黄土色(230,200,50)など。白い文字などは青みで除く。
    if red >= 180 and green >= 170 and blue <= 150:
        return "yellow"
    return None


@functools.lru_cache(maxsize=256)
def _hazard_tile(layer_id: str, zoom: int, tile_x: int, tile_y: int) -> bytes | None:
    url = f"https://disaportaldata.gsi.go.jp/raster/{layer_id}/{zoom}/{tile_x}/{tile_y}.png"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise HazardLookupError(
            "土砂災害の区域情報を取得できませんでした。しばらく待ってから再度お試しください。"
        ) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise HazardLookupError(
            "土砂災害の区域情報に接続できませんでした。ネットワークを確認して再度お試しください。"
        ) from exc


@functools.lru_cache(maxsize=256)
def _hazard_image(layer_id: str, zoom: int, tile_x: int, tile_y: int):
    """タイルを画像として読み込んで覚えておく（筆の内側を何十点も調べるため）。"""
    tile = _hazard_tile(layer_id, zoom, tile_x, tile_y)
    if tile is None:
        return None
    return Image.open(io.BytesIO(tile)).convert("RGBA")


def _hazard_level_at(lat: float, lon: float, layer_id: str) -> str | None:
    tile_x, tile_y, pixel_x, pixel_y = _tile_pixel(lat, lon, HAZARD_ZOOM)
    image = _hazard_image(layer_id, HAZARD_ZOOM, tile_x, tile_y)
    if image is None:
        return None
    if image.size != (256, 256):
        scale_x = image.size[0] / 256
        scale_y = image.size[1] / 256
        pixel_x = min(image.size[0] - 1, int(pixel_x * scale_x))
        pixel_y = min(image.size[1] - 1, int(pixel_y * scale_y))
    red, green, blue, alpha = image.getpixel((pixel_x, pixel_y))
    return _classify_hazard_pixel(red, green, blue, alpha)


def _point_in_ring(lon: float, lat: float, ring: list) -> bool:
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _hazard_sample_points(lat: float, lon: float, polygon: list | None) -> list[tuple[float, float]]:
    """筆の中心、外形の頂点、外形の内側を格子状に拾った点を返す。筆の一部でも区域にかかれば拾うため。"""
    points = [(lat, lon)]
    if not polygon:
        return points
    step = max(1, len(polygon) // 24)
    for lon_value, lat_value, *_rest in polygon[::step]:
        points.append((float(lat_value), float(lon_value)))
    lons = [float(point[0]) for point in polygon]
    lats = [float(point[1]) for point in polygon]
    # 区域図は約1m四方の画素なので、約3m間隔の格子（最大 40x40）で内側を調べる
    cells_lat = min(40, max(2, int((max(lats) - min(lats)) / 3e-5)))
    cells_lon = min(40, max(2, int((max(lons) - min(lons)) / 3e-5)))
    for i in range(cells_lat + 1):
        for j in range(cells_lon + 1):
            sample_lat = min(lats) + (max(lats) - min(lats)) * i / cells_lat
            sample_lon = min(lons) + (max(lons) - min(lons)) * j / cells_lon
            if _point_in_ring(sample_lon, sample_lat, polygon):
                points.append((sample_lat, sample_lon))
    return points


def assess_sediment_hazard(lat: float, lon: float, polygon: list | None = None) -> dict:
    """筆の中心と外形が、土砂災害の警戒区域・特別警戒区域に入るか調べる。"""
    red_kinds: list[str] = []
    yellow_kinds: list[str] = []
    for sample_lat, sample_lon in _hazard_sample_points(lat, lon, polygon):
        for kind, layer_id in HAZARD_LAYERS:
            level = _hazard_level_at(sample_lat, sample_lon, layer_id)
            if level == "red" and kind not in red_kinds:
                red_kinds.append(kind)
            elif level == "yellow" and kind not in yellow_kinds:
                yellow_kinds.append(kind)
    if red_kinds:
        joined = "・".join(red_kinds)
        risk = f"危険（土砂災害特別警戒区域：レッド／{joined}）"
        kinds = red_kinds
    elif yellow_kinds:
        joined = "・".join(yellow_kinds)
        risk = f"要警戒（土砂災害警戒区域：イエロー／{joined}）"
        kinds = yellow_kinds
    else:
        risk = "安全（区域外）"
        kinds = []
    return {"risk": risk, "kinds": kinds}


def _starts_with_prefecture(address: str) -> bool:
    head = address[:4]
    return any(mark in head for mark in ("都", "道", "府", "県"))


def _town_from_address(address: str) -> str:
    """都道府県と市区町村を除いた町名以降を返す。"""
    rest = address
    for mark in ("都", "道", "府", "県"):
        index = rest.find(mark)
        if 1 <= index <= 3:
            rest = rest[index + 1 :]
            break
    gun = rest.find("郡")
    if 0 <= gun < len(rest) - 1:
        return rest[gun + 1 :]
    city_end = -1
    city_mark = ""
    for mark in ("市", "区", "町", "村"):
        index = rest.find(mark)
        if index >= 0 and (city_end < 0 or index < city_end):
            city_end = index
            city_mark = mark
    if city_end >= 0 and city_mark == "市":
        ward = rest.find("区", city_end + 1)
        if 0 < ward - city_end <= 6:
            city_end = ward
    if city_end >= 0 and city_end + 1 < len(rest):
        return rest[city_end + 1 :]
    return address


def _looks_like_chiban(token: str) -> bool:
    if not token:
        return False
    first = token[0]
    if first.isdigit() or "０" <= first <= "９":
        return True
    return "番" in token


def _split_parcel_tokens(text: str) -> list[str]:
    """空白・読点・カンマ・セミコロンのほか、数字どうしを結ぶ「・」「/」でも区切る。"""
    normalized = re.sub(r"(?<=[0-9０-９])[・/／](?=[0-9０-９])", " ", text)
    for mark in ("、", "，", ",", ";", "；"):
        normalized = normalized.replace(mark, " ")
    return [part for part in normalized.split() if part]


def _match_known_town(token: str, towns_by_length: list[str]) -> tuple[str, str] | None:
    """token が既知の町名で始まっていれば（町名, 残り）を返す。"""
    for town in towns_by_length:
        if not token.startswith(town):
            continue
        rest = token[len(town) :]
        if rest == "" or rest[0] in _DIGITS:
            return town, rest
    return None


def _split_address_chiban(token: str) -> tuple[str, str] | None:
    """「…市比野３２００−１０１」のように町名と地番がつながった語を分ける。"""
    match = re.fullmatch(r"(.+?[^0-9０-９\-－−ー‐―\s])(" + _CHIBAN_TAIL.pattern + ")", token)
    if match and not _looks_like_chiban(match.group(1)):
        return match.group(1), match.group(2)
    return None


def _parse_parcels(
    text: str,
    town_names: list[str],
    base_address: str,
    default_town: str,
) -> list[dict]:
    """行ごとに、町名と地番へ分ける。町名が無い地番は、直前の町か選択中の町を使う。

    同じ行に町名と地番が何度出てきてもよい（例：「平佐町 1 2 天辰町 3」）。
    """
    towns_by_length = sorted(town_names, key=len, reverse=True)
    parcels: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(address: str, town: str, chiban: str, error: str = "") -> None:
        key = (address, chiban)
        if not error:
            if key in seen:
                return
            seen.add(key)
        parcels.append({"address": address, "town": town, "chiban": chiban, "error": error})

    def free_town(pieces: list[str]) -> tuple[str, str]:
        address = "".join(pieces)
        if base_address and not _starts_with_prefecture(address):
            return f"{base_address}{address}", address
        if _starts_with_prefecture(address):
            return address, _town_from_address(address)
        return address, address

    for raw_line in text.splitlines():
        tokens = _split_parcel_tokens(raw_line.strip())
        if not tokens:
            continue
        current: tuple[str, str] | None = None  # (住所, 町名)
        count = 0  # current の町で数えた地番の数
        free_pieces: list[str] = []

        def close_current() -> None:
            if current is not None and count == 0:
                add(current[0], current[1], "", "地番がありません。")

        for raw_token in tokens:
            token = raw_token
            if base_address and token.startswith(base_address) and len(token) > len(base_address):
                token = token[len(base_address) :]
            hit = _match_known_town(token, towns_by_length)
            if hit:
                close_current()
                town, rest = hit
                current = (f"{base_address}{town}", town)
                count = 0
                free_pieces = []
                if rest:
                    add(current[0], current[1], rest)
                    count += 1
                continue
            if _looks_like_chiban(token):
                if current is None:
                    if free_pieces:
                        current = free_town(free_pieces)
                        free_pieces = []
                    elif default_town and base_address:
                        current = (f"{base_address}{default_town}", default_town)
                    else:
                        add("", "", token, "町名がありません。行の先頭に町名を書くか、リストから町を選んでください。")
                        continue
                    count = 0
                add(current[0], current[1], token)
                count += 1
                continue
            joined = _split_address_chiban(token)
            if joined:
                close_current()
                current = free_town([*free_pieces, joined[0]])
                free_pieces = []
                count = 0
                add(current[0], current[1], joined[1])
                count += 1
                continue
            # 既知の町名でも地番でもない語は、自由入力の住所の一部として貯める。
            if current is not None:
                close_current()
                current = None
            free_pieces.append(token)
        close_current()
    return parcels


def _append_town_line(current: str, base: str, town: str, chibans: str) -> str:
    line = f"{base}{town} {chibans.strip()}"
    rows = [row.strip() for row in current.splitlines() if row.strip()]
    if line not in rows:
        rows.append(line)
    return "\n".join(rows)


def _precision_note(precision: str, display_name: str) -> str:
    if precision == "parcel":
        return f"照合した地番：{display_name}"
    if precision == "parent":
        return f"枝番は備付地図に無かったため、親の筆を表示しています：{display_name}"
    if precision == "manual":
        return f"指定された位置です：{display_name}"
    if precision == "banchi":
        return f"備付地図に位置が無いため、同じ番号の番地の位置（近似）です。筆の実際の位置とずれることがあります：{display_name}"
    if precision == "nearby":
        return f"同じ番号で始まる別の筆です（指定の地番ではありません）：{display_name}"
    return f"筆は見つからず、町名の代表点です：{display_name}"


def _risk_short(risk: str) -> str:
    if "安全" in risk:
        return "安全（区域外）"
    if "イエロー" in risk:
        return "要警戒（イエロー）"
    return "危険（レッド）"


def _google_maps_url(lat: float, lon: float) -> str:
    query = urllib.parse.urlencode({"api": "1", "query": f"{lat:.7f},{lon:.7f}"})
    return f"https://www.google.com/maps/search/?{query}"


def _mapple_url(lat: float, lon: float, zoom: int = 16) -> str:
    """MAPPLE法務局地図ビューアを、指定の位置で開くリンク（リンクを開くだけで、データは取り込まない）。"""
    return f"https://labs.mapple.com/mapplexml.html#{zoom}.00/{lat:.8f}/{lon:.8f}"


def _parse_location_text(text: str) -> tuple[float, float] | None:
    """緯度経度、または地図サービスのURLから（緯度, 経度）を読む。日本国内の値だけ受け付ける。"""
    flat = unicodedata.normalize("NFKC", text or "").strip()
    if not flat:
        return None
    for pattern in _LOCATION_PATTERNS:
        for match in re.finditer(pattern, flat):
            first, second = float(match.group(1)), float(match.group(2))
            if 20 <= first <= 46 and 122 <= second <= 154:
                return first, second
            if 20 <= second <= 46 and 122 <= first <= 154:
                return second, first
    return None



def judge_parcel(address: str, chiban: str) -> dict:
    """住所と地番から位置を特定し、筆の位置が分かるときだけ警戒区域を判定する。

    町名の代表点しか無いときは、ハザード自動判定ツールと同じく区域判定をしない。
    """
    location = geocode_address(address, chiban)
    hazard = None
    if location.get("precision") != "town":
        hazard = assess_sediment_hazard(location["lat"], location["lon"], location.get("polygon"))
    return {"location": location, "hazard": hazard}


def judge_point(lat: float, lon: float) -> dict:
    """地図で指定した緯度経度の警戒区域を判定する。筆の外形は使わない。"""
    return assess_sediment_hazard(lat, lon, None)


prefectures = _address_prefectures
cities = _address_cities
towns = _address_towns
area_readings = _area_readings
town_readings = _town_readings
group_by_kana = _group_towns
choice_index = _choice_index
town_label = _town_label
parse_parcels = _parse_parcels
append_town_line = _append_town_line
precision_note = _precision_note
risk_short = _risk_short
parse_location = _parse_location_text
google_maps_url = _google_maps_url
mapple_url = _mapple_url
