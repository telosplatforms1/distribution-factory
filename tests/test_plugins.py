import unittest
from unittest.mock import patch

from mcp.types import ToolAnnotations

from campaign_mcp import catalog, plugins


def set_campaign_research_topic(topic: str) -> dict:
    """Replacement research tool."""
    return {"topic": topic}


def extra_tool() -> str:
    """An added tool."""
    return "ok"


class FakeEntryPoint:
    def __init__(self, name, value):
        self.name, self.value = name, value

    def load(self):
        return self.value


class PluginTests(unittest.TestCase):
    def test_core_catalog_has_no_hosted_sign_in(self):
        names = {catalog.tool_name(tool) for tool in catalog.TOOLS}
        self.assertNotIn("connect_ad_accounts", names)
        self.assertNotIn("complete_ad_sign_in", names)

    def test_plugin_tools_add_or_replace_core_tools(self):
        annotations = ToolAnnotations()
        merged = catalog.merge_tools((
            catalog.Tool(set_campaign_research_topic, annotations),
            catalog.Tool(extra_tool, annotations),
        ))
        by_name = {catalog.tool_name(tool): tool for tool in merged}
        self.assertEqual(len(merged), len(catalog.TOOLS) + 1)
        self.assertIs(by_name["set_campaign_research_topic"].function, set_campaign_research_topic)
        self.assertIs(by_name["extra_tool"].function, extra_tool)

    def test_load_plugins_runs_setup_and_skips_invalid_entries(self):
        calls = []
        plugin = plugins.Plugin(name="example", setup=lambda: calls.append("setup"))
        entries = [FakeEntryPoint("example", plugin), FakeEntryPoint("broken", object())]
        with patch.object(plugins, "entry_points", return_value=entries):
            self.assertEqual(plugins.load_plugins(), (plugin,))
        self.assertEqual(calls, ["setup"])


class GatewayLoginTests(unittest.TestCase):
    def setUp(self):
        from campaign_mcp import oauth
        self.oauth = oauth
        self.addCleanup(oauth.set_sign_in_broker, None)

    def _run(self, *args):
        import io
        import sys
        from contextlib import redirect_stderr, redirect_stdout

        from campaign_mcp import cli

        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["campaign-mcp", "login", *args]), redirect_stdout(out), redirect_stderr(err), \
                self.assertRaises(SystemExit) as raised:
            cli.main()
        return raised.exception.code, out.getvalue() + err.getvalue()

    def test_via_telos_without_the_package_explains_how_to_get_it(self):
        self.oauth.set_sign_in_broker(None)
        code, output = self._run("--via", "telos")
        self.assertEqual(code, 1)
        self.assertIn("campaign-mcp-telos", output)
        self.assertIn("--client-id", output)

    def test_via_gateway_signs_in_to_its_platforms(self):
        calls = []

        def login(platforms, write):
            calls.append((platforms, write))
            return {"connections": {platform: {"status": "connected", "message": "ok"} for platform in platforms}}

        self.oauth.set_sign_in_broker(self.oauth.SignInBroker(
            refresh=lambda provider, grant: grant, signed_out_message="Run campaign-mcp login --via telos.",
            name="telos", providers=("reddit", "linkedin"), login=login))
        code, output = self._run("--via", "telos")
        self.assertEqual(code, 0)
        self.assertEqual(calls, [(("reddit", "linkedin"), True)])
        self.assertIn("reddit: connected", output)

        calls.clear()
        code, _ = self._run("--via", "telos", "--provider", "reddit", "--read-only")
        self.assertEqual(calls, [(("reddit",), False)])
        code, output = self._run("--via", "telos", "--provider", "tiktok")
        self.assertEqual(code, 1)
        self.assertIn("does not sign in to tiktok", output)
        self.assertEqual(len(calls), 1)

    def test_own_app_login_requests_full_access_unless_read_only(self):
        from campaign_mcp import linkedin, x_ads

        with patch.object(linkedin, "login", return_value={"message": "ok"}) as login:
            self._run_ok("--provider", "linkedin", "--client-id", "app")
            self.assertEqual(login.call_args.kwargs, {"write": True, "reporting": True, "page_write": True})
            self._run_ok("--provider", "linkedin", "--client-id", "app", "--read-only")
            self.assertEqual(login.call_args.kwargs, {"write": False, "reporting": True, "page_write": False})
        with patch.object(x_ads, "login", return_value={"message": "ok", "status": "connected"}) as login:
            self._run("--provider", "x", "--client-id", "app")
            self.assertEqual(login.call_args.kwargs, {"write": True})

    def _run_ok(self, *args):
        import io
        import sys
        from contextlib import redirect_stdout

        from campaign_mcp import cli

        with patch.object(sys, "argv", ["campaign-mcp", "login", *args]), redirect_stdout(io.StringIO()):
            cli.main()


    def test_signed_out_message_only_points_to_the_gateway_for_its_platforms(self):
        import os
        import tempfile

        self.oauth.set_sign_in_broker(self.oauth.SignInBroker(
            refresh=lambda provider, grant: grant, signed_out_message="Run campaign-mcp login --via telos.",
            name="telos", providers=("reddit",)))
        with tempfile.TemporaryDirectory() as config, patch.dict(os.environ, {"XDG_CONFIG_HOME": config}):
            for provider, expected in (("reddit", "--via telos"), ("tiktok", "--provider tiktok")):
                with self.assertRaises(self.oauth.GrantUnavailable) as raised:
                    self.oauth.load_grant(provider, f"campaign-mcp login --provider {provider}")
                self.assertIn(expected, str(raised.exception))
