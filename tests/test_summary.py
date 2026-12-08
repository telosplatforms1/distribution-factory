import unittest
from datetime import date, datetime
from unittest.mock import patch

from campaign_mcp import google, linkedin_ads, reddit, sample_ads, summary


class SampleSummaryTests(unittest.TestCase):
    def test_sample_roi_uses_paying_customers_and_rolls_up_lifetime_profit(self):
        report = sample_ads.sample_ads_summary()
        totals = report["totals"]
        self.assertEqual(totals["paying_customers"], 25)
        self.assertEqual(totals["estimated_lifetime_gross_profit"], 6_940)
        self.assertAlmostEqual(totals["ltv_per_paying_customer"], 277.60)
        self.assertEqual(totals["projected_profit_after_ad_spend"], 940)
        self.assertAlmostEqual(totals["projected_roi_pct"], 15.6666666667)
        loss_makers = {row["campaign"] for row in report["campaigns"] if row["projected_roi_pct"] < 0}
        self.assertEqual(loss_makers, {"Broad tech interests", "Operations and team leads"})

    def test_sample_research_history_has_timezone_aware_timestamps(self):
        report = sample_ads.sample_ads_summary()
        research = report["research"]
        self.assertEqual(research["source"], "synthetic")
        self.assertEqual(research["timezone"], "America/Toronto")
        self.assertEqual(len({entry["topic"] for entry in research["saved_topics"]}), 8)
        start = date.fromisoformat(report["start_date"])
        end = date.fromisoformat(report["end_date"])

        for entry in research["saved_topics"]:
            with self.subTest(topic=entry["topic"]):
                saved_at = datetime.fromisoformat(entry["saved_at"])
                self.assertIsNotNone(saved_at.utcoffset())
                self.assertLessEqual(start, saved_at.date())
                history = [datetime.fromisoformat(run["searched_at"]) for run in entry["search_history"]]
                self.assertEqual(len(history), 3)
                self.assertEqual(history, sorted(history, reverse=True))
                for searched_at in history:
                    self.assertIsNotNone(searched_at.utcoffset())
                    self.assertLess(saved_at, searched_at)
                    self.assertLessEqual(searched_at.date(), end)


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(reddit, "list_businesses", return_value={"data": [{"id": "a"}, {"id": "b"}]}))
        self.enterContext(patch.object(reddit, "list_ad_accounts", return_value={
            "data": [{"id": "reddit-account", "currency": "CAD"}],
        }))
        self.reddit_report = self.enterContext(patch.object(reddit, "get_performance", return_value={
            "data": [{"spend": 20_200_000, "impressions": 1648, "clicks": 26}],
        }))
        self.enterContext(patch.object(google, "connection_status", return_value={
            "status": "connected", "accounts": ["customers/1234567890"],
        }))
        self.google_currency = {"currencyCode": "CAD"}
        self.enterContext(patch.object(google, "search", return_value={"results": [{"customer": self.google_currency}]}))
        self.enterContext(patch.object(google, "get_performance", return_value={
            "data": [{"metrics": {"costMicros": "10000000", "impressions": "100", "clicks": "10"}}],
        }))
        self.enterContext(patch.object(linkedin_ads, "list_inventory", return_value={"data": [{"id": 123}]}))
        self.enterContext(patch.object(linkedin_ads, "get_performance",
                                       side_effect=linkedin_ads.LinkedInAdsError("Reporting permission required.")))

    def test_combines_raw_totals_and_marks_missing_accounts(self):
        result = summary.ads_summary(start_date="2026-11-29", end_date="2026-12-05")
        self.reddit_report.assert_called_once_with("reddit-account", "2026-11-29T00:00:00Z", "2026-12-06T00:00:00Z",
                                                  fields=["SPEND", "IMPRESSIONS", "CLICKS"])
        self.assertEqual(result["totals"]["spend"], 30.2)
        self.assertEqual(result["totals"]["impressions"], 1748)
        self.assertEqual(result["totals"]["clicks"], 36)
        self.assertAlmostEqual(result["totals"]["ctr_pct"], 3600 / 1748)
        self.assertAlmostEqual(result["totals"]["ecpm"], 30200 / 1748)
        self.assertAlmostEqual(result["totals"]["cpc"], 30.2 / 36)
        self.assertTrue(result["partial"])
        self.assertEqual(result["platforms"]["linkedin"]["issues"][0]["account_id"], "123")

    def test_keeps_currencies_separate(self):
        self.google_currency["currencyCode"] = "USD"
        result = summary.ads_summary(platforms=["reddit", "google"])
        self.assertIsNone(result["totals"]["spend"])
        self.assertIsNone(result["totals"]["ecpm"])
        self.assertIsNone(result["totals"]["cpc"])
        self.assertEqual(result["totals"]["clicks"], 36)
        self.assertEqual(result["by_currency"]["CAD"]["spend"], 20.2)
        self.assertEqual(round(result["by_currency"]["CAD"]["ecpm"], 2), 12.26)
        self.assertEqual(round(result["by_currency"]["CAD"]["ctr_pct"], 3), 1.578)
        self.assertEqual(result["by_currency"]["USD"]["spend"], 10)
        self.assertFalse(result["partial"])

    def test_empty_linkedin_report_stays_unknown(self):
        linkedin_ads.get_performance.side_effect = None
        linkedin_ads.get_performance.return_value = {"data": [], "warning": "No activity or no access."}
        result = summary.ads_summary(platforms=["linkedin"])
        self.assertIsNone(result["totals"])
        self.assertTrue(result["partial"])
