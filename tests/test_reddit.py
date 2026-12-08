import json
import os
import tempfile
import unittest
from unittest.mock import patch

import httpx

from campaign_mcp import oauth, reddit


class RedditLoginTests(unittest.TestCase):
    def test_read_only_oauth_requests_only_read_access_and_saves_only_the_token(self):
        redirect_uri = "http://127.0.0.1:8765/reddit/callback"
        token = httpx.Response(200, json={"access_token": "test-token", "expires_in": 3600})
        businesses = httpx.Response(200, json={"data": [{"name": "private-business"}]})
        with tempfile.TemporaryDirectory() as config, \
                patch.dict(os.environ, {"XDG_CONFIG_HOME": config}), \
                patch.object(oauth, "await_authorization", return_value=("test-code", redirect_uri)) as consent, \
                patch.object(httpx, "post", return_value=token) as exchange, \
                patch.object(httpx.Client, "get", return_value=businesses) as probe:
            self.assertEqual(reddit.login("test-client", "test-secret", write=False)["status"], "connected")
            self.assertEqual(consent.call_args.args[1]["scope"], "adsread")
            self.assertEqual(consent.call_args.kwargs, {"port": 8765, "path": "/reddit/callback"})
            self.assertEqual(exchange.call_args.kwargs["auth"], ("test-client", "test-secret"))
            self.assertEqual(exchange.call_args.kwargs["data"]["redirect_uri"], redirect_uri)
            self.assertEqual(str(probe.call_args.args[0]), f"{reddit.ADS_API}/me/businesses?page.size=1")
            self.assertEqual(oauth.credential_path("reddit").stat().st_mode & 0o777, 0o600)
            self.assertNotIn("test-secret", oauth.credential_path("reddit").read_text())
            self.assertNotIn("private-business", str(reddit.connection_status()))
            self.assertFalse(oauth.credential_path("linkedin").exists())

    def test_denied_api_access_does_not_save_a_reddit_grant(self):
        token = httpx.Response(200, json={"access_token": "test-token", "expires_in": 3600})
        with tempfile.TemporaryDirectory() as config, \
                patch.dict(os.environ, {"XDG_CONFIG_HOME": config}), \
                patch.object(oauth, "await_authorization", return_value=("test-code", "redirect-uri")), \
                patch.object(httpx, "post", return_value=token), \
                patch.object(httpx.Client, "get", return_value=httpx.Response(403)):
            with self.assertRaisesRegex(oauth.SignInError, "Reddit denied Ads API access"):
                reddit.login("test-client", "test-secret", write=False)
            self.assertFalse(oauth.credential_path("reddit").exists())


class RedditReportingTests(unittest.TestCase):
    def test_report_follows_pagination_and_preserves_post_body_and_metrics_units(self):
        url = f"{reddit.ADS_API}/ad_accounts/a2_test/reports"
        requests = []

        def report(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.headers["Authorization"], "Bearer test-token")
            next_url = f"{url}?page.token=page-2" if len(requests) == 1 else None
            return httpx.Response(200, json={
                "data": {
                    "metrics": [{"clicks": len(requests), "spend": 1_234_567}],
                    "metrics_updated_at": "2026-12-05T04:00:00Z",
                },
                "pagination": {"next_url": next_url},
            })

        client = httpx.Client
        with patch.object(oauth, "load_grant", return_value=oauth.Grant("test-token", 0)), \
                patch.object(httpx, "Client", side_effect=lambda **args: client(transport=httpx.MockTransport(report), **args)):
            result = reddit.get_performance(
                "a2_test", "2026-12-01T00:00:00Z", "2026-12-05T00:00:00Z", ["AD_ID"],
            )

        self.assertEqual([str(request.url) for request in requests], [f"{url}?page.size=100", f"{url}?page.token=page-2"])
        self.assertEqual(requests[0].content, requests[1].content)
        self.assertIn(b'"breakdowns":["AD_ID"]', requests[0].content)
        self.assertEqual(result["data"], [{"clicks": 1, "spend": 1_234_567}, {"clicks": 2, "spend": 1_234_567}])
        self.assertEqual(result["metrics_updated_at"], "2026-12-05T04:00:00Z")

    def test_list_cannot_send_grant_to_another_origin_or_endpoint(self):
        for next_url in ("https://example.com/", f"{reddit.ADS_API}/me"):
            with self.subTest(next_url=next_url):
                def listing(_request: httpx.Request) -> httpx.Response:
                    return httpx.Response(200, json={"data": [{"id": "test"}], "pagination": {"next_url": next_url}})

                client = httpx.Client
                with patch.object(oauth, "load_grant", return_value=oauth.Grant("test-token", 0)), \
                        patch.object(httpx, "Client", side_effect=lambda **args: client(transport=httpx.MockTransport(listing), **args)):
                    with self.assertRaisesRegex(reddit.RedditAdsError, "outside the requested endpoint"):
                        reddit.list_businesses()


class RedditCopyTests(unittest.TestCase):
    def setUp(self):
        self.config = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": self.config}))
        self.enterContext(patch.object(oauth, "load_grant", return_value=oauth.Grant("test-token", 0, ("adsread", "adsedit"))))
        self.ad = {"id": "source", "ad_account_id": "a2_test", "ad_group_id": "group", "campaign_id": "campaign",
                   "name": "Inference", "post_id": "t3_post", "configured_status": "ACTIVE", "click_url": None}
        self.group = {"id": "group", "name": "Audience", "ad_account_id": "a2_test", "campaign_id": "campaign",
                      "configured_status": "ACTIVE", "targeting": {"geolocations": ["US", "CA"], "expand_targeting": False}}
        self.post = {"id": "t3_post", "creative": {"type": "TEXT", "headline": "17.5% off", "body": "Pricing link and original inline artwork"}}
        self.campaign = {"id": "campaign", "name": "Inference", "ad_account_id": "a2_test", "configured_status": "ACTIVE",
                         "objective": "CLICKS", "goal_type": "DAILY_SPEND", "goal_value": 10_000_000}
        self.new_ad = None
        self.attempts = 0
        self.timeout = False
        client = httpx.Client
        self.enterContext(patch.object(httpx, "Client", side_effect=lambda **kwargs: client(
            transport=httpx.MockTransport(self.request), **kwargs,
        )))

    def request(self, request):
        path = request.url.path.removeprefix("/api/v3")
        if request.method == "POST":
            self.assertEqual(path, "/ad_accounts/a2_test/ads")
            self.attempts += 1
            payload = json.loads(request.content)["data"]
            self.assertEqual(payload, {"name": "Inference paused", "post_id": "t3_post", "ad_group_id": "group",
                                       "configured_status": "PAUSED"})
            self.new_ad = {**self.ad, **payload, "id": "copy"}
            if self.timeout:
                raise httpx.ReadTimeout("timeout")
            return httpx.Response(201, json={"data": self.new_ad})
        if path == "/ad_accounts/a2_test/ads":
            return httpx.Response(200, json={"data": [self.ad] + ([self.new_ad] if self.new_ad else []),
                                             "pagination": {"next_url": None}})
        resources = {"/ads/source": self.ad, "/structured_posts/t3_post": self.post,
                     "/ad_groups/group": self.group, "/campaigns/campaign": self.campaign, "/ads/copy": self.new_ad}
        return httpx.Response(200, json={"data": resources[path]})

    def preview(self):
        return reddit.preview_paused_copy("a2_test", "source", "Inference paused")

    def create(self, preview):
        return reddit.create_paused_copy("a2_test", "source", "Inference paused", preview["revision"])

    def test_paused_copy_is_verified_and_reused(self):
        preview = self.preview()
        self.group["targeting"]["geolocations"].reverse()
        for _ in range(2):
            result = self.create(preview)
            self.assertEqual(result["id"], "copy")
            self.assertEqual(result["configured_status"], "PAUSED")
        self.assertEqual(self.attempts, 1)
        self.assertEqual(self.ad["configured_status"], "ACTIVE")

    def test_timeout_is_reconciled_without_a_duplicate_write(self):
        preview = self.preview()
        self.timeout = True
        with self.assertRaises(reddit.RedditAdsError) as captured:
            self.create(preview)
        self.assertEqual(captured.exception.status, "outcome_unknown")
        self.assertEqual(self.create(preview)["id"], "copy")
        self.assertEqual(self.attempts, 1)

    def test_stale_preview_and_read_only_grant_are_blocked(self):
        preview = self.preview()
        self.group["targeting"]["expand_targeting"] = True
        with self.assertRaisesRegex(reddit.RedditAdsError, "creative or placement changed"):
            self.create(preview)
        with patch.object(oauth, "load_grant", return_value=oauth.Grant("read-only", 0)):
            with self.assertRaisesRegex(reddit.RedditAdsError, "authorize adsedit"):
                self.create(self.preview())
        self.assertEqual(self.attempts, 0)
