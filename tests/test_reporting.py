import json
import unittest
from unittest.mock import patch

import httpx

from campaign_mcp import google, linkedin, linkedin_ads, oauth


class AdsReportingTests(unittest.TestCase):
    def use_transport(self, handler):
        client = httpx.Client
        self.enterContext(patch.object(httpx, "Client", side_effect=lambda **kwargs: client(
            transport=httpx.MockTransport(handler), **kwargs,
        )))

    def test_google_normalizes_micros_and_reads_all_pages(self):
        requests = []

        def reply(request):
            self.assertTrue(request.url.path.endswith("/customers/1234567890/googleAds:search"))
            payload = json.loads(request.content)
            requests.append(payload)
            self.assertIn("segments.date BETWEEN '2026-11-01' AND '2026-11-30'", payload["query"])
            metrics = {"costMicros": "25000000", "impressions": "1000", "clicks": "50",
                       "conversions": 2.5, "conversionsValue": 100}
            if len(requests) == 1:
                return httpx.Response(200, json={"results": [{"metrics": metrics}], "nextPageToken": "next"})
            return httpx.Response(200, json={"results": [{"metrics": {"impressions": "0", "clicks": "0"}}]})

        self.use_transport(reply)
        self.enterContext(patch.object(google, "_headers", return_value={}))
        report = google.get_performance("123-456-7890", "2026-11-01", "2026-11-30")
        self.assertEqual(requests[1]["pageToken"], "next")
        self.assertEqual(report["data"][0]["performance"], {
            "spend": 25, "impressions": 1000, "clicks": 50, "conversions": 2.5, "conversion_value": 100,
            "ctr_pct": 5, "ecpm": 25, "cpc": 0.5, "cpa": 10, "roas": 4,
        })
        self.assertIsNone(report["data"][1]["performance"]["ctr_pct"])
        self.assertIsNone(report["data"][1]["performance"]["spend"])

    def test_linkedin_reports_currency_dates_and_pivot_with_reporting_scope(self):
        def reply(request):
            self.assertEqual(request.method, "GET")
            if request.url.path == "/rest/adAccounts/123":
                return httpx.Response(200, json={"currency": "CAD"})
            self.assertEqual(request.url.path, "/rest/adAnalytics")
            self.assertEqual(request.url.params["pivot"], "CREATIVE")
            self.assertEqual(request.url.params["accounts"], "List(urn:li:sponsoredAccount:123)")
            self.assertEqual(request.url.params["dateRange"], "(start:(year:2026,month:11,day:1),end:(year:2026,month:11,day:30))")
            self.assertEqual(request.url.params["timeGranularity"], "DAILY")
            self.assertIn("landingPageClicks", request.url.params["fields"])
            return httpx.Response(200, json={"elements": [{"costInLocalCurrency": "20.00", "impressions": 2000, "clicks": 5}]})

        self.use_transport(reply)
        grant = self.enterContext(patch.object(oauth, "load_grant", return_value=oauth.Grant("test-token", 0)))
        with self.assertRaisesRegex(linkedin_ads.LinkedInAdsError, "approve reporting access"):
            linkedin_ads.get_performance("123", "2026-11-01", "2026-11-30")
        grant.return_value = oauth.Grant("test-token", 0, (linkedin.REPORTING_SCOPE,))
        report = linkedin_ads.get_performance("123", "2026-11-01", "2026-11-30", "CREATIVE", daily=True)
        self.assertEqual(report["currency"], "CAD")
        self.assertEqual(report["data"][0]["performance"]["ecpm"], 10)
        self.assertEqual(report["data"][0]["performance"]["ctr_pct"], 0.25)
        self.assertIsNone(report["data"][0]["performance"]["roas"])
