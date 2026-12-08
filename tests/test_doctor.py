import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from campaign_mcp import doctor, oauth


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        env = {"XDG_CONFIG_HOME": self.home.name}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in ("CAMPAIGN_MCP_SANDBOX_FILE",
                    "XAI_API_KEY", "PERPLEXITY_API_KEY"):
            os.environ.pop(key, None)

    def _save(self, provider, *, expires_in=3600, refresh_token=None, scopes=("adsread",)):
        oauth.save_grant(provider, oauth.Grant("secret-access-value", time.time() + expires_in, scopes, refresh_token))
        oauth.credential_path(provider).chmod(0o600)

    def _by_name(self, report):
        return {check["check"]: check for check in report["checks"]}

    def test_fresh_install_is_healthy_with_nothing_connected(self):
        report = doctor.run(("linkedin", "reddit", "x"))
        checks = self._by_name(report)
        self.assertTrue(report["healthy"])
        self.assertEqual(report["connected_platforms"], [])
        self.assertEqual(checks["Reddit Ads"]["status"], "warn")
        self.assertIn("campaign-mcp login --provider reddit", checks["Reddit Ads"]["fix"])
        self.assertIn("campaign-mcp demo", doctor.render(report))

    def test_saved_grants_report_connected_expired_and_renewable(self):
        self._save("reddit")
        self._save("linkedin", expires_in=-10, scopes=("r_ads",))
        self._save("x", expires_in=-10, refresh_token="refresh", scopes=("ads.read",))
        report = doctor.run(("linkedin", "reddit", "x"))
        checks = self._by_name(report)
        self.assertEqual(checks["Reddit Ads"]["status"], "ok")
        self.assertEqual(checks["LinkedIn Ads"]["status"], "warn")
        self.assertIn("expired", checks["LinkedIn Ads"]["detail"])
        self.assertEqual(checks["X Ads"]["status"], "ok")
        self.assertEqual(report["connected_platforms"], ["reddit", "x"])
        self.assertNotIn("secret-access-value", json.dumps(report))

    def test_unreadable_grant_fails_the_run(self):
        path = oauth.credential_path("reddit")
        path.parent.mkdir(parents=True)
        path.write_text("not json")
        report = doctor.run(("reddit",))
        self.assertFalse(report["healthy"])
        self.assertEqual(self._by_name(report)["Reddit Ads"]["status"], "fail")

    def test_plugin_sign_in_broker_supplies_the_fix(self):
        broker = oauth.SignInBroker(refresh=lambda provider, grant: grant,
                                    signed_out_message="Sign in through the plugin.")
        oauth.set_sign_in_broker(broker)
        self.addCleanup(oauth.set_sign_in_broker, None)
        report = doctor.run(("reddit", "google"))
        checks = self._by_name(report)
        self.assertEqual(checks["Reddit Ads"]["fix"], "Sign in through the plugin.")
        self.assertEqual(checks["Google Ads"]["status"], "warn")

    def test_online_check_runs_only_for_connected_platforms(self):
        self._save("reddit")
        with patch("campaign_mcp.reddit.connection_status",
                   return_value={"status": "unauthorized", "message": "Reddit rejected the token."}) as status, \
                patch("campaign_mcp.linkedin.connection_status") as linkedin_status:
            report = doctor.run(("reddit", "linkedin"), online=True)
        status.assert_called_once()
        linkedin_status.assert_not_called()
        checks = self._by_name(report)
        self.assertEqual(checks["Reddit Ads API"]["status"], "fail")
        self.assertEqual(report["connected_platforms"], [])
        self.assertFalse(report["healthy"])

    def test_relative_sandbox_path_fails(self):
        os.environ["CAMPAIGN_MCP_SANDBOX_FILE"] = "relative.sqlite3"
        report = doctor.run(("reddit",))
        self.assertEqual(self._by_name(report)["Sandbox storage"]["status"], "fail")

    def test_research_keys_are_optional(self):
        report = doctor.run(("reddit",))
        self.assertEqual(self._by_name(report)["Research"]["status"], "warn")
        with patch.dict(os.environ, {"XAI_API_KEY": "a", "PERPLEXITY_API_KEY": "b"}):
            report = doctor.run(("reddit",))
        self.assertEqual(self._by_name(report)["Research"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
