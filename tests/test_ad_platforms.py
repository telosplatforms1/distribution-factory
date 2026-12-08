"""TikTok, Apple Ads, Microsoft Advertising, Meta and X reporting connectors, with mocked API responses.

The response shapes follow each platform's official documentation as of December 2026.
None of these tests reach a live account.
"""

import io
import json
import os
import tempfile
import time
import unittest
import zipfile
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from campaign_mcp import (apple_ads, doctor, meta_ads, microsoft_ads, oauth, spend, summary, tiktok_ads,
                          x_ads)


class ProfileTestCase(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": directory}))
        for key in ("MICROSOFT_ADS_DEVELOPER_TOKEN",):
            os.environ.pop(key, None)
        self.requests: list[httpx.Request] = []

    def mock(self, module, handler, attribute="_client"):
        """Route a module's HTTP client through handler, keeping the headers it would send."""
        original = getattr(module, attribute)

        def build(*args, **kwargs):
            real = original(*args, **kwargs)
            headers = dict(real.headers)
            real.close()

            def record(request):
                self.requests.append(request)
                return handler(request)

            return httpx.Client(headers=headers, transport=httpx.MockTransport(record))

        self.enterContext(patch.object(module, attribute, side_effect=build))

    def approve_and_apply(self, platform, account, target, action, budget=None, level="campaign"):
        change = spend.prepare_spend_change(platform, account, target, action, budget, level)
        spend.approve_spend_change(change["change_id"], change["revision"])
        return change, spend.apply_spend_change(change["change_id"], change["revision"])


def tiktok_ok(data):
    return httpx.Response(200, json={"code": 0, "message": "OK", "request_id": "r", "data": data})


# ---------------------------------------------------------------------------
# TikTok


class TikTokTests(ProfileTestCase):
    def setUp(self):
        super().setUp()
        oauth.save_grant("tiktok", oauth.Grant("tt-token", time.time() + 3600, client_id="app"))
        oauth.save_app_settings("tiktok", {"app_id": "app", "advertiser_ids": ["7001"]})
        self.campaign = {"campaign_id": "1800", "campaign_name": "Spark US", "operation_status": "ENABLE",
                         "budget": 50.0, "budget_mode": "BUDGET_MODE_DAY"}
        self.writes = []

        def handler(request):
            path = request.url.path.removeprefix("/open_api/v1.3")
            params = dict(request.url.params)
            if path == "/advertiser/info/":
                return tiktok_ok({"list": [{"advertiser_id": "7001", "name": "Fieldnote", "currency": "USD",
                                            "timezone": "America/Toronto"}]})
            if path == "/campaign/get/":
                page = int(params.get("page", 1))
                if "filtering" in params:
                    return tiktok_ok({"list": [dict(self.campaign)], "page_info": {"page": 1, "total_page": 1}})
                rows = [{"campaign_id": f"c{page}", "campaign_name": f"Campaign {page}", "secret_field": "x"}]
                return tiktok_ok({"list": rows, "page_info": {"page": page, "total_page": 2}})
            if path == "/report/integrated/get/":
                return tiktok_ok({"list": [
                    {"dimensions": {"advertiser_id": "7001"},
                     "metrics": {"spend": "12.50", "impressions": "1000", "clicks": "40"}},
                ], "page_info": {"page": 1, "total_page": 1}})
            if path == "/campaign/update/":
                body = json.loads(request.content)
                self.writes.append((path, body))
                self.campaign["budget"] = body["budget"]
                return tiktok_ok({"campaign_id": "1800"})
            if path == "/campaign/status/update/":
                body = json.loads(request.content)
                self.writes.append((path, body))
                self.campaign["operation_status"] = body["operation_status"]
                return tiktok_ok({"campaign_ids": ["1800"]})
            return httpx.Response(404)

        self.mock(tiktok_ads, handler)

    def test_login_uses_auth_code_callback_and_keeps_secret_out_of_profile(self):
        token = httpx.Response(200, json={"code": 0, "message": "OK", "data": {
            "access_token": "new-token", "advertiser_ids": ["7001", "7002"], "scope": [4, 5]}})
        with patch.object(oauth, "await_authorization", return_value=("the-code", "http://127.0.0.1:8765/tiktok/callback")) as consent, \
                patch.object(httpx, "post", return_value=token) as exchange:
            result = tiktok_ads.login("app", "app-secret")
        self.assertEqual(result["status"], "connected")
        self.assertEqual(consent.call_args.kwargs["code_param"], "auth_code")
        self.assertEqual(consent.call_args.kwargs["path"], "/tiktok/callback")
        self.assertEqual(exchange.call_args.kwargs["json"], {"app_id": "app", "secret": "app-secret", "auth_code": "the-code"})
        profile = oauth.credential_path("tiktok").parent
        for path in profile.glob("tiktok*.json"):
            self.assertNotIn("app-secret", path.read_text())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(oauth.load_app_settings("tiktok")["advertiser_ids"], ["7001", "7002"])

    def test_lists_follow_pages_and_encode_array_parameters(self):
        result = tiktok_ads.list_campaigns("7001")
        self.assertEqual([row["campaign_id"] for row in result["data"]], ["c1", "c2"])
        self.assertNotIn("secret_field", result["data"][0])
        first = self.requests[0]
        self.assertEqual(first.headers["Access-Token"], "tt-token")
        self.assertIn("campaign_name", json.loads(first.url.params["fields"]))

    def test_report_flattens_dimensions_and_metrics(self):
        report = tiktok_ads.get_performance("7001", "2026-12-01", "2026-12-07", data_level="AUCTION_ADVERTISER")
        self.assertEqual(report["data"], [{"advertiser_id": "7001", "spend": "12.50", "impressions": "1000", "clicks": "40"}])
        params = self.requests[0].url.params
        self.assertEqual(params["report_type"], "BASIC")
        self.assertEqual(json.loads(params["dimensions"]), ["advertiser_id"])

    def test_nonzero_code_is_an_error_even_with_http_200(self):
        self.mock(tiktok_ads, lambda request: httpx.Response(200, json={"code": 40105, "message": "Access token invalid"}))
        with self.assertRaises(tiktok_ads.TikTokAdsError) as raised:
            tiktok_ads.list_campaigns("7001")
        self.assertEqual(raised.exception.status, "unauthorized")

    def test_budget_change_needs_approval_and_is_verified(self):
        change, result = self.approve_and_apply("tiktok", "7001", "1800", "set_daily_budget", "USD 80/day")
        self.assertEqual(change["before"]["daily_budget"], "USD 50/day")
        self.assertEqual(result["verified"]["daily_budget"], "USD 80/day")
        self.assertEqual(self.writes, [("/campaign/update/", {"advertiser_id": "7001", "campaign_id": "1800", "budget": 80.0})])

    def test_pause_uses_status_update(self):
        _, result = self.approve_and_apply("tiktok", "7001", "1800", "pause")
        self.assertEqual(result["verified"]["status"], "paused")
        self.assertEqual(self.writes[0][1]["operation_status"], "DISABLE")

    def test_campaign_without_budget_points_to_ad_groups(self):
        self.campaign["budget_mode"] = "BUDGET_MODE_INFINITE"
        with self.assertRaisesRegex(spend.SpendError, "ad group"):
            spend.prepare_spend_change("tiktok", "7001", "1800", "set_daily_budget", "USD 80/day")

    def test_summary_source(self):
        currency, rows = tiktok_ads.summary_totals({"advertiser_id": "7001", "currency": "USD"},
                                                   date(2026, 12, 1), date(2026, 12, 7))
        self.assertEqual((currency, rows), ("USD", [(tiktok_ads.Decimal("12.50"), 1000, 40)]))


# ---------------------------------------------------------------------------
# Apple Ads


def _ec_key() -> tuple[str, ec.EllipticCurvePrivateKey]:
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                            serialization.NoEncryption()).decode()
    return pem, key


class AppleAdsTests(ProfileTestCase):
    def setUp(self):
        super().setUp()
        self.campaign = {"id": 555, "name": "Brand US", "adAccountId": 123, "status": "ENABLED",
                         "dailyBudget": {"value": {"amount": "100.00", "currency": "USD"}}, "deleted": False}
        self.writes = []

        def handler(request):
            path = request.url.path.removeprefix("/v1")
            if path == "/acls":
                return httpx.Response(200, json={"result": {"acls": [
                    {"adAccount": {"id": 123, "name": "Fieldnote", "orgId": 40669820}, "roles": ["Admin"]}]}})
            if path == "/campaigns/query":
                body = json.loads(request.content)
                offset = body["pagination"]["offset"]
                return httpx.Response(200, json={"result": [{"id": 555 + offset, "name": "c", "internal": 1}],
                                                  "pagination": {"offset": offset, "pageSize": 1000, "totalCount": 2}})
            if path == "/reports/apps/campaigns/query":
                self.report_body = json.loads(request.content)
                return httpx.Response(200, json={"result": {"rows": [
                    {"metadata": {"id": 555}, "totalMetrics": {
                        "localSpend": {"amount": "500.00", "currency": "USD"}, "impressions": 50000, "taps": 2500}},
                ], "summary": {}}, "pagination": {"totalCount": 1, "offset": 0, "pageSize": 1000}})
            if path == "/campaigns/555" and request.method == "GET":
                return httpx.Response(200, json={"result": dict(self.campaign)})
            if path == "/campaigns/555" and request.method == "PUT":
                body = json.loads(request.content)
                self.writes.append(body)
                self.campaign.update(body)
                return httpx.Response(200, json={"result": dict(self.campaign)})
            return httpx.Response(404)

        self.mock(apple_ads, handler)

    def _token(self, expires_in=3600):
        return httpx.Response(200, json={"access_token": "apple-token", "token_type": "Bearer",
                                         "expires_in": expires_in, "scope": "searchadsorg"})

    def _login(self):
        pem, key = _ec_key()
        path = oauth.credential_path("tmp").parent / "private-key.pem"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(pem)
        with patch.object(httpx, "post", return_value=self._token()) as token:
            apple_ads.login("SEARCHADS.client", "SEARCHADS.team", "key-1", path)
        return key, pem, token

    def test_client_secret_follows_apple_claims(self):
        pem, key = _ec_key()
        secret, expires = apple_ads.make_client_secret("SEARCHADS.client", "SEARCHADS.team", "key-1", pem, now=1_000)
        self.assertEqual(jwt.get_unverified_header(secret), {"alg": "ES256", "kid": "key-1", "typ": "JWT"})
        claims = jwt.decode(secret, key.public_key(), algorithms=["ES256"], audience="https://appleid.apple.com",
                            options={"verify_exp": False})
        self.assertEqual(claims["sub"], "SEARCHADS.client")
        self.assertEqual(claims["iss"], "SEARCHADS.team")
        self.assertLess(claims["exp"] - claims["iat"], 180 * 24 * 3600)

    def test_login_saves_the_signed_secret_but_not_the_private_key(self):
        _, pem, token = self._login()
        self.assertEqual(token.call_args.kwargs["data"]["grant_type"], "client_credentials")
        self.assertEqual(token.call_args.kwargs["data"]["scope"], "searchadsorg")
        saved = oauth.credential_path("apple").read_text()
        self.assertNotIn("PRIVATE KEY", saved)
        self.assertNotIn(pem.splitlines()[1], saved)
        self.assertEqual(oauth.credential_path("apple").stat().st_mode & 0o777, 0o600)
        self.assertEqual(doctor.apple_local_check()["status"], "ok")

    def test_expired_access_token_is_minted_again_from_the_saved_secret(self):
        self._login()
        settings = json.loads(oauth.credential_path("apple").read_text())
        oauth.save_private_json(oauth.credential_path("apple"), {**settings, "expires_at": time.time() - 1})
        with patch.object(httpx, "post", return_value=self._token()) as token:
            grant = apple_ads.load_grant()
        self.assertEqual(grant.access_token, "apple-token")
        self.assertEqual(token.call_args.kwargs["data"]["client_secret"], settings["client_secret"])

    def test_queries_page_and_send_the_ad_account_context(self):
        self._login()
        result = apple_ads.list_campaigns("123")
        self.assertEqual([row["id"] for row in result["data"]], [555, 556])
        self.assertNotIn("internal", result["data"][0])
        query = [request for request in self.requests if request.url.path == "/v1/campaigns/query"]
        self.assertEqual(query[0].headers["X-AP-Context"], "adAccountId=123")
        self.assertEqual(json.loads(query[1].content)["pagination"]["offset"], 1)

    def test_summary_reads_local_spend_and_taps(self):
        self._login()
        currency, rows = apple_ads.summary_totals({"id": 123}, date(2026, 12, 1), date(2026, 12, 7))
        self.assertEqual(currency, "USD")
        self.assertEqual(rows, [(apple_ads.Decimal("500.00"), 50000, 2500)])
        self.assertEqual(self.report_body["timeRange"], {"start": "2026-12-01", "end": "2026-12-07", "timeZone": "UTC"})

    def test_budget_change_sends_money_object(self):
        self._login()
        _, result = self.approve_and_apply("apple", "123", "555", "set_daily_budget", "USD 120/day")
        self.assertEqual(self.writes, [{"dailyBudget": {"value": {"amount": "120.00", "currency": "USD"}}}])
        self.assertEqual(result["verified"]["daily_budget"], "USD 120/day")

    def test_pause_sends_status(self):
        self._login()
        self.approve_and_apply("apple", "123", "555", "pause")
        self.assertEqual(self.writes, [{"status": "PAUSED"}])


# ---------------------------------------------------------------------------
# Microsoft Advertising


def _report_zip(rows: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("report.csv", "﻿" + rows)
    return buffer.getvalue()


class MicrosoftAdsTests(ProfileTestCase):
    def setUp(self):
        super().setUp()
        oauth.save_grant("microsoft", oauth.Grant("ms-token", time.time() + 3600, (microsoft_ads.ADS_SCOPE,),
                                                  "refresh-1", client_id="entra-app"))
        oauth.save_app_settings("microsoft", {"client_id": "entra-app", "developer_token": "dev-token"})
        self.campaign = {"Id": "900", "Name": "Search US", "Status": "Active", "BudgetType": "DailyBudgetStandard",
                         "DailyBudget": 20.0, "BudgetId": None}
        self.writes = []
        self.polls = 0

        def handler(request):
            path = request.url.path
            body = json.loads(request.content) if request.content else {}
            if path.endswith("/User/Query"):
                return httpx.Response(200, json={"User": {"Id": "1"}, "CustomerRoles": [
                    {"CustomerId": "5000", "AccountIds": ["7"], "RoleId": 41}]})
            if path.endswith("/AccountsInfo/Query"):
                return httpx.Response(200, json={"AccountsInfo": [
                    {"Id": "7", "Name": "Fieldnote", "Number": "F1", "AccountLifeCycleStatus": "Active"}]})
            if path.endswith("/Account/Query"):
                return httpx.Response(200, json={"Account": {"Id": "7", "CurrencyCode": "CAD", "TimeZone": "EasternTimeUSCanada"}})
            if path.endswith("/Campaigns/QueryByIds"):
                return httpx.Response(200, json={"Campaigns": [dict(self.campaign)], "PartialErrors": []})
            if path.endswith("/Campaigns") and request.method == "PUT":
                self.writes.append(body)
                update = body["Campaigns"][0]
                self.campaign.update({key: value for key, value in update.items() if key != "Id"})
                return httpx.Response(200, json={"PartialErrors": []})
            if path.endswith("/GenerateReport/Submit"):
                self.report_request = body["ReportRequest"]
                return httpx.Response(200, json={"ReportRequestId": "rr-1"})
            if path.endswith("/GenerateReport/Poll"):
                self.polls += 1
                status = "Pending" if self.polls == 1 else "Success"
                return httpx.Response(200, json={"ReportRequestStatus": {
                    "Status": status, "ReportDownloadUrl": "https://download.example/report.zip" if status == "Success" else None}})
            return httpx.Response(404)

        self.mock(microsoft_ads, handler)
        self.enterContext(patch.object(microsoft_ads.time, "sleep"))
        self.enterContext(patch.object(httpx, "get", return_value=httpx.Response(
            200, content=_report_zip('"AccountId","AccountName","CurrencyCode","Spend","Impressions","Clicks"\n'
                                     '"7","Fieldnote","CAD","1,234.50","20000","310"\n'),
            request=httpx.Request("GET", "https://download.example/report.zip"))))

    def test_accounts_come_from_customer_roles_with_developer_token(self):
        accounts = microsoft_ads.list_accounts()["data"]
        self.assertEqual(accounts, [{"id": "7", "name": "Fieldnote", "number": "F1", "status": "Active",
                                     "pause_reason": None, "customer_id": "5000"}])
        self.assertEqual(self.requests[0].headers["DeveloperToken"], "dev-token")
        self.assertEqual(self.requests[0].headers["Authorization"], "Bearer ms-token")

    def test_report_is_submitted_polled_and_unzipped(self):
        currency, rows = microsoft_ads.summary_totals({"id": "7", "customer_id": "5000"}, date(2026, 12, 1), date(2026, 12, 7))
        self.assertEqual(currency, "CAD")
        self.assertEqual(rows, [(microsoft_ads.Decimal("1234.50"), 20000, 310)])
        request = self.report_request
        self.assertEqual(request["Type"], "AccountPerformanceReportRequest")
        self.assertEqual(request["Time"]["CustomDateRangeStart"], {"Day": 1, "Month": 12, "Year": 2026})
        self.assertEqual(request["Time"]["ReportTimeZone"], "EasternTimeUSCanada")
        self.assertEqual(request["Scope"], {"AccountIds": ["7"]})
        report_calls = [r for r in self.requests if "Reporting" in r.url.path]
        self.assertEqual(report_calls[0].headers["CustomerAccountId"], "7")
        self.assertEqual(report_calls[0].headers["CustomerId"], "5000")

    def test_pause_writes_campaign_status_after_approval(self):
        _, result = self.approve_and_apply("microsoft", "7", "900", "pause")
        self.assertEqual(self.writes, [{"AccountId": "7", "Campaigns": [{"Id": "900", "Status": "Paused"}]}])
        self.assertEqual(result["verified"]["status"], "paused")

    def test_budget_change_uses_account_currency(self):
        change, _ = self.approve_and_apply("microsoft", "7", "900", "set_daily_budget", "CAD 35/day")
        self.assertEqual(change["before"]["daily_budget"], "CAD 20/day")
        self.assertEqual(self.writes[0]["Campaigns"][0], {"Id": "900", "DailyBudget": 35.0})

    def test_shared_budget_is_not_changed(self):
        self.campaign["BudgetId"] = "4444"
        with self.assertRaisesRegex(spend.SpendError, "shared budget"):
            spend.prepare_spend_change("microsoft", "7", "900", "set_daily_budget", "CAD 35/day")

    def test_partial_errors_reject_the_write(self):
        self.mock(microsoft_ads, lambda request: httpx.Response(200, json={"PartialErrors": [
            {"Code": 1100, "ErrorCode": "CampaignServiceCannotUpdateSharedBudget", "Message": "Shared budget"}]}),
            attribute="_session")
        with self.assertRaisesRegex(microsoft_ads.MicrosoftAdsError, "Shared budget"):
            microsoft_ads.write_spend_change({"ref": {"account": "7", "customer": "5000", "campaign": "900"},
                                              "after": {"status": "paused"}})

    def test_expired_token_refreshes_with_the_saved_client_id(self):
        oauth.save_grant("microsoft", oauth.Grant("old", time.time() - 10, (microsoft_ads.ADS_SCOPE,), "refresh-1",
                                                  client_id="entra-app"))
        refreshed = oauth.Grant("ms-token-2", time.time() + 3600, (microsoft_ads.ADS_SCOPE,), "refresh-2")
        with patch.object(oauth, "exchange_code", return_value=refreshed) as exchange:
            grant = oauth.load_grant("microsoft", microsoft_ads.LOGIN)
        self.assertEqual(grant.access_token, "ms-token-2")
        self.assertEqual(exchange.call_args.args[1]["refresh_token"], "refresh-1")
        self.assertEqual(exchange.call_args.args[1]["client_id"], "entra-app")
        self.assertNotIn("client_secret", exchange.call_args.args[1])

    def test_broker_grants_call_through_the_broker_relay_without_a_developer_token(self):
        grant = oauth.Grant("ms-token", time.time() + 3600, (microsoft_ads.ADS_SCOPE,), "refresh-1",
                            issuer="https://broker.example/api/campaign-mcp")
        broker = oauth.SignInBroker(refresh=lambda provider, grant: grant, signed_out_message="",
                                    api_relay=lambda provider: "https://broker.example/api/campaign-mcp/v1/microsoft/api")
        oauth.save_app_settings("microsoft", {})
        self.enterContext(patch.object(oauth, "sign_in_broker", return_value=broker))
        sent = []
        transport = httpx.MockTransport(lambda request: sent.append(request) or httpx.Response(200, json={}))
        real_client = httpx.Client
        self.enterContext(patch.object(httpx, "Client", lambda **options: real_client(transport=transport, **options)))
        with MICROSOFT_CLIENT(grant, None, "5000") as client:
            client.post(f"{microsoft_ads.CAMPAIGN_API}/Campaigns/QueryByIds", json={})
        self.assertEqual(str(sent[0].url), "https://broker.example/api/campaign-mcp/v1/microsoft/api/"
                                           "campaign/CampaignManagement/v13/Campaigns/QueryByIds")
        self.assertEqual(sent[0].headers["host"], "broker.example")
        self.assertNotIn("developertoken", sent[0].headers)
        self.assertEqual(sent[0].headers["customerid"], "5000")


MICROSOFT_CLIENT = microsoft_ads._client


# ---------------------------------------------------------------------------
# Meta and X in ads_summary


class MetaTests(ProfileTestCase):
    def setUp(self):
        super().setUp()
        oauth.save_grant("meta", oauth.Grant("meta-token", time.time() + 3600, ("ads_read",)))

    def test_insights_use_time_range_and_follow_paging(self):
        def handler(request):
            if request.url.path.endswith("/insights"):
                if "after" not in request.url.params:
                    return httpx.Response(200, json={
                        "data": [{"account_currency": "EUR", "spend": "10.10", "impressions": "900", "clicks": "12"}],
                        "paging": {"next": "https://graph.facebook.com/v27.0/act_42/insights?after=x"}})
                return httpx.Response(200, json={"data": [
                    {"account_currency": "EUR", "spend": "1.00", "impressions": "100", "clicks": "1"}]})
            return httpx.Response(404)

        self.mock(meta_ads, handler)
        currency, rows = meta_ads.summary_totals({"account_id": "42", "currency": "EUR"}, date(2026, 12, 1), date(2026, 12, 7))
        self.assertEqual(currency, "EUR")
        self.assertEqual(len(rows), 2)
        first = self.requests[0]
        self.assertEqual(first.url.path, "/v27.0/act_42/insights")
        self.assertEqual(json.loads(first.url.params["time_range"]), {"since": "2026-12-01", "until": "2026-12-07"})
        self.assertEqual(first.url.params["level"], "account")

    def test_pagination_outside_graph_is_refused(self):
        self.mock(meta_ads, lambda request: httpx.Response(200, json={
            "data": [], "paging": {"next": "https://evil.example/next"}}))
        with self.assertRaises(meta_ads.MetaAdsError):
            meta_ads.list_ad_accounts()


class XSummaryTests(ProfileTestCase):
    def setUp(self):
        super().setUp()
        oauth.save_grant("x", oauth.Grant("x-token", time.time() + 3600, ("ads.read",), "refresh", client_id="x"))

    def test_stats_split_into_seven_day_windows_and_sum_billed_micros(self):
        def handler(request):
            path = request.url.path
            if path.endswith("/funding_instruments"):
                return httpx.Response(200, json={"data": [{"id": "f", "currency": "USD", "deleted": False}]})
            if "/stats/accounts/" in path:
                return httpx.Response(200, json={"data_type": "stats", "data": [{"id": "18ce54d4x5t", "id_data": [
                    {"segment": None, "metrics": {"impressions": [1000], "clicks": [20],
                                                  "billed_charge_local_micro": [2_500_000]}}]}]})
            return httpx.Response(404)

        original = x_ads._rest_client

        def client():
            real = original()
            headers = dict(real.headers)
            real.close()

            def record(request):
                self.requests.append(request)
                return handler(request)
            return httpx.Client(headers=headers, transport=httpx.MockTransport(record))

        with patch.object(x_ads, "_rest_client", side_effect=client):
            currency, rows = x_ads.summary_totals({"id": "18ce54d4x5t"}, date(2026, 11, 22), date(2026, 12, 5))
        self.assertEqual(currency, "USD")
        self.assertEqual(rows, [(Decimal("2.5"), 1000, 20)] * 2)
        stats = [request for request in self.requests if "/stats/" in request.url.path]
        self.assertEqual([(r.url.params["start_time"], r.url.params["end_time"]) for r in stats],
                         [("2026-11-22", "2026-11-29"), ("2026-11-29", "2026-12-06")])
        self.assertEqual(stats[0].url.params["metric_groups"], "ENGAGEMENT,BILLING")
        self.assertEqual(stats[0].headers["Authorization"], "Bearer x-token")


class SummaryConnectionTests(ProfileTestCase):
    def test_unconnected_platforms_do_not_make_the_summary_partial(self):
        with patch.object(tiktok_ads, "summary_accounts", return_value={"7001": {"advertiser_id": "7001"}}), \
                patch.object(tiktok_ads, "summary_totals", return_value=("USD", [(tiktok_ads.Decimal("5"), 100, 2)])):
            result = summary.ads_summary(start_date="2026-12-01", end_date="2026-12-07")
        self.assertFalse(result["partial"])
        self.assertEqual(result["totals"]["spend"], 5)
        self.assertEqual(result["platforms"]["apple"]["status"], "not_connected")
        self.assertEqual(result["platforms"]["tiktok"]["status"], "ok")

    def test_an_explicitly_selected_platform_that_is_signed_out_is_reported(self):
        result = summary.ads_summary(start_date="2026-12-01", end_date="2026-12-07", platforms=["microsoft"])
        self.assertTrue(result["partial"])
        self.assertEqual(result["platforms"]["microsoft"]["issues"][0]["status"], "signed_out")


class DoctorPlatformTests(ProfileTestCase):
    def test_new_platforms_show_their_login_commands(self):
        report = doctor.run(("tiktok", "microsoft", "apple", "meta"))
        checks = {check["check"]: check for check in report["checks"]}
        self.assertTrue(report["healthy"])
        for name, provider in (("TikTok Ads", "tiktok"), ("Microsoft Advertising", "microsoft"),
                               ("Apple Ads", "apple"), ("Meta Ads", "meta")):
            self.assertEqual(checks[name]["status"], "warn")
            self.assertIn(f"--provider {provider}", checks[name]["fix"])

    def test_microsoft_needs_a_developer_token(self):
        oauth.save_grant("microsoft", oauth.Grant("t", time.time() + 3600, (microsoft_ads.ADS_SCOPE,), "r"))
        oauth.credential_path("microsoft").chmod(0o600)
        check = doctor.microsoft_local_check()
        self.assertEqual(check["status"], "warn")
        self.assertIn("developer token", check["detail"])


if __name__ == "__main__":
    unittest.main()
