import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hazard
import pricing


class PricingTests(unittest.TestCase):
    def test_zone_priority(self):
        self.assertEqual(pricing.zone_of("危険（土砂災害特別警戒区域：レッド／土石流）"), "レッド")
        self.assertEqual(pricing.zone_of("要警戒（土砂災害特別警戒区域：レッド／急傾斜地の崩壊）"), "レッド")
        self.assertEqual(pricing.zone_of("要警戒（土砂災害警戒区域：イエロー／急傾斜地の崩壊）"), "イエロー")
        self.assertEqual(pricing.zone_of("安全（区域外）"), "通常")
        self.assertEqual(pricing.zone_of("イエロー"), "イエロー")
        self.assertEqual(pricing.zone_of("レッド"), "レッド")

    def test_area_units_round_up(self):
        self.assertEqual(pricing._quote_area_units(0), 1)
        self.assertEqual(pricing._quote_area_units(1000), 1)
        self.assertEqual(pricing._quote_area_units(1000.1), 2)
        self.assertEqual(pricing._quote_area_units(2500), 3)

    def test_risk_amounts(self):
        yellow, note = pricing.risk_of("イエロー", 1500)
        self.assertEqual(yellow, 200_000)
        self.assertIn("100,000円", note)
        red, _note = pricing.risk_of("レッド", 0)
        self.assertEqual(red, 200_000)
        none, empty = pricing.risk_of("通常", 5000)
        self.assertEqual(none, 0)
        self.assertEqual(empty, "")

    def test_basic_plus_yellow(self):
        plan = pricing.plan_for(
            [{"地番": "大小路町 1", "固定資産税額": 3000, "ハザード判定": "イエロー", "面積_m2": 1500}]
        )
        self.assertEqual(plan["frame_subtotal"], 300_000)
        self.assertEqual(plan["risk_subtotal"], 200_000)
        self.assertEqual(plan["total"], 500_000)

    def test_red_uses_two_hundred_thousand_per_thousand(self):
        plan = pricing.plan_for(
            [{"地番": "平佐町 2", "固定資産税額": 0, "ハザード判定": "レッド", "面積_m2": 2000}]
        )
        self.assertEqual(plan["risk_subtotal"], 400_000)
        self.assertEqual(plan["total"], 700_000)

    def test_tax_over_the_basic_limit_charges_only_the_excess(self):
        plan = pricing.plan_for(
            [
                {"地番": "1筆目", "固定資産税額": 3000, "ハザード判定": "通常", "面積_m2": 100},
                {"地番": "2筆目", "固定資産税額": 5000, "ハザード判定": "通常", "面積_m2": 100},
                {"地番": "3筆目", "固定資産税額": 2500, "ハザード判定": "通常", "面積_m2": 100},
            ]
        )
        self.assertEqual(plan["frame_count"], 3)
        self.assertEqual(plan["frame_tax"], 10_500)
        self.assertEqual(plan["tax_overflow"], 500)
        self.assertEqual(plan["extra_subtotal"], 50_000)
        self.assertEqual(plan["total"], 350_000)
        self.assertEqual(len(plan["extra_lines"]), 1)
        self.assertIn("500円", plan["extra_lines"][0]["地番"])
        self.assertIn("1,500円以下", plan["extra_lines"][0]["計算"])

    def test_tax_within_the_basic_limit_has_no_extra(self):
        plan = pricing.plan_for(
            [
                {"地番": "1筆目", "固定資産税額": 3000, "ハザード判定": "通常", "面積_m2": 100},
                {"地番": "2筆目", "固定資産税額": 5000, "ハザード判定": "通常", "面積_m2": 100},
                {"地番": "3筆目", "固定資産税額": 2000, "ハザード判定": "通常", "面積_m2": 100},
            ]
        )
        self.assertEqual(plan["frame_count"], 3)
        self.assertEqual(plan["tax_overflow"], 0)
        self.assertEqual(plan["extra_subtotal"], 0)
        self.assertEqual(plan["total"], 300_000)

    def test_fourth_parcel_is_extra(self):
        rows = [
            {"地番": f"町 {index}", "固定資産税額": 1000, "ハザード判定": "通常", "面積_m2": 100}
            for index in range(1, 5)
        ]
        plan = pricing.plan_for(rows)
        self.assertEqual(plan["frame_count"], 3)
        self.assertEqual(plan["frame_subtotal"], 300_000)
        self.assertEqual(plan["extra_subtotal"], 50_000)
        self.assertEqual(plan["total"], 350_000)


class HazardRuleTests(unittest.TestCase):
    def test_pixel_colors_match_warning_zones(self):
        self.assertEqual(hazard._classify_hazard_pixel(250, 40, 0, 255), "red")
        self.assertEqual(hazard._classify_hazard_pixel(165, 0, 33, 255), "red")
        self.assertEqual(hazard._classify_hazard_pixel(250, 230, 0, 255), "yellow")
        self.assertEqual(hazard._classify_hazard_pixel(230, 200, 50, 255), "yellow")
        self.assertIsNone(hazard._classify_hazard_pixel(250, 230, 0, 100))
        self.assertIsNone(hazard._classify_hazard_pixel(255, 255, 255, 255))

    def test_local_parcel_index_is_read_only(self):
        rows = hazard._parcel_rows("46215", "大小路町")
        self.assertTrue(rows)
        chiban = next(iter(rows))
        found = hazard.geocode_address("鹿児島県薩摩川内市大小路町", chiban)
        self.assertEqual(found["precision"], "parcel")
        self.assertEqual(found.get("source"), "local")
        self.assertGreater(found["lat"], 30)
        self.assertGreater(found["lon"], 120)


if __name__ == "__main__":
    unittest.main()
