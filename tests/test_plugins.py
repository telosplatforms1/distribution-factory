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
