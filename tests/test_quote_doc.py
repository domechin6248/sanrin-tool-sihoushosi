import io
import sys
import unittest
import zipfile
from datetime import date
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pricing
import quote_doc


def _text(docx: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(docx)) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    return "".join(part.split("<")[0] for part in xml.split(">"))


def _sample_quote() -> bytes:
    rows = [{"地番": "鹿児島県薩摩川内市大小路町 46番15", "固定資産税額": 3000, "ハザード判定": "イエロー", "面積_m2": 2500}]
    plan = pricing.plan_for(rows)
    return quote_doc.build_quote(
            {
                "quote_no": "S-001",
                "issued_on": date(2026, 12, 14),
                "valid_until": date(2027, 1, 13),
                "office_name": "山田司法書士事務所",
                "scrivener_name": "山田 太郎",
                "office_postal": "895-0001",
                "office_address": "鹿児島県薩摩川内市",
                "office_phone": "099-000-0000",
                "office_fax": "",
                "office_email": "office@example.com",
                "owner_name": "佐藤 花子",
            },
            [
                {
                    "所在": "鹿児島県薩摩川内市大小路町",
                    "地番": "46番15",
                    "地目": "山林",
                    "地積": 2500,
                    "税額": 3000,
                    "区域": "イエロー",
                    "種類": "急傾斜地の崩壊",
                    "自動区域": "イエロー",
                    "位置未確定": False,
                }
            ],
            plan,
        )


class QuoteDocTests(unittest.TestCase):
    def test_quote_includes_hazard_surcharge(self):
        plan = pricing.plan_for(
            [{"地番": "鹿児島県薩摩川内市大小路町 46番15", "固定資産税額": 3000, "ハザード判定": "イエロー", "面積_m2": 2500}]
        )
        self.assertEqual(plan["risk_subtotal"], 300_000)
        self.assertEqual(plan["total"], 600_000)
        text = _text(_sample_quote())
        self.assertIn("山田司法書士事務所", text)
        self.assertIn("600,000", text)
        self.assertIn("警戒区域（イエロー）", text)
        self.assertIn("100,000円", text)
        self.assertIn("200,000円", text)
        self.assertIn("令和8年12月14日", text)
        self.assertIn("佐藤 花子", text)
        self.assertIn("山田司法書士事務所　御中", text)
        self.assertNotIn("山田 太郎", text)

    def test_quote_without_office_has_no_addressee(self):
        rows = [{"地番": "町 1", "固定資産税額": 1000, "ハザード判定": "通常", "面積_m2": 100}]
        document = quote_doc.build_quote(
            {
                "quote_no": "S-002",
                "issued_on": date(2026, 12, 14),
                "valid_until": date(2027, 1, 13),
                "office_name": "",
                "owner_name": "",
            },
            [{"所在": "鹿児島県薩摩川内市平佐町", "地番": "1", "地目": "山林", "地積": 100, "税額": 1000, "区域": "通常"}],
            pricing.plan_for(rows),
        )
        text = _text(document)
        self.assertNotIn("御中", text)
        self.assertNotIn("（司法書士事務所名）", text)
        self.assertIn("見積番号　S-002", text)

    def test_tables_stay_within_a4(self):
        document = Document(io.BytesIO(_sample_quote()))
        section = document.sections[0]
        usable = int((section.page_width - section.left_margin - section.right_margin) / 635)
        self.assertEqual(int(section.page_width / 635), 11906)
        for table in document.tables:
            tbl_pr = table._tbl.tblPr
            layout = tbl_pr.find(qn("w:tblLayout"))
            self.assertIsNotNone(layout)
            self.assertEqual(layout.get(qn("w:type")), "fixed")
            grid = [int(column.get(qn("w:w"))) for column in table._tbl.tblGrid.findall(qn("w:gridCol"))]
            self.assertGreater(len(grid), 0)
            self.assertLessEqual(sum(grid), usable)
            self.assertGreater(max(grid) - min(grid), 0)


if __name__ == "__main__":
    unittest.main()
