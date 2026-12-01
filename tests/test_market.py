from unittest import TestCase

import pandas as pd

from hanoi_rentals.operations.registry import market_profile


class MonthlyMarketTests(TestCase):
    def test_months_keep_category_prices_separate_and_preserve_gaps(self):
        rows = [
            ("can_ho_chung_cu", "2025-11-02", 4_000_000, True),
            ("can_ho_chung_cu", "2025-11-20", 6_000_000, True),
            ("nha_tro", "2025-11-03", 2_000_000, True),
            ("can_ho_chung_cu", "2026-01-05", 9_000_000, True),
            ("can_ho_chung_cu", "2025-11-05", 100_000_000, False),
            ("can_ho_chung_cu", "unknown", 50_000_000, True),
        ]
        data = pd.DataFrame(rows, columns=[
            "category", "posted_date", "price_month_vnd", "include_price"
        ]).assign(district_analysis="Cầu Giấy", area_analysis_m2=40, source="test")
        result = market_profile(data)
        self.assertEqual(result["monthly_date_basis"], "posted_date")
        self.assertEqual(result["eligible_rows"], 5)
        self.assertEqual(result["undated_rows"], 1)
        self.assertEqual([row["month"] for row in result["monthly"]], [
            "2025-11", "2025-12", "2026-01"
        ])
        november, december, january = result["monthly"]
        apartment = next(row for row in november["districts"] if row["category"] == "can_ho_chung_cu")
        self.assertEqual(apartment["n"], 2)
        self.assertEqual(apartment["median_vnd"], 5_000_000)
        self.assertEqual(apartment["q25_vnd"], 4_500_000)
        self.assertEqual(apartment["q75_vnd"], 5_500_000)
        self.assertEqual(december["districts"], [])
        self.assertEqual(december["categories"], [])
        self.assertEqual(january["categories"][0]["median_vnd"], 9_000_000)
        self.assertNotIn("posting_month", data.columns)

    def test_no_valid_dates_produces_no_invented_months(self):
        data = pd.DataFrame([{
            "category": "nha_tro", "district_analysis": "Cầu Giấy",
            "posted_date": "unknown", "price_month_vnd": 2_000_000,
            "include_price": True, "area_analysis_m2": 20, "source": "test",
        }])
        result = market_profile(data)
        self.assertEqual(result["monthly"], [])
        self.assertEqual(result["undated_rows"], 1)
        self.assertEqual(result["districts"][0]["median_vnd"], 2_000_000)
