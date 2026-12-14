"""司法書士事務所へ渡す見積書（Word）を作る。"""

from __future__ import annotations

import datetime as dt
import io

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

import pricing

COMPANY_NAME = "合同会社山林パートナーズ"
COMPANY_REPRESENTATIVE = "代表社員　久留 拓也"
COMPANY_POSTAL = "〒895-0076"
COMPANY_ADDRESS = "鹿児島県薩摩川内市大小路町46番15号"
COMPANY_TEL = "0120-896-669"
COMPANY_EMAIL = "info@sanrin-partners.com"
FONT = "游ゴシック"

ZONE_LABEL = {
    "通常": "区域外",
    "イエロー": "警戒区域（イエロー）",
    "レッド": "特別警戒区域（レッド）",
}


def reiwa(day: dt.date) -> str:
    return f"令和{day.year - 2018}年{day.month}月{day.day}日"


def zone_label(zone: str) -> str:
    return ZONE_LABEL.get(zone, zone or "区域外")


def _font(run, *, size: float = 10.5, bold: bool = False, color: str | None = None) -> None:
    run.bold = bold
    run.font.size = Pt(size)
    run.font.name = FONT
    if color:
        run.font.color.rgb = RGBColor.from_string(color)
    r_pr = run._element.get_or_add_rPr()
    fonts = r_pr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        r_pr.append(fonts)
    fonts.set(qn("w:ascii"), FONT)
    fonts.set(qn("w:hAnsi"), FONT)
    fonts.set(qn("w:eastAsia"), FONT)


def _shade(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shade = OxmlElement("w:shd")
    shade.set(qn("w:val"), "clear")
    shade.set(qn("w:fill"), fill)
    tc_pr.append(shade)


def _cell(cell, text: str, *, bold: bool = False, size: float = 9, color: str | None = None, fill: str | None = None, align: str = "left") -> None:
    cell.text = ""
    paragraph = cell.paragraphs[0]
    paragraph.alignment = {
        "left": WD_ALIGN_PARAGRAPH.LEFT,
        "center": WD_ALIGN_PARAGRAPH.CENTER,
        "right": WD_ALIGN_PARAGRAPH.RIGHT,
    }[align]
    paragraph.paragraph_format.space_before = Pt(1)
    paragraph.paragraph_format.space_after = Pt(1)
    run = paragraph.add_run(text)
    _font(run, size=size, bold=bold, color=color)
    if fill:
        _shade(cell, fill)
    tc_pr = cell._tc.get_or_add_tcPr()
    valign = OxmlElement("w:vAlign")
    valign.set(qn("w:val"), "center")
    tc_pr.append(valign)


def _paragraph(document: Document, text: str = "", *, size: float = 10.5, bold: bool = False, align: str = "left", space_before: float = 0, space_after: float = 2, color: str | None = None):
    paragraph = document.add_paragraph()
    paragraph.alignment = {
        "left": WD_ALIGN_PARAGRAPH.LEFT,
        "center": WD_ALIGN_PARAGRAPH.CENTER,
        "right": WD_ALIGN_PARAGRAPH.RIGHT,
    }[align]
    paragraph.paragraph_format.space_before = Pt(space_before)
    paragraph.paragraph_format.space_after = Pt(space_after)
    if text:
        run = paragraph.add_run(text)
        _font(run, size=size, bold=bold, color=color)
    return paragraph


def _add_run(paragraph, text: str, *, size: float = 10.5, bold: bool = False, color: str | None = None) -> None:
    run = paragraph.add_run(text)
    _font(run, size=size, bold=bold, color=color)


def _twip(mm: float) -> int:
    return int(round(mm * 1440 / 25.4))


def _set_widths(table, widths: list[float]) -> None:
    """列幅を固定し、表がA4の本文幅を超えないようにする。"""
    table.autofit = False
    table.allow_autofit = False
    total = _twip(sum(widths))
    tbl = table._tbl
    tbl_pr = tbl.tblPr
    tbl_w = tbl_pr.find(qn("w:tblW"))
    if tbl_w is None:
        tbl_w = OxmlElement("w:tblW")
        tbl_pr.append(tbl_w)
    tbl_w.set(qn("w:w"), str(total))
    tbl_w.set(qn("w:type"), "dxa")

    layout = tbl_pr.find(qn("w:tblLayout"))
    if layout is None:
        layout = OxmlElement("w:tblLayout")
        tbl_pr.append(layout)
    layout.set(qn("w:type"), "fixed")

    indent = tbl_pr.find(qn("w:tblInd"))
    if indent is None:
        indent = OxmlElement("w:tblInd")
        tbl_pr.append(indent)
    indent.set(qn("w:w"), "0")
    indent.set(qn("w:type"), "dxa")

    margins = tbl_pr.find(qn("w:tblCellMar"))
    if margins is None:
        margins = OxmlElement("w:tblCellMar")
        tbl_pr.append(margins)
    for edge, value in (("top", "40"), ("left", "50"), ("bottom", "40"), ("right", "50")):
        node = margins.find(qn(f"w:{edge}"))
        if node is None:
            node = OxmlElement(f"w:{edge}")
            margins.append(node)
        node.set(qn("w:w"), value)
        node.set(qn("w:type"), "dxa")

    grid = tbl.find(qn("w:tblGrid"))
    for column, width in zip(grid.findall(qn("w:gridCol")), widths):
        column.set(qn("w:w"), str(_twip(width)))

    for row in table.rows:
        for cell, width in zip(row.cells, widths):
            tc_pr = cell._tc.get_or_add_tcPr()
            tc_w = tc_pr.find(qn("w:tcW"))
            if tc_w is None:
                tc_w = OxmlElement("w:tcW")
                tc_pr.append(tc_w)
            tc_w.set(qn("w:w"), str(_twip(width)))
            tc_w.set(qn("w:type"), "dxa")
            no_wrap = tc_pr.find(qn("w:noWrap"))
            if no_wrap is not None:
                tc_pr.remove(no_wrap)


def _area_text(area_m2: float) -> str:
    if area_m2 > 0:
        return f"{area_m2:,.1f}"
    return "未入力"


def _money(amount: int) -> str:
    return f"{amount:,}"


def build_quote(meta: dict, lands: list[dict], plan: dict) -> bytes:
    """見積書の .docx をバイト列で返す。"""
    document = Document()
    section = document.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.left_margin = Mm(16)
    section.right_margin = Mm(16)
    section.top_margin = Mm(12)
    section.bottom_margin = Mm(12)
    normal = document.styles["Normal"]
    normal.font.name = FONT
    normal.font.size = Pt(10.5)
    normal_pr = normal.element.get_or_add_rPr()
    normal_fonts = normal_pr.find(qn("w:rFonts"))
    if normal_fonts is None:
        normal_fonts = OxmlElement("w:rFonts")
        normal_pr.append(normal_fonts)
    normal_fonts.set(qn("w:ascii"), FONT)
    normal_fonts.set(qn("w:hAnsi"), FONT)
    normal_fonts.set(qn("w:eastAsia"), FONT)

    _paragraph(document, "御　見　積　書", size=20, bold=True, align="center", space_after=4)
    issued = meta.get("issued_on") or dt.date.today()
    valid = meta.get("valid_until") or issued
    number = (meta.get("quote_no") or "").strip() or "（未記入）"
    _paragraph(document, f"見積番号　{number}", size=10, align="right", space_after=0)
    _paragraph(document, f"見積日　　{reiwa(issued)}", size=10, align="right", space_after=0)
    _paragraph(document, f"有効期限　{reiwa(valid)}", size=10, align="right", space_after=8)

    office = (meta.get("office_name") or "").strip() or "（司法書士事務所名）"
    person = (meta.get("scrivener_name") or "").strip()
    _paragraph(document, f"{office}　御中", size=13, bold=True, space_after=0)
    if person:
        _paragraph(document, f"{person}　先生", size=12, space_after=0)
    address_bits = " ".join(
        part for part in ((meta.get("office_postal") or "").strip(), (meta.get("office_address") or "").strip()) if part
    )
    if address_bits:
        _paragraph(document, address_bits, size=9, space_after=0)
    contact = " / ".join(
        part
        for part in (
            f"TEL {meta['office_phone'].strip()}" if (meta.get("office_phone") or "").strip() else "",
            f"FAX {meta['office_fax'].strip()}" if (meta.get("office_fax") or "").strip() else "",
            (meta.get("office_email") or "").strip(),
        )
        if part
    )
    if contact:
        _paragraph(document, contact, size=9, space_after=6)
    else:
        _paragraph(document, "", space_after=4)

    issuer = _paragraph(document, "", align="right", space_after=0)
    _add_run(issuer, COMPANY_NAME, size=11, bold=True)
    _paragraph(document, COMPANY_REPRESENTATIVE, size=9, align="right", space_after=0)
    _paragraph(document, f"{COMPANY_POSTAL}　{COMPANY_ADDRESS}", size=9, align="right", space_after=0)
    _paragraph(document, f"TEL {COMPANY_TEL}　{COMPANY_EMAIL}", size=9, align="right", space_after=8)

    _paragraph(document, "下記のとおり、お見積り申し上げます。", size=10.5, space_after=6)
    _paragraph(document, "件名　不動産お引き取り費用（司法書士事務所からの直接のご依頼）", size=10.5, bold=True, space_after=2)
    owner = (meta.get("owner_name") or "").strip()
    if owner:
        _paragraph(document, f"対象土地の所有者　{owner}", size=10.5, space_after=6)
    else:
        _paragraph(document, "", space_after=2)

    total_table = document.add_table(rows=1, cols=2)
    _set_widths(total_table, [42, 134])
    _cell(total_table.rows[0].cells[0], "お見積金額（税込）", bold=True, size=11, color="FFFFFF", fill="1F4E3D", align="center")
    _cell(total_table.rows[0].cells[1], f"¥{_money(plan['total'])}", bold=True, size=16, color="1F4E3D", fill="E7F2EC", align="right")
    _paragraph(document, "", space_after=4)

    _paragraph(document, "対象の土地", size=12, bold=True, space_before=4, space_after=2)
    headers = ["No", "所在", "地番", "地目", "地積\n（㎡）", "税額\n（円）", "区域判定"]
    widths = [10, 44, 20, 14, 18, 16, 54]
    land_table = document.add_table(rows=1, cols=len(headers))
    land_table.style = "Table Grid"
    for cell, header in zip(land_table.rows[0].cells, headers):
        _cell(cell, header, bold=True, size=8, color="FFFFFF", fill="1F4E3D", align="center")
    for index, land in enumerate(lands, start=1):
        row = land_table.add_row()
        area_m2 = float(land.get("地積") or 0)
        zone = land.get("区域") or "通常"
        kinds = (land.get("種類") or "").strip()
        zone_text = zone_label(zone)
        if kinds and zone != "通常":
            zone_text = f"{zone_text}\n{kinds}"
        if land.get("位置未確定"):
            zone_text = f"{zone_text}\n位置未確定"
        values = [
            str(index),
            str(land.get("所在") or ""),
            str(land.get("地番") or ""),
            str(land.get("地目") or ""),
            _area_text(area_m2),
            _money(int(land.get("税額") or 0)) if int(land.get("税額") or 0) else "0",
            zone_text,
        ]
        aligns = ["center", "left", "left", "center", "right", "right", "left"]
        for cell, value, align in zip(row.cells, values, aligns):
            _cell(cell, value, size=8, align=align)
    _set_widths(land_table, widths)
    _paragraph(document, "", space_after=2)

    _paragraph(document, "金額の内訳（税込）", size=12, bold=True, space_before=6, space_after=2)
    fee_table = document.add_table(rows=1, cols=3)
    fee_table.style = "Table Grid"
    fee_widths = [110, 32, 34]
    for cell, header, align in zip(fee_table.rows[0].cells, ["項目", "区分", "金額（円）"], ["left", "center", "right"]):
        _cell(cell, header, bold=True, size=8, color="FFFFFF", fill="1F4E3D", align=align)

    def add_fee(label: str, group: str, amount: int) -> None:
        row = fee_table.add_row()
        _cell(row.cells[0], label, size=8)
        _cell(row.cells[1], group, size=8, align="center")
        _cell(row.cells[2], _money(amount), size=8, align="right")

    for line in plan.get("frame_lines") or []:
        add_fee(str(line.get("計算") or "基本引き取り料金") + f"（{line.get('地番') or ''}）", "基本", int(line.get("_amount") or 0))
    for line in plan.get("extra_lines") or []:
        add_fee(f"{line.get('地番') or ''}（{line.get('計算') or '追加料金'}）", "追加", int(line.get("_amount") or 0))
    for line in plan.get("risk_lines") or []:
        add_fee(f"{line.get('地番') or ''}（{line.get('計算') or ''}）", "リスク引受料", int(line.get("_amount") or 0))
    if not (plan.get("frame_lines") or plan.get("extra_lines") or plan.get("risk_lines")):
        add_fee("（内訳なし）", "", 0)
    total_row = fee_table.add_row()
    _cell(total_row.cells[0], "合計", bold=True, size=9, fill="E7F2EC")
    _cell(total_row.cells[1], "", fill="E7F2EC")
    _cell(total_row.cells[2], _money(plan["total"]), bold=True, size=10, align="right", fill="E7F2EC")
    _set_widths(fee_table, fee_widths)

    frame_tax = int(plan.get("frame_tax") or 0)
    frame_count = int(plan.get("frame_count") or 0)
    overflow = int(plan.get("tax_overflow") or 0)
    frame_note = (
        f"基本枠　{frame_count}筆 / 最大{pricing.BASIC_PARCELS}筆　"
        f"固定資産税の合計 {_money(frame_tax)}円 / 上限 {_money(pricing.BASIC_TAX_LIMIT)}円"
    )
    if overflow:
        frame_note += f"（上限を超えた{_money(overflow)}円は追加料金）"
    _paragraph(document, frame_note, size=8, space_before=2, space_after=4)

    _paragraph(document, "備考", size=12, bold=True, space_before=4, space_after=2)
    notes = [
        "表示金額はすべて税込です。基本引き取り料金には、所有権移転登記の費用を含みます。",
        f"通常は、最大{pricing.BASIC_PARCELS}筆かつ年間固定資産税額の合計が{_money(pricing.BASIC_TAX_LIMIT)}円以下のとき、"
        f"基本引き取り料金{_money(pricing.BASIC_FEE)}円です。"
        f"{pricing.BASIC_PARCELS}筆を超える筆は、その筆の年間固定資産税額の区分で加算します。"
        f"{pricing.BASIC_PARCELS}筆以内で合計が{_money(pricing.BASIC_TAX_LIMIT)}円を超えるときは、超えた税額だけを同じ区分で加算します。",
        f"土砂災害警戒区域（イエロー）は地積{_money(pricing.AREA_UNIT_M2)}㎡ごとに{_money(pricing.YELLOW_PER_1000M2)}円、"
        f"土砂災害特別警戒区域（レッド）は地積{_money(pricing.AREA_UNIT_M2)}㎡ごとに{_money(pricing.RED_PER_1000M2)}円を、通常料金に加算します。"
        "1,000㎡未満の端数は切り上げます。地積が未入力の区域は、1,000㎡分で仮計算しています。",
        "筆の一部でも警戒区域または特別警戒区域に入る場合は、その筆の全体を対象とします。両方に入る場合は、特別警戒区域の単価を使います。",
        "区域の判定は、国土交通省ハザードマップポータルの土砂災害警戒区域（土石流・急傾斜地の崩壊・地すべり）によります。県の公示図の代わりにはなりません。",
        "地目が田・畑の土地、建物などの工作物がある土地は、お引き取りの対象外です。",
        "本見積書は、司法書士事務所からの直接のご依頼に対するものです。",
    ]
    if any(land.get("位置未確定") for land in lands):
        notes.insert(
            5,
            "位置を特定できなかった土地は、区域を「区域外」として仮計算しています。位置が分かり次第、判定をやり直します。",
        )
    if any(land.get("区域") != land.get("自動区域") and land.get("自動区域") for land in lands):
        notes.append("区域判定を担当者が確認し、自動判定と異なる区分で計算している筆があります。")
    for index, note in enumerate(notes, start=1):
        _paragraph(document, f"{index}. {note}", size=8, space_after=1)

    _paragraph(document, "以上", size=10, align="right", space_before=8)

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
