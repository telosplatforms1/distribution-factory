import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx
from mcp.server.fastmcp import FastMCP

from campaign_mcp import catalog, cli, google, oauth, reddit, spend


class SpendTestCase(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": directory}))


class GoogleSpendTests(SpendTestCase):
    def setUp(self):
        super().setUp()
        self.campaign = {"resourceName": "customers/1234567890/campaigns/55", "name": "Search US", "status": "ENABLED"}
        self.budget = {"resourceName": "customers/1234567890/campaignBudgets/9", "amountMicros": "10000000",
                       "explicitlyShared": False, "period": "DAILY"}
        self.enterContext(patch.object(google, "_headers", return_value={}))
        self.enterContext(patch.object(google, "_query", side_effect=lambda *_: [{
            "campaign": dict(self.campaign), "campaignBudget": dict(self.budget), "customer": {"currencyCode": "USD"},
        }]))

        def mutate(_client, path, payload):
            self.writes.append((path, payload))
            operation = payload["mutateOperations"][0]
            if "campaignBudgetOperation" in operation:
                self.budget["amountMicros"] = operation["campaignBudgetOperation"]["update"]["amountMicros"]
            else:
                self.campaign["status"] = operation["campaignOperation"]["update"]["status"]
            return {}

        self.writes = []
        self.enterContext(patch.object(google, "_request", side_effect=mutate))

    def test_budget_change_needs_approval_then_writes_once_and_verifies(self):
        change = spend.prepare_spend_change("google", "123-456-7890", "55", "set_daily_budget", "USD 25/day")
        self.assertEqual(change["before"]["daily_budget"], "USD 10/day")
        self.assertEqual(change["after"], {"daily_budget": "USD 25/day"})
        self.assertIn(change["change_id"], change["approve_command"])
        self.assertEqual(self.writes, [])

        with self.assertRaisesRegex(spend.SpendError, "approve-spend"):
            spend.apply_spend_change(change["change_id"], change["revision"])
        with self.assertRaises(spend.SpendError):
            spend.approve_spend_change(change["change_id"], "wrong-revision")
        self.assertEqual(self.writes, [])

        spend.approve_spend_change(change["change_id"], change["revision"])
        result = spend.apply_spend_change(change["change_id"], change["revision"])
        self.assertEqual(result["verified"]["daily_budget"], "USD 25/day")
        self.assertEqual(len(self.writes), 1)
        path, payload = self.writes[0]
        self.assertEqual(path, "customers/1234567890/googleAds:mutate")
        self.assertEqual(payload["mutateOperations"], [{"campaignBudgetOperation": {
            "update": {"resourceName": self.budget["resourceName"], "amountMicros": "25000000"},
            "updateMask": "amountMicros",
        }}])

        again = spend.apply_spend_change(change["change_id"], change["revision"])
        self.assertTrue(again["already_applied"])
        self.assertEqual(len(self.writes), 1)
        with self.assertRaisesRegex(spend.SpendError, "already applied"):
            spend.approve_spend_change(change["change_id"], change["revision"])

    def test_pause_is_refused_when_the_live_value_moved(self):
        change = spend.prepare_spend_change("google", "1234567890", "55", "set_daily_budget", "USD 25/day")
        spend.approve_spend_change(change["change_id"], change["revision"])
        self.budget["amountMicros"] = "50000000"
        with self.assertRaisesRegex(spend.SpendError, "changed since"):
            spend.apply_spend_change(change["change_id"], change["revision"])
        self.assertEqual(self.writes, [])

    def test_unrelated_change_does_not_block_and_pause_writes_status(self):
        change = spend.prepare_spend_change("google", "1234567890", "55", "pause")
        spend.approve_spend_change(change["change_id"], change["revision"])
        self.budget["amountMicros"] = "50000000"
        self.assertEqual(spend.apply_spend_change(change["change_id"], change["revision"])["verified"]["status"], "paused")
        self.assertEqual(self.writes[0][1]["mutateOperations"][0]["campaignOperation"],
                         {"update": {"resourceName": self.campaign["resourceName"], "status": "PAUSED"}, "updateMask": "status"})

    def test_retry_after_lost_response_does_not_write_again(self):
        change = spend.prepare_spend_change("google", "1234567890", "55", "pause")
        spend.approve_spend_change(change["change_id"], change["revision"])
        self.campaign["status"] = "PAUSED"  # The earlier write landed but its response was lost.
        self.assertEqual(spend.apply_spend_change(change["change_id"], change["revision"])["verified"]["status"], "paused")
        self.assertEqual(self.writes, [])

    def test_proposals_are_validated(self):
        with self.assertRaisesRegex(spend.SpendError, "account currency"):
            spend.prepare_spend_change("google", "1234567890", "55", "set_daily_budget", "EUR 25/day")
        with self.assertRaisesRegex(spend.SpendError, "account currency"):
            spend.prepare_spend_change("google", "1234567890", "55", "set_daily_budget", "USD -5/day")
        with self.assertRaisesRegex(spend.SpendError, "already active"):
            spend.prepare_spend_change("google", "1234567890", "55", "resume")
        with self.assertRaisesRegex(spend.SpendError, "daily_budget"):
            spend.prepare_spend_change("google", "1234567890", "55", "pause", "USD 25/day")
        with self.assertRaisesRegex(spend.SpendError, "campaigns"):
            spend.prepare_spend_change("google", "1234567890", "55", "pause", level="ad_group")
        self.budget["explicitlyShared"] = True
        with self.assertRaisesRegex(spend.SpendError, "shared budget"):
            spend.prepare_spend_change("google", "1234567890", "55", "set_daily_budget", "USD 25/day")
        self.assertEqual(spend.list_spend_changes()["changes"], [])


class MockApi:
    """A tiny provider API: GET returns stored records, writes update them."""

    def __init__(self, records):
        self.records = records
        self.writes = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET":
            return httpx.Response(200, json=self.records[path])
        body = json.loads(request.content)
        self.writes.append((request.method, path, dict(request.headers), body))
        return self.update(path, body)

    def install(self, test):
        client = httpx.Client
        test.enterContext(patch.object(
            httpx, "Client", side_effect=lambda **args: client(transport=httpx.MockTransport(self), **args)))


class LinkedInApi(MockApi):
    def update(self, path, body):
        self.records[path].update(body["patch"]["$set"])
        return httpx.Response(204)


class LinkedInSpendTests(SpendTestCase):
    def setUp(self):
        super().setUp()
        self.api = LinkedInApi({
            "/rest/adAccounts/789": {"id": 789, "currency": "CAD"},
            "/rest/adAccounts/789/adCampaigns/123": {
                "account": "urn:li:sponsoredAccount:789", "name": "Founders", "status": "ACTIVE",
                "dailyBudget": {"amount": "40.00", "currencyCode": "CAD"},
            },
        })
        self.api.install(self)

    def test_pause_then_resume_use_partial_updates_with_write_scope(self):
        with patch.object(oauth, "load_grant", return_value=oauth.Grant("token", 0, scopes=("r_ads",))):
            change = spend.prepare_spend_change("linkedin", "789", "123", "pause")
            self.assertEqual(change["before"]["daily_budget"], "CAD 40/day")
            spend.approve_spend_change(change["change_id"], change["revision"])
            with self.assertRaisesRegex(spend.SpendError, "rw_ads"):
                spend.apply_spend_change(change["change_id"], change["revision"])
        self.assertEqual(self.api.writes, [])

        with patch.object(oauth, "load_grant", return_value=oauth.Grant("token", 0, scopes=("rw_ads",))):
            result = spend.apply_spend_change(change["change_id"], change["revision"])
            self.assertEqual(result["verified"]["status"], "paused")
            method, path, headers, body = self.api.writes[0]
            self.assertEqual((method, path), ("POST", "/rest/adAccounts/789/adCampaigns/123"))
            self.assertEqual(headers["x-restli-method"], "PARTIAL_UPDATE")
            self.assertEqual(body, {"patch": {"$set": {"status": "PAUSED"}}})

            resume = spend.prepare_spend_change("linkedin", "789", "123", "resume")
            spend.approve_spend_change(resume["change_id"], resume["revision"])
            spend.apply_spend_change(resume["change_id"], resume["revision"])
            self.assertEqual(self.api.writes[1][3], {"patch": {"$set": {"status": "ACTIVE"}}})

            budget = spend.prepare_spend_change("linkedin", "789", "123", "set_daily_budget", "CAD 55.50/day")
            spend.approve_spend_change(budget["change_id"], budget["revision"])
            self.assertEqual(spend.apply_spend_change(budget["change_id"], budget["revision"])["verified"]["daily_budget"],
                             "CAD 55.5/day")
            self.assertEqual(self.api.writes[2][3],
                             {"patch": {"$set": {"dailyBudget": {"amount": "55.5", "currencyCode": "CAD"}}}})

    def test_campaign_from_another_account_is_refused(self):
        self.api.records["/rest/adAccounts/789/adCampaigns/123"]["account"] = "urn:li:sponsoredAccount:1"
        with patch.object(oauth, "load_grant", return_value=oauth.Grant("token", 0, scopes=("rw_ads",))):
            with self.assertRaisesRegex(spend.SpendError, "this account"):
                spend.prepare_spend_change("linkedin", "789", "123", "pause")


class RedditApi(MockApi):
    def update(self, path, body):
        self.records[path]["data"].update(body["data"])
        return httpx.Response(200, json={"data": self.records[path]["data"]})


class RedditSpendTests(SpendTestCase):
    def setUp(self):
        super().setUp()
        self.api = RedditApi({
            "/api/v3/ad_accounts/a2_test": {"data": {"id": "a2_test", "currency": "USD"}},
            "/api/v3/campaigns/c1": {"data": {
                "ad_account_id": "a2_test", "name": "Launch", "configured_status": "ACTIVE",
                "is_campaign_budget_optimization": False,
            }},
            "/api/v3/ad_groups/g1": {"data": {
                "ad_account_id": "a2_test", "name": "Developers", "configured_status": "PAUSED",
                "goal_type": "DAILY_SPEND", "goal_value": 20_000_000,
            }},
        })
        self.api.install(self)
        self.enterContext(patch.object(oauth, "load_grant",
                                       return_value=oauth.Grant("token", 0, scopes=("adsread", "adsedit"))))

    def test_ad_group_budget_and_resume_use_patch_in_microcurrency(self):
        change = spend.prepare_spend_change("reddit", "a2_test", "g1", "set_daily_budget", "USD 35/day", level="ad_group")
        self.assertEqual(change["before"]["daily_budget"], "USD 20/day")
        spend.approve_spend_change(change["change_id"], change["revision"])
        spend.apply_spend_change(change["change_id"], change["revision"])
        self.assertEqual(self.api.writes[0][:2], ("PATCH", "/api/v3/ad_groups/g1"))
        self.assertEqual(self.api.writes[0][3], {"data": {"goal_value": 35_000_000}})

        resume = spend.prepare_spend_change("reddit", "a2_test", "g1", "resume", level="ad_group")
        spend.approve_spend_change(resume["change_id"], resume["revision"])
        self.assertEqual(spend.apply_spend_change(resume["change_id"], resume["revision"])["verified"]["status"], "active")
        self.assertEqual(self.api.writes[1][3], {"data": {"configured_status": "ACTIVE"}})

    def test_campaign_budget_without_cbo_points_to_ad_groups(self):
        with self.assertRaisesRegex(spend.SpendError, "ad group budget"):
            spend.prepare_spend_change("reddit", "a2_test", "c1", "set_daily_budget", "USD 35/day")
        pause = spend.prepare_spend_change("reddit", "a2_test", "c1", "pause")
        spend.approve_spend_change(pause["change_id"], pause["revision"])
        spend.apply_spend_change(pause["change_id"], pause["revision"])
        method, path, _headers, body = self.api.writes[0]
        self.assertEqual((method, path, body), ("PATCH", "/api/v3/campaigns/c1", {"data": {"configured_status": "PAUSED"}}))

    def test_rejected_write_is_reported_and_not_recorded(self):
        self.api.update = lambda path, body: httpx.Response(400)
        change = spend.prepare_spend_change("reddit", "a2_test", "c1", "pause")
        spend.approve_spend_change(change["change_id"], change["revision"])
        with self.assertRaisesRegex(spend.SpendError, "rejected the write"):
            spend.apply_spend_change(change["change_id"], change["revision"])
        self.assertIsNone(spend.get_spend_change(change["change_id"])["result"])


class SpendApprovalSurfaceTests(SpendTestCase):
    def test_approval_is_only_available_from_an_interactive_terminal(self):
        local = FastMCP("local")
        catalog.register_tools(local)
        names = {tool.name for tool in local._tool_manager.list_tools()}
        self.assertTrue({"prepare_spend_change", "apply_spend_change", "get_spend_state"} <= names)
        self.assertFalse({name for name in names if "approve" in name and "spend" in name})

        hosted = FastMCP("hosted")
        catalog.register_tools(hosted, hosted=True, state_enabled=True)
        self.assertFalse([tool.name for tool in hosted._tool_manager.list_tools() if "spend" in tool.name])

        with patch.object(sys, "argv", ["campaign-mcp", "approve-spend", "id", "rev"]), \
                patch.object(sys.stdin, "isatty", return_value=False), \
                self.assertRaises(SystemExit) as exit_:
            cli.main()
        self.assertEqual(exit_.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
