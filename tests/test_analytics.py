import os
import unittest
from unittest.mock import patch

import httpx

from campaign_mcp import catalog, ga4, posthog


def _response(status: int, payload) -> httpx.Response:
    return httpx.Response(status, json=payload, request=httpx.Request("POST", "https://example.test"))


class GA4Tests(unittest.TestCase):
    def test_run_report_posts_read_request_and_flattens_rows(self):
        payload = {
            "dimensionHeaders": [{"name": "date"}],
            "metricHeaders": [{"name": "activeUsers"}, {"name": "engagementRate"}],
            "rows": [{"dimensionValues": [{"value": "20261201"}], "metricValues": [{"value": "42"}, {"value": "0.61"}]}],
            "rowCount": 1,
        }
        with (
            patch.object(ga4, "_headers", return_value={"Authorization": "Bearer t"}),
            patch.object(ga4.httpx, "request", return_value=_response(200, payload)) as request,
        ):
            report = ga4.run_report("properties/123", "2026-12-01", "2026-12-07", ["activeUsers", "engagementRate"])
        method, url = request.call_args.args
        self.assertEqual(method, "POST")
        self.assertEqual(url, f"{ga4.DATA_API}/properties/123:runReport")
        body = request.call_args.kwargs["json"]
        self.assertEqual(body["dateRanges"], [{"startDate": "2026-12-01", "endDate": "2026-12-07"}])
        self.assertEqual(body["dimensions"], [{"name": "date"}])
        self.assertEqual(report["rows"], [{"date": "20261201", "activeUsers": 42, "engagementRate": 0.61}])

    def test_rejects_bad_input_before_calling_google(self):
        with patch.object(ga4, "_headers") as headers:
            for args in (("abc", "2026-12-01", "2026-12-07"), ("1", "2026-12-07", "2026-12-01")):
                with self.assertRaises(ga4.GA4Error):
                    ga4.run_report(*args)
            with self.assertRaises(ga4.GA4Error):
                ga4.run_report("1", "2026-12-01", "2026-12-07", metrics=["users; drop"])
            headers.assert_not_called()

    def test_status_lists_properties_across_pages(self):
        pages = [
            _response(200, {"accountSummaries": [{"displayName": "Acme", "propertySummaries": [
                {"property": "properties/1", "displayName": "Web"}]}], "nextPageToken": "n"}),
            _response(200, {"accountSummaries": [{"displayName": "Acme", "propertySummaries": [
                {"property": "properties/2", "displayName": "App"}]}]}),
        ]
        with patch.object(ga4, "_headers", return_value={}), patch.object(ga4.httpx, "request", side_effect=pages):
            status = ga4.connection_status()
        self.assertEqual(status["status"], "connected")
        self.assertEqual([p["property_id"] for p in status["properties"]], ["1", "2"])

    def test_status_reports_denied_access(self):
        with patch.object(ga4, "_headers", return_value={}), patch.object(ga4.httpx, "request", return_value=_response(403, {})):
            self.assertEqual(ga4.connection_status()["status"], "access_denied")


class PostHogTests(unittest.TestCase):
    ENV = {"POSTHOG_PERSONAL_API_KEY": "phx_test", "POSTHOG_PROJECT_ID": "42", "POSTHOG_HOST": "https://eu.posthog.com/"}

    def setUp(self):
        self.enterContext(patch.dict(os.environ, self.ENV))

    def test_query_uses_hogql_endpoint_and_adds_limit(self):
        payload = {"columns": ["event", "n"], "results": [["$pageview", 7]]}
        with patch.object(posthog.httpx, "post", return_value=_response(200, payload)) as post:
            result = posthog.query("SELECT event, count() AS n FROM events GROUP BY event;", limit=50)
        url = post.call_args.args[0]
        self.assertEqual(url, "https://eu.posthog.com/api/projects/42/query/")
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer phx_test")
        query = post.call_args.kwargs["json"]["query"]
        self.assertEqual(query["kind"], "HogQLQuery")
        self.assertTrue(query["query"].endswith("LIMIT 50"))
        self.assertEqual(result["rows"], [{"event": "$pageview", "n": 7}])

    def test_query_rejects_non_select_and_multiple_statements(self):
        with patch.object(posthog.httpx, "post") as post:
            for statement in ("DELETE FROM events", "SELECT 1; SELECT 2", "insert into x values (1)"):
                with self.assertRaises(posthog.PostHogError):
                    posthog.query(statement)
            post.assert_not_called()

    def test_event_trends_escapes_event_names(self):
        with patch.object(posthog.httpx, "post", return_value=_response(200, {"columns": [], "results": []})) as post:
            posthog.get_event_trends("2026-12-01", "2026-12-07", ["signed up", "it's"])
        query = post.call_args.kwargs["json"]["query"]["query"]
        self.assertIn("event IN ('signed up', 'it\\'s')", query)
        self.assertIn("timestamp < toDateTime('2026-12-08')", query)

    def test_status_without_credentials_is_signed_out(self):
        with patch.dict(os.environ, {"POSTHOG_PERSONAL_API_KEY": ""}):
            self.assertEqual(posthog.connection_status()["status"], "signed_out")

    def test_rejects_plain_http_host(self):
        with patch.dict(os.environ, {"POSTHOG_HOST": "http://posthog.internal"}):
            self.assertEqual(posthog.connection_status()["status"], "invalid_request")


class AnalyticsRegistrationTests(unittest.TestCase):
    def test_analytics_tools_are_registered_read_only(self):
        tools = {tool.name: tool for tool in catalog.TOOLS if tool.name}
        for name in ("ga4_auth_status", "ga4_list_properties", "ga4_run_report",
                     "posthog_auth_status", "posthog_query", "posthog_get_event_trends"):
            with self.subTest(tool=name):
                self.assertTrue(tools[name].annotations.readOnlyHint)


if __name__ == "__main__":
    unittest.main()
