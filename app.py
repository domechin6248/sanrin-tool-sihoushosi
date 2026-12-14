"""司法書士事務所から直接見積依頼があったときに使う、見積書作成ツール。

一般のお客様向けのハザード自動判定ツール（sanrin-tool）と書類作成ツールは使いません。
警戒区域の判定と料金の式だけ、そちらのツールと同じ手順です。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import urllib.parse
import uuid

import pydeck as pdk
import streamlit as st

import hazard
import pricing
import quote_doc

st.set_page_config(page_title="司法書士向け 見積書", page_icon="💴", layout="wide")

JST = dt.timezone(dt.timedelta(hours=9))
CHIMOKU = ["山林", "保安林", "原野", "雑種地", "宅地", "公衆用道路", "池沼", "田", "畑", "その他"]
FARMLAND = {"田", "畑"}
ZONE_OPTIONS = ["通常", "イエロー", "レッド"]
_AERIAL_MAP_STYLE = {
    "version": 8,
    "sources": {
        "gsi-aerial": {
            "type": "raster",
            "tiles": ["https://cyberjapandata.gsi.go.jp/xyz/seamlessphoto/{z}/{x}/{y}.jpg"],
            "tileSize": 256,
            "maxzoom": 18,
            "attribution": "国土地理院",
        }
    },
    "layers": [{"id": "gsi-aerial", "type": "raster", "source": "gsi-aerial"}],
}
_AERIAL_MAP_STYLE_URL = "data:application/json," + urllib.parse.quote(
    json.dumps(_AERIAL_MAP_STYLE, ensure_ascii=False, separators=(",", ":"))
)


def _today() -> dt.date:
    return dt.datetime.now(JST).date()


def _new_land(**overrides) -> dict:
    land = {
        "id": uuid.uuid4().hex[:10],
        "所在": "",
        "地番": "",
        "地目": "山林",
        "地積入力": "",
        "税額入力": "",
        "区域": "通常",
        "自動区域": "",
        "自動リスク": "",
        "種類": "",
        "面積自動": None,
        "緯度": None,
        "経度": None,
        "precision": "",
        "位置メモ": "",
        "error": "",
        "polygon": None,
        "判定済み": False,
        "判定所在": "",
        "判定地番": "",
    }
    land.update(overrides)
    return land


def _lands() -> list[dict]:
    return st.session_state.lands


def _queue_zone(land_id: str, zone: str) -> None:
    st.session_state[f"pending_zone_{land_id}"] = zone


def _queue_area(land_id: str, area: str) -> None:
    st.session_state[f"pending_area_{land_id}"] = area


def _apply_pending() -> None:
    """判定し直した値を、入力欄を描く前に反映する。"""
    for land in _lands():
        land_id = land["id"]
        zone = st.session_state.pop(f"pending_zone_{land_id}", None)
        if zone is not None:
            st.session_state[f"zone_{land_id}"] = zone
            land["区域"] = zone
        area = st.session_state.pop(f"pending_area_{land_id}", None)
        if area is not None:
            st.session_state[f"area_{land_id}"] = area
            land["地積入力"] = area


def _remember_judgment(land: dict, location: dict | None, hazard_result: dict | None, error: str = "") -> None:
    land["error"] = error
    land["判定済み"] = not error and location is not None
    land["判定所在"] = land["所在"]
    land["判定地番"] = land["地番"]
    if error or location is None:
        land["緯度"] = None
        land["経度"] = None
        land["polygon"] = None
        land["precision"] = ""
        land["位置メモ"] = ""
        land["自動リスク"] = ""
        land["種類"] = ""
        land["自動区域"] = ""
        return
    land["緯度"] = location["lat"]
    land["経度"] = location["lon"]
    land["precision"] = location.get("precision") or ""
    land["位置メモ"] = hazard.precision_note(land["precision"], location.get("display_name") or "")
    land["polygon"] = location.get("polygon")
    area = location.get("area_m2")
    land["面積自動"] = float(area) if area else land.get("面積自動")
    if hazard_result:
        land["自動リスク"] = hazard_result.get("risk") or ""
        land["種類"] = "・".join(hazard_result.get("kinds") or [])
        land["自動区域"] = pricing.zone_of(land["自動リスク"])
        land["区域"] = land["自動区域"]
    else:
        land["自動リスク"] = ""
        land["種類"] = ""
        land["自動区域"] = ""
        land["区域"] = "通常"
    if land.get("面積自動") and not str(land.get("地積入力") or "").strip():
        land["地積入力"] = f"{float(land['面積自動']):.1f}"
    _queue_zone(land["id"], land["区域"])
    _queue_area(land["id"], land["地積入力"])


def _judge_land(land: dict) -> None:
    try:
        result = hazard.judge_parcel(land["所在"], land["地番"])
    except (hazard.GeocodeError, hazard.HazardLookupError) as exc:
        _remember_judgment(land, None, None, str(exc))
        return
    _remember_judgment(land, result["location"], result["hazard"])


def _judge_point(land: dict, lat: float, lon: float) -> None:
    try:
        hazard_result = hazard.judge_point(lat, lon)
    except hazard.HazardLookupError as exc:
        land["error"] = str(exc)
        return
    location = {
        "lat": lat,
        "lon": lon,
        "display_name": f"{land['所在']} {land['地番']}（緯度経度 {lat:.6f}, {lon:.6f}）".strip(),
        "precision": "manual",
        "polygon": None,
        "area_m2": land.get("面積自動"),
    }
    _remember_judgment(land, location, hazard_result)


def _split_chibans(text: str) -> list[str]:
    return [part for part in text.replace("、", ",").replace(",", " ").split() if part]


def _safe_filename(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "", text)
    return cleaned[:40]


def _zone_color(zone: str, judged: bool) -> list[int]:
    if not judged:
        return [60, 120, 216]
    if zone == "レッド":
        return [214, 48, 40]
    if zone == "イエロー":
        return [240, 180, 0]
    return [46, 168, 84]


def _show_map(lands: list[dict]) -> None:
    polygons = []
    points = []
    lons: list[float] = []
    lats: list[float] = []
    for index, land in enumerate(lands, start=1):
        if land.get("緯度") is None or land.get("経度") is None:
            continue
        lat = float(land["緯度"])
        lon = float(land["経度"])
        lons.append(lon)
        lats.append(lat)
        color = _zone_color(land.get("区域") or "通常", bool(land.get("判定済み")))
        label = f"{index}. {land.get('地番') or ''} {quote_doc.zone_label(land.get('区域') or '通常')}"
        points.append({"position": [lon, lat], "fill": color + [255], "label": label})
        ring = land.get("polygon") or []
        if len(ring) >= 3:
            closed = ring + [ring[0]] if ring[0] != ring[-1] else ring
            polygons.append({"polygon": [closed], "fill": color + [130], "line": [255, 255, 255, 255], "label": label})
            for point in closed:
                lons.append(float(point[0]))
                lats.append(float(point[1]))
    if not points:
        return
    layers = []
    if polygons:
        layers.append(
            pdk.Layer(
                "PolygonLayer",
                polygons,
                get_polygon="polygon",
                get_fill_color="fill",
                get_line_color="line",
                stroked=True,
                filled=True,
                line_width_min_pixels=2,
                pickable=True,
            )
        )
    layers.append(
        pdk.Layer(
            "ScatterplotLayer",
            points,
            get_position="position",
            get_fill_color="fill",
            get_line_color=[255, 255, 255, 255],
            get_radius=8,
            radius_min_pixels=16,
            stroked=True,
            line_width_min_pixels=2,
            pickable=True,
        )
    )
    mid_lat = (min(lats) + max(lats)) / 2
    mid_lon = (min(lons) + max(lons)) / 2
    span = max(max(lons) - min(lons), max(lats) - min(lats), 0.002)
    zoom = 16 if span < 0.01 else 13 if span < 0.05 else 11
    deck = pdk.Deck(
        layers=layers,
        initial_view_state=pdk.ViewState(latitude=mid_lat, longitude=mid_lon, zoom=zoom, min_zoom=4, max_zoom=18),
        map_style=_AERIAL_MAP_STYLE_URL,
        map_provider="maplibre",
        tooltip={"text": "{label}"},
    )
    st.pydeck_chart(deck, height=420)
    st.caption("緑は区域外、黄は警戒区域、赤は特別警戒区域、青は未判定です。航空写真: 国土地理院")


def _address_picker() -> tuple[str, str, list[str]]:
    """（所在, 選択中の町, その市区町村の町名一覧）を返す。自由入力のときは町名一覧は空。"""
    mode = st.radio("所在の入れ方", ["リストから選ぶ", "自由に入力する"], horizontal=True, key="address_mode")
    if mode == "自由に入力する":
        return "", "", []
    try:
        prefs = hazard.prefectures()
    except hazard.GeocodeError:
        prefs = []
    if not prefs:
        st.error("都道府県の一覧を取得できませんでした。「自由に入力する」に切り替えてください。")
        return "", "", []
    readings = hazard.area_readings()
    pref_names = [item["name"] for item in prefs]
    pref_groups = hazard.group_by_kana(pref_names, readings["prefectures"])
    want_pref = "鹿児島県"
    want_pref_row = next((row for row, names in pref_groups.items() if want_pref in names), next(iter(pref_groups)))
    pref_row = st.pills("頭文字", list(pref_groups), default=want_pref_row, required=True, key="pref_kana")
    if pref_row not in pref_groups:
        pref_row = want_pref_row
    shown_prefs = pref_groups[pref_row]
    pref_name = st.selectbox(
        "都道府県",
        shown_prefs,
        index=hazard.choice_index(shown_prefs, want_pref if want_pref in shown_prefs else shown_prefs[0]),
        format_func=lambda name: hazard.town_label(name, readings["prefectures"]),
        key=f"pref_{pref_row}",
    )
    pref_code = next(item["code"] for item in prefs if item["name"] == pref_name)
    try:
        city_list = hazard.cities(pref_code, pref_name)
    except hazard.GeocodeError:
        city_list = []
    if not city_list:
        st.error("市区町村の一覧を取得できませんでした。")
        return "", "", []
    city_names = [item["name"] for item in city_list]
    city_readings = readings["cities"].get(pref_name, {})
    city_groups = hazard.group_by_kana(city_names, city_readings)
    want_city = "薩摩川内市" if pref_name == "鹿児島県" else city_names[0]
    want_city_row = next((row for row, names in city_groups.items() if want_city in names), next(iter(city_groups)))
    city_row = st.pills("頭文字", list(city_groups), default=want_city_row, required=True, key=f"city_kana_{pref_code}")
    if city_row not in city_groups:
        city_row = want_city_row
    shown_cities = city_groups[city_row]
    city_name = st.selectbox(
        "市区町村",
        shown_cities,
        index=hazard.choice_index(shown_cities, want_city if want_city in shown_cities else shown_cities[0]),
        format_func=lambda name: hazard.town_label(name, city_readings),
        key=f"city_{pref_code}_{city_row}",
    )
    city_code = next(item["code"] for item in city_list if item["name"] == city_name)
    try:
        town_names = hazard.towns(city_code, pref_name, city_name)
    except hazard.GeocodeError:
        town_names = []
    if not town_names:
        st.error("町名の一覧を取得できませんでした。")
        return f"{pref_name}{city_name}", "", []
    town_reads = hazard.town_readings(pref_name, city_name)
    town_groups = hazard.group_by_kana(town_names, town_reads)
    want_town = "平佐町" if city_name == "薩摩川内市" else ""
    want_town_row = next((row for row, names in town_groups.items() if want_town in names), next(iter(town_groups)))
    town_row = st.pills("頭文字", list(town_groups), default=want_town_row, required=True, key=f"town_kana_{city_code}")
    if town_row not in town_groups:
        town_row = want_town_row
    shown_towns = town_groups[town_row]
    town_name = st.selectbox(
        "町名",
        shown_towns,
        index=hazard.choice_index(shown_towns, want_town if want_town in shown_towns else shown_towns[0]),
        format_func=lambda name: hazard.town_label(name, town_reads),
        key=f"town_{city_code}_{town_row}",
    )
    return f"{pref_name}{city_name}{town_name}", town_name, town_names


def _delete_land(land_id: str) -> None:
    st.session_state.lands = [land for land in st.session_state.lands if land["id"] != land_id]


def _priced_area(land: dict) -> float:
    typed = pricing.area_of(land.get("地積入力"))
    if typed > 0:
        return typed
    auto = land.get("面積自動")
    if auto:
        return float(auto)
    return 0.0


def _quote_rows(lands: list[dict]) -> list[dict]:
    rows = []
    for land in lands:
        label = f"{land.get('所在') or ''} {land.get('地番') or ''}".strip()
        if not label:
            continue
        rows.append(
            {
                "地番": label,
                "固定資産税額": pricing.tax_of(land.get("税額入力")),
                "ハザード判定": pricing.zone_of(land.get("区域")),
                "面積_m2": _priced_area(land),
            }
        )
    return rows


def _doc_lands(lands: list[dict]) -> list[dict]:
    rows = []
    for land in lands:
        if not str(land.get("地番") or "").strip() and not str(land.get("所在") or "").strip():
            continue
        zone = pricing.zone_of(land.get("区域"))
        rows.append(
            {
                "所在": land.get("所在") or "",
                "地番": land.get("地番") or "",
                "地目": land.get("地目") or "",
                "地積": _priced_area(land),
                "税額": pricing.tax_of(land.get("税額入力")),
                "区域": zone,
                "種類": land.get("種類") or "",
                "自動区域": land.get("自動区域") or "",
                "位置未確定": bool(land.get("判定済み")) and not land.get("自動区域"),
            }
        )
    return rows


def _show_lines(title: str, lines: list[dict], subtotal_name: str, subtotal: int, empty: str) -> None:
    st.markdown(f"**{title}**")
    if not lines:
        st.write(empty)
        return
    st.dataframe(
        [{key: value for key, value in line.items() if not str(key).startswith("_")} for line in lines],
        hide_index=True,
        width="stretch",
    )
    st.write(f"{subtotal_name}　**{pricing.yen(subtotal)}**")


if "lands" not in st.session_state:
    st.session_state.lands = []
_apply_pending()

st.title("💴 司法書士向け 見積書")
st.write("司法書士事務所から、お引き取りの見積を直接依頼されたときに使います。")
st.caption(
    "一般のお客様からの問い合わせは、これまでどおりハザード自動判定ツールと書類作成ツールを使ってください。"
    "この画面は、そちらの機能を変えません。"
)
if os.path.isdir(hazard.parcel_data_dir()):
    st.caption("鹿児島県の登記所備付地図データがある地番は、そのデータで筆の位置を特定します。")
else:
    st.warning("手元の地番データが見つかりません。位置は外部サービスで調べます。環境変数 SANRIN_PARCEL_DIR でデータの場所を指定できます。")

st.subheader("依頼元")
today = _today()
left, right = st.columns(2)
office_name = left.text_input("司法書士事務所名 *", placeholder="〇〇司法書士事務所")
scrivener_name = right.text_input("担当司法書士", placeholder="山田 太郎")
postal_col, address_col = st.columns([1, 3])
office_postal = postal_col.text_input("郵便番号", placeholder="000-0000")
office_address = address_col.text_input("事務所の住所", placeholder="鹿児島県〇〇市〇〇町1番2号")
phone_col, fax_col, mail_col = st.columns(3)
office_phone = phone_col.text_input("電話番号", placeholder="099-000-0000")
office_fax = fax_col.text_input("FAX", placeholder="099-000-0001")
office_email = mail_col.text_input("メールアドレス", placeholder="office@example.com")
number_col, issued_col, valid_col = st.columns(3)
quote_no = number_col.text_input("見積番号", placeholder="S-001")
issued_on = issued_col.date_input("見積日", value=today, format="YYYY/MM/DD")
valid_until = valid_col.date_input("有効期限", value=today + dt.timedelta(days=30), format="YYYY/MM/DD")
owner_name = st.text_input("対象土地の所有者（見積書に載せる場合）", placeholder="（任意）")

st.subheader("対象の土地")
st.caption(
    f"通常は、最大{pricing.BASIC_PARCELS}筆かつ年間固定資産税の合計が{pricing.yen(pricing.BASIC_TAX_LIMIT)}以下で、"
    f"基本料金{pricing.yen(pricing.BASIC_FEE)}（税込・登記費用込み）です。"
    f"警戒区域（イエロー）は{pricing.AREA_UNIT_M2:,}㎡ごとに{pricing.yen(pricing.YELLOW_PER_1000M2)}、"
    f"特別警戒区域（レッド）は{pricing.AREA_UNIT_M2:,}㎡ごとに{pricing.yen(pricing.RED_PER_1000M2)}を加算します。"
    "筆の一部でも区域に入れば、その筆の全体が対象です。"
)
location, _town, known_towns = _address_picker()

with st.form("add_land", clear_on_submit=True, border=True):
    if st.session_state.get("address_mode") == "自由に入力する":
        location = st.text_input(
            "所在（都道府県から町名まで）",
            placeholder="鹿児島県薩摩川内市平佐町",
        ).strip()
    elif location:
        st.caption(f"選択中の所在：{location}")
    chiban_text = st.text_input("地番 *", placeholder="2180, 2181", help="複数の地番はカンマかスペースで区切れます。")
    kind_col, area_col, tax_col = st.columns(3)
    chimoku = kind_col.selectbox("地目", CHIMOKU)
    area_text = area_col.text_input("地積（㎡）", placeholder="1234.5", help="空欄なら、判定で得た地積を使います。")
    tax_text = tax_col.text_input("年間固定資産税額（円）", placeholder="3000")
    added = st.form_submit_button("この土地を一覧に追加", type="primary")

if added:
    numbers = _split_chibans(chiban_text)
    if not location.strip():
        st.warning("所在を選ぶか入力してから追加してください。")
    elif not numbers:
        st.warning("地番を入力してから追加してください。")
    elif len(_lands()) + len(numbers) > hazard.CHIBAN_LIMIT:
        st.warning(f"一度に見積できるのは{hazard.CHIBAN_LIMIT}筆までです。")
    else:
        for index, number in enumerate(numbers):
            _lands().append(
                _new_land(
                    所在=location.strip(),
                    地番=number,
                    地目=chimoku,
                    地積入力=area_text.strip() if len(numbers) == 1 else "",
                    税額入力=tax_text.strip() if len(numbers) == 1 else "",
                )
            )
        if len(numbers) > 1:
            st.info("地番を複数追加しました。地積と固定資産税額は、下の一覧で1筆ずつ入力してください。")
        st.rerun()

bulk = st.text_area(
    "まとめて追加（1行が1つの町）",
    height=90,
    placeholder="鹿児島県薩摩川内市大小路町 46-15\n鹿児島県薩摩川内市平佐町 2180, 2181",
    help="地番はスペースかカンマで区切れます。リストで町を選んでいるときは、地番だけの行もその町になります。",
)
if st.button("この一覧を追加"):
    base = location[: -len(_town)] if _town and location.endswith(_town) else ""
    parsed = hazard.parse_parcels(bulk, known_towns, base, _town)
    if not parsed:
        st.warning("町名と地番を入力してください。")
    else:
        room = hazard.CHIBAN_LIMIT - len(_lands())
        accepted = [row for row in parsed if not row.get("error")][:room]
        skipped = len(parsed) - len(accepted)
        for row in accepted:
            _lands().append(_new_land(所在=row["address"], 地番=row["chiban"]))
        if skipped:
            st.warning(f"{hazard.CHIBAN_LIMIT}筆を超える分と、地番が読めなかった行は追加していません。")
        if accepted:
            st.rerun()

lands = _lands()
if not lands:
    st.info("土地を1筆以上追加すると、警戒区域を判定して見積金額を計算できます。")
else:
    if st.button("一覧を空にする"):
        st.session_state.lands = []
        st.rerun()
    if st.button("警戒区域を判定して見積を計算する", type="primary"):
        progress = st.progress(0, text="判定を始めています")
        total = len(lands)
        for index, land in enumerate(lands, start=1):
            label = f"{land['所在']} {land['地番']}".strip()
            progress.progress((index - 1) / total, text=f"{index} / {total} 筆を調べています（{label}）")
            if not land["所在"].strip() or not land["地番"].strip():
                _remember_judgment(land, None, None, "所在と地番を入力してください。")
                continue
            _judge_land(land)
        progress.empty()
        st.rerun()

    judged = [land for land in lands if land.get("判定済み") and land.get("自動区域")]
    yellows = [land for land in judged if land.get("自動区域") == "イエロー"]
    reds = [land for land in judged if land.get("自動区域") == "レッド"]
    missed = [land for land in lands if land.get("判定済み") and not land.get("自動区域")]
    summary = st.columns(4)
    summary[0].metric("筆数", f"{len(lands)}")
    summary[1].metric("区域外", f"{len(judged) - len(yellows) - len(reds)}")
    summary[2].metric("警戒区域", f"{len(yellows)}")
    summary[3].metric("特別警戒区域", f"{len(reds)}")
    if reds:
        st.error("特別警戒区域の筆があります：" + "、".join(f"{land['所在']} {land['地番']}" for land in reds))
    if yellows:
        st.warning("警戒区域の筆があります：" + "、".join(f"{land['所在']} {land['地番']}" for land in yellows))
    if missed:
        st.warning(
            "位置が特定できず、区域を判定できていない筆があります："
            + "、".join(f"{land['所在']} {land['地番']}" for land in missed)
            + "。いまは「通常」で計算しています。下の「位置を指定して判定し直す」を使うか、区域を手で選んでください。"
        )
    _show_map(lands)

    for index, land in enumerate(lands, start=1):
        with st.container(border=True):
            title_col, delete_col = st.columns([6, 1])
            title_col.markdown(f"**{index}筆目**")
            delete_col.button("削除", key=f"del_{land['id']}", on_click=_delete_land, args=(land["id"],))
            place_key = f"place_{land['id']}"
            chiban_key = f"chiban_{land['id']}"
            kind_key = f"chimoku_{land['id']}"
            tax_key = f"tax_{land['id']}"
            zone_key = f"zone_{land['id']}"
            area_key = f"area_{land['id']}"
            st.session_state.setdefault(place_key, land["所在"])
            st.session_state.setdefault(chiban_key, land["地番"])
            st.session_state.setdefault(kind_key, land["地目"] if land["地目"] in CHIMOKU else "山林")
            st.session_state.setdefault(tax_key, land["税額入力"])
            st.session_state.setdefault(zone_key, pricing.zone_of(land["区域"]))
            st.session_state.setdefault(area_key, land["地積入力"])
            place_col, chiban_col, kind_col = st.columns([3, 1.4, 1.2])
            land["所在"] = place_col.text_input("所在", key=place_key)
            land["地番"] = chiban_col.text_input("地番", key=chiban_key)
            land["地目"] = kind_col.selectbox("地目", CHIMOKU, key=kind_key)
            tax_col, zone_col, area_col = st.columns(3)
            land["税額入力"] = tax_col.text_input("年間固定資産税額（円）", key=tax_key, placeholder="3000")
            land["区域"] = zone_col.selectbox("区域（見積に使う区分）", ZONE_OPTIONS, key=zone_key)
            land["地積入力"] = area_col.text_input("地積（㎡）", key=area_key, placeholder="1234.5")
            if land["地目"] in FARMLAND:
                st.warning("農地（田・畑）はお引き取りの対象外です。見積書の備考にもその旨を入れます。")
            if land.get("判定所在") and (land["所在"] != land["判定所在"] or land["地番"] != land["判定地番"]):
                st.warning("所在または地番が、判定したときと違います。もう一度「警戒区域を判定して見積を計算する」を押してください。")
            if land.get("error"):
                st.error(land["error"])
            elif land.get("判定済み"):
                if land.get("自動リスク"):
                    st.write(f"自動判定　**{hazard.risk_short(land['自動リスク'])}**")
                    if land.get("種類"):
                        st.caption(land["種類"])
                else:
                    st.warning("筆の位置が特定できていないため、区域は判定していません。")
                if land.get("位置メモ"):
                    note = land["位置メモ"]
                    if land["precision"] in ("parcel", "parent", "manual"):
                        st.caption(note)
                    else:
                        st.warning(note)
                zone = pricing.zone_of(land["区域"])
                area_m2 = _priced_area(land)
                if zone == "通常":
                    st.caption("この筆は、基本料金または枠外の追加料金で計算します。")
                else:
                    amount, formula = pricing.risk_of(zone, area_m2)
                    st.write(f"この筆のリスク引受料　**{pricing.yen(amount)}**（通常料金に加算）")
                    st.caption(formula)
                    if area_m2 <= 0:
                        st.warning("地積が未入力のため、1,000㎡分で仮計算しています。")
                if land.get("自動区域") and land["自動区域"] != zone:
                    st.caption(f"自動判定は「{land['自動区域']}」です。見積は選んでいる「{zone}」で計算します。")
            if land.get("緯度") is not None:
                link_left, link_right = st.columns(2)
                link_left.link_button("Googleマップで開く", hazard.google_maps_url(land["緯度"], land["経度"]))
                link_right.link_button("MAPPLE法務局地図で確かめる", hazard.mapple_url(land["緯度"], land["経度"]))
            if land.get("precision") in ("town", "banchi", "nearby") or land.get("error"):
                manual = st.text_input(
                    "位置を指定して判定し直す",
                    key=f"manual_{land['id']}",
                    placeholder="31.7869, 130.3964 または 地図のURL",
                )
                if st.button("この位置で判定し直す", key=f"rejudge_{land['id']}"):
                    point = hazard.parse_location(manual)
                    if point is None:
                        st.warning("日本国内の緯度経度、または地図のURLを入れてください。")
                    else:
                        _judge_point(land, point[0], point[1])
                        st.rerun()

    rows = _quote_rows(lands)
    plan = pricing.plan_for(rows)
    st.subheader("見積金額")
    st.metric("合計引き取り費用（税込）", pricing.yen(plan["total"]))
    with st.container(border=True):
        _show_lines(
            "基本枠",
            plan["frame_lines"],
            "基本枠の小計",
            plan["frame_subtotal"],
            "基本枠に入る筆はありません。",
        )
        st.caption(
            f"{plan['frame_count']}筆 / 最大{pricing.BASIC_PARCELS}筆　"
            f"固定資産税の合計 {pricing.yen(plan['frame_tax'])} / 上限 {pricing.yen(pricing.BASIC_TAX_LIMIT)}"
            + (
                f"　上限を超えた{pricing.yen(plan['tax_overflow'])}は、4筆目以降と同じ区分で加算しています。"
                if plan.get("tax_overflow")
                else ""
            )
        )
    with st.container(border=True):
        _show_lines("枠外の追加", plan["extra_lines"], "追加の小計", plan["extra_subtotal"], "追加の筆はありません。")
    with st.container(border=True):
        _show_lines(
            "リスク引受料（警戒区域・特別警戒区域）",
            plan["risk_lines"],
            "リスク引受料",
            plan["risk_subtotal"],
            "警戒区域の筆はありません。",
        )
        st.caption(
            f"イエローは{pricing.AREA_UNIT_M2:,}㎡ごとに{pricing.yen(pricing.YELLOW_PER_1000M2)}、"
            f"レッドは{pricing.AREA_UNIT_M2:,}㎡ごとに{pricing.yen(pricing.RED_PER_1000M2)}です。"
        )

    missing = []
    if not office_name.strip():
        missing.append("司法書士事務所名")
    if not rows:
        missing.append("対象の土地")
    if missing:
        st.info("未入力の項目があります：" + "、".join(missing) + "（空欄のまま見積書を作ることもできます）")
    if st.button("見積書を作る", type="primary", disabled=not rows):
        document_lands = _doc_lands(lands)
        payload = quote_doc.build_quote(
            {
                "quote_no": quote_no,
                "issued_on": issued_on,
                "valid_until": valid_until,
                "office_name": office_name,
                "scrivener_name": scrivener_name,
                "office_postal": office_postal,
                "office_address": office_address,
                "office_phone": office_phone,
                "office_fax": office_fax,
                "office_email": office_email,
                "owner_name": owner_name,
            },
            document_lands,
            plan,
        )
        stem = "_".join(
            part
            for part in (_safe_filename(quote_no), _safe_filename(office_name))
            if part
        )
        st.session_state.quote_file = payload
        st.session_state.quote_filename = f"見積書_{stem}.docx" if stem else "見積書.docx"

    quote_file = st.session_state.get("quote_file")
    if quote_file and rows:
        st.success("見積書を作成しました。金額や区域を変えたときは、もう一度「見積書を作る」を押してください。")
        st.download_button(
            "見積書をダウンロード（Word）",
            data=quote_file,
            file_name=st.session_state.get("quote_filename") or "見積書.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            type="primary",
        )
        st.caption(
            "区域判定: ハザードマップポータル（国土数値情報 土砂災害警戒区域）。"
            "2.5万分の1相当の参考図で、県の公示図の代わりにはなりません。"
        )
