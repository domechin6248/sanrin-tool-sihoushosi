import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numbering
import offices


class OfficeTests(unittest.TestCase):
    def test_only_listed_offices_get_an_addressee(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "offices.csv"
            path.write_text("name\nさつま中央司法書士事務所\n", encoding="utf-8")
            self.assertEqual(offices.office_name_for("さつま中央司法書士事務所", path), "さつま中央司法書士事務所")
            self.assertEqual(offices.office_name_for("宛名なし", path), "")
            self.assertEqual(offices.office_name_for("司法書士 有馬 勝郎", path), "")

    def test_quote_numbers_increase_when_created(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "quote_seq.txt"
            self.assertEqual(numbering.next_quote_no(path), "S-001")
            self.assertEqual(numbering.next_quote_no(path), "S-002")
            self.assertEqual(numbering.next_quote_no(path), "S-003")
