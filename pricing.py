"""引き取り費用の見積。

通常料金は、ホームページの料金シミュレーションと同じ計算です。
シミュレーションは区域外の概算なので、警戒区域の加算は含みません。
この見積では、その通常料金にリスク引受料を足します。
警戒区域（イエロー）は 1,000㎡ごとに 100,000円、特別警戒区域（レッド）は 1,000㎡ごとに 200,000円。
"""

from __future__ import annotations

import math

_QUOTE_BASIC_PARCELS = 3
_QUOTE_BASIC_TAX_LIMIT = 10_000
_QUOTE_BASIC_FEE = 300_000
_QUOTE_TAX_SCALE = 30
_QUOTE_EXEMPT_FEE = 100_000
_QUOTE_AREA_UNIT_M2 = 1_000
_QUOTE_YELLOW_PER_1000M2 = 100_000
_QUOTE_RED_PER_1000M2 = 200_000

BASIC_PARCELS = _QUOTE_BASIC_PARCELS
BASIC_TAX_LIMIT = _QUOTE_BASIC_TAX_LIMIT
BASIC_FEE = _QUOTE_BASIC_FEE
AREA_UNIT_M2 = _QUOTE_AREA_UNIT_M2
YELLOW_PER_1000M2 = _QUOTE_YELLOW_PER_1000M2
RED_PER_1000M2 = _QUOTE_RED_PER_1000M2


def _quote_yen(value: float) -> int:
    return int(value + 0.5) if value >= 0 else int(value - 0.5)


def _yen_text(amount: int) -> str:
    return f"{amount:,}円"


def _quote_zone(value: object) -> str:
    text = str(value or "").strip()
    if "レッド" in text or "危険" in text or "特別" in text:
        return "レッド"
    if "イエロー" in text or "警戒" in text:
        return "イエロー"
    return "通常"


def _quote_area_m2(value: object) -> float:
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    text = (
        str(value)
        .replace("㎡", "")
        .replace("m2", "")
        .replace("m²", "")
        .replace(",", "")
        .replace("，", "")
        .strip()
    )
    if not text:
        return 0.0
    try:
        return max(0.0, float(text))
    except ValueError:
        return 0.0


def _quote_area_units(area_m2: float) -> int:
    """1,000㎡ごとに切り上げ。面積未入力でも警戒区域内なら最低1単位で仮計算する。"""
    if area_m2 <= 0:
        return 1
    return max(1, math.ceil(area_m2 / _QUOTE_AREA_UNIT_M2))


def _quote_risk_amount(zone: str, area_m2: float) -> tuple[int, str]:
    """警戒区域・特別警戒区域のリスク引受料（通常料金への加算）。"""
    if zone == "レッド":
        units = _quote_area_units(area_m2)
        amount = units * _QUOTE_RED_PER_1000M2
        area_note = f"{area_m2:,.1f}㎡" if area_m2 > 0 else "面積未入力→1,000㎡分で仮計算"
        return amount, f"特別警戒区域 {area_note} / {units}×{_yen_text(_QUOTE_RED_PER_1000M2)}"
    if zone == "イエロー":
        units = _quote_area_units(area_m2)
        amount = units * _QUOTE_YELLOW_PER_1000M2
        area_note = f"{area_m2:,.1f}㎡" if area_m2 > 0 else "面積未入力→1,000㎡分で仮計算"
        return amount, f"警戒区域 {area_note} / {units}×{_yen_text(_QUOTE_YELLOW_PER_1000M2)}"
    return 0, ""


def _quote_extra_amount(tax: int) -> tuple[int, str]:
    """基本枠に入らない筆。ホームページの4筆目以降と同じ区分。"""
    if tax <= 0:
        return _QUOTE_EXEMPT_FEE, "免税点未満（非課税）"
    if tax <= 1_500:
        return 50_000, "固定資産税額 1,500円以下"
    steps = (tax - 1) // 1_500 + 1
    amount = 50_000 * steps
    band_end = 1_500 * steps
    band_start = band_end - 1_499
    if tax >= 21_001:
        return amount, f"{_yen_text(band_start)}〜{_yen_text(band_end)}（1,500円ごとに＋50,000円）"
    return amount, f"固定資産税額 {_yen_text(band_start)}〜{_yen_text(band_end)}"


def _quote_base_group_cost(group: list[dict]) -> int:
    """ホームページの基本枠。1〜3筆の通常料金で、最低額は基本料金。"""
    exempt_count = sum(1 for item in group if item["固定資産税額"] <= 0)
    tax_sum = sum(item["固定資産税額"] for item in group if item["固定資産税額"] > 0)
    if exempt_count == 0:
        return _QUOTE_BASIC_FEE + max(0, tax_sum - _QUOTE_BASIC_TAX_LIMIT) * _QUOTE_TAX_SCALE
    frame = _QUOTE_BASIC_FEE - exempt_count * _QUOTE_EXEMPT_FEE
    scaled = tax_sum * _QUOTE_TAX_SCALE
    if scaled <= frame:
        return _QUOTE_BASIC_FEE
    return _QUOTE_BASIC_FEE + (scaled - frame)


def _quote_rows(raw_rows: object) -> list[dict]:
    if hasattr(raw_rows, "to_dict"):
        records = raw_rows.to_dict("records")
    else:
        records = list(raw_rows or [])
    rows = []
    for record in records:
        if not isinstance(record, dict):
            continue
        chiban = str(record.get("地番") or "").strip()
        tax_value = record.get("固定資産税額")
        try:
            tax = int(tax_value or 0)
        except (TypeError, ValueError):
            tax = 0
        if tax < 0:
            tax = 0
        zone = _quote_zone(record.get("ハザード判定"))
        area_m2 = _quote_area_m2(record.get("面積_m2", record.get("地積")))
        if not chiban and tax == 0 and zone == "通常" and area_m2 <= 0:
            continue
        rows.append(
            {
                "地番": chiban or "（地番未入力）",
                "固定資産税額": tax,
                "ハザード判定": zone,
                "面積_m2": area_m2,
            }
        )
    return rows


def _quote_tax_overflow(tax_sum: int) -> int:
    """基本枠に入れた筆の税額のうち、上限10,000円を超えた分。"""
    return max(0, tax_sum - _QUOTE_BASIC_TAX_LIMIT)


def _quote_plan(rows: list[dict]) -> dict:
    """通常料金はホームページの概算と同じ。そのうえで警戒区域のリスク引受料を加算する。

    基本枠は最大3筆。合計が安い組み合わせを選ぶ。
    基本枠の外の筆は、その筆の年間固定資産税額の区分で加算する。
    """
    priced = []
    for index, row in enumerate(rows):
        risk_amount, risk_formula = _quote_risk_amount(row["ハザード判定"], row.get("面積_m2") or 0.0)
        priced.append(
            {
                **row,
                "index": index,
                "risk_amount": risk_amount,
                "risk_formula": risk_formula,
            }
        )

    def candidates(size: int, start: int, chosen: tuple[int, ...]):
        if len(chosen) == size:
            yield chosen
            return
        for index in range(start, len(priced)):
            yield from candidates(size, index + 1, chosen + (index,))

    def normal_total(frame: tuple[int, ...]) -> int:
        inside = set(frame)
        group = [priced[index] for index in frame]
        total = _quote_base_group_cost(group) if group else 0
        for item in priced:
            if item["index"] in inside:
                continue
            fee, _formula = _quote_extra_amount(item["固定資産税額"])
            total += fee
        return total

    best_total = None
    best_frame: tuple[int, ...] = ()
    base_size = min(_QUOTE_BASIC_PARCELS, len(priced))
    if priced:
        for frame in candidates(base_size, 0, ()):
            total = normal_total(frame)
            if best_total is None or total < best_total:
                best_total = total
                best_frame = frame

    frame_indexes = set(best_frame)
    frame_parcels = [item for item in priced if item["index"] in frame_indexes]
    frame_lines = []
    frame_tax = sum(item["固定資産税額"] for item in frame_parcels)
    base_cost = _quote_base_group_cost(frame_parcels) if frame_parcels else 0
    base_surcharge = max(0, base_cost - _QUOTE_BASIC_FEE) if frame_parcels else 0
    if frame_parcels:
        frame_lines.append(
            {
                "地番": "、".join(item["地番"] for item in frame_parcels),
                "ハザード判定": "／".join(sorted({item["ハザード判定"] for item in frame_parcels})),
                "固定資産税額": _yen_text(frame_tax),
                "計算": f"基本引き取り料金（{len(frame_parcels)}筆・税込）",
                "金額": _yen_text(_QUOTE_BASIC_FEE),
                "_amount": _QUOTE_BASIC_FEE,
            }
        )
        if base_surcharge:
            frame_lines.append(
                {
                    "地番": "、".join(item["地番"] for item in frame_parcels),
                    "ハザード判定": "",
                    "固定資産税額": _yen_text(frame_tax),
                    "計算": "基本料金を上回る加算（筆数と年間固定資産税額）",
                    "金額": _yen_text(base_surcharge),
                    "_amount": base_surcharge,
                }
            )
    extra_lines = []
    risk_lines = []
    tax_overflow = _quote_tax_overflow(frame_tax)
    for item in priced:
        if item["index"] not in frame_indexes:
            amount, formula = _quote_extra_amount(item["固定資産税額"])
            extra_lines.append(
                {
                    "地番": item["地番"],
                    "ハザード判定": item["ハザード判定"],
                    "固定資産税額": _yen_text(item["固定資産税額"]),
                    "計算": formula,
                    "金額": _yen_text(amount),
                    "_amount": amount,
                }
            )
        if item["risk_amount"] > 0:
            area_m2 = item.get("面積_m2") or 0.0
            risk_lines.append(
                {
                    "地番": item["地番"],
                    "ハザード判定": item["ハザード判定"],
                    "固定資産税額": _yen_text(item["固定資産税額"]),
                    "地積": f"{area_m2:,.1f}㎡" if area_m2 > 0 else "未入力",
                    "計算": item["risk_formula"],
                    "金額": _yen_text(item["risk_amount"]),
                    "_amount": item["risk_amount"],
                }
            )
    frame_subtotal = sum(line["_amount"] for line in frame_lines)
    extra_subtotal = sum(line["_amount"] for line in extra_lines)
    risk_subtotal = sum(line["_amount"] for line in risk_lines)
    return {
        "frame_lines": frame_lines,
        "extra_lines": extra_lines,
        "risk_lines": risk_lines,
        "frame_count": len(best_frame),
        "frame_subtotal": frame_subtotal,
        "extra_subtotal": extra_subtotal,
        "risk_subtotal": risk_subtotal,
        "frame_tax": frame_tax,
        "tax_overflow": tax_overflow,
        "base_surcharge": base_surcharge,
        "total": frame_subtotal + extra_subtotal + risk_subtotal,
    }


def _quote_item_label(line: dict) -> str:
    """見積書の明細に載せる項目名（基本料金と追加料金）。"""
    if str(line.get("計算", "")).startswith("基本引き取り料金"):
        return f"{line['計算']}（{line['地番']}）"
    return f"{line['地番']}（追加料金・{line['計算']}）"


def _quote_risk_label(line: dict) -> str:
    """見積書の「リスク引き受け料」の内訳1行（筆ごと）。"""
    return f"{line['地番']}（{line['計算']}）"


def _quote_tax_text(value: object) -> str:
    """固定資産税の入力を、先頭の0がない半角数字にする。未入力は空欄。"""
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        if isinstance(value, float) and math.isnan(value):
            return ""
        number = int(value)
        return "" if number <= 0 else str(number)
    text = str(value or "").translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    digits = "".join(ch for ch in text if ch.isdigit())
    return digits.lstrip("0")


def _quote_tax_value(value: object) -> int:
    text = _quote_tax_text(value)
    return int(text) if text else 0



def zone_of(value: object) -> str:
    return _quote_zone(value)


def area_of(value: object) -> float:
    return _quote_area_m2(value)


def tax_of(value: object) -> int:
    return _quote_tax_value(value)


def yen(amount: int) -> str:
    return _yen_text(amount)


def risk_of(zone: str, area_m2: float) -> tuple[int, str]:
    return _quote_risk_amount(zone, area_m2)


def plan_for(rows: list[dict]) -> dict:
    return _quote_plan(_quote_rows(rows))
