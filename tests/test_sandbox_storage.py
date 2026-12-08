import asyncio
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from campaign_mcp import designs, drafts, local_research, research, research_batch


class SandboxStorageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.root / "first-user" / "campaign.sqlite3"
        self.enterContext(patch.dict(os.environ, {
            "CAMPAIGN_MCP_SANDBOX_FILE": str(self.file),
            "CAMPAIGN_MCP_RESEARCH_BACKEND": "local",
            "XDG_CONFIG_HOME": str(self.root / "standalone"),
        }))

    def test_workflows_share_one_private_file(self):
        research.set_campaign_research_topic("Model releases")
        designs.save_brand_design("acme", "# Design guidance")
        designs.save_example_landing_page("acme", "https://example.org/product")
        with self.assertRaisesRegex(ValueError, "already has DESIGN.md"):
            designs.save_brand_design("acme", "Replacement")
        source = self.root / "source.png"
        source.write_bytes(b"\x89PNG\r\n\x1a\n" + b"fixture")
        image_id = drafts.import_image(source)["image_id"]

        result = subprocess.run(
            [sys.executable, "-c",
             "from campaign_mcp import designs, research; "
             "print(research.get_campaign_research_topic()['topic']); "
             "print(designs.get_brand_design('acme')['content'])"],
            check=True, capture_output=True, text=True,
        )
        self.assertEqual(result.stdout.splitlines(), ["Model releases", "# Design guidance"])
        with sqlite3.connect(self.file) as db:
            self.assertEqual(db.execute("SELECT id FROM images").fetchone(), (image_id,))
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)

        with patch.dict(os.environ, {"CAMPAIGN_MCP_SANDBOX_FILE": str(self.root / "second-user" / self.file.name)}):
            self.assertIsNone(research.get_campaign_research_topic()["topic"])
            self.assertFalse(designs.get_brand_design("acme")["exists"])

    def test_concurrent_reference_writes_preserve_both_updates(self):
        with ThreadPoolExecutor(max_workers=2) as executor:
            design = executor.submit(designs.save_brand_design, "acme", "# Design guidance")
            page = executor.submit(designs.save_example_landing_page, "acme", "https://example.org/product")
            design.result()
            page.result()
        brand = designs.get_brand_design("acme")
        self.assertEqual(brand["content"], "# Design guidance")
        self.assertEqual(brand["example_landing_page"], "https://example.org/product")

    def test_due_runs_follow_toronto_slots_and_skip_duplicates(self):
        toronto = ZoneInfo("America/Toronto")
        morning = datetime(2026, 12, 7, 11, tzinfo=toronto)
        afternoon = morning.replace(hour=16)
        next_morning = morning.replace(day=8)
        with patch.object(local_research, "_now", return_value=morning.replace(hour=10)):
            research.set_campaign_research_topic("Model releases")
            self.assertIsNone(local_research.run_search(due_only=True))
        evidence = [{"source": "news", "url": "https://example.org/release", "excerpt": "Release details"}]
        findings = [{"kind": "confirmed_event", "title": "New release", "summary": "Try a demo", "evidence_ids": [0]}]
        with (
            patch.object(local_research, "_now", return_value=morning) as now,
            patch.object(research_batch, "collect", return_value=(evidence, ["news"], [])) as search,
            patch.object(research_batch, "analyze", return_value=findings),
        ):
            self.assertEqual(local_research.run_search(due_only=True)["saved"], 1)
            self.assertIsNone(local_research.run_search(due_only=True))
            self.assertEqual(datetime.fromisoformat(research.get_campaign_research_topic()["next_run_at"]), afternoon)
            now.return_value = afternoon
            self.assertEqual(local_research.run_search(due_only=True)["saved"], 0)
            self.assertIsNone(local_research.run_search(due_only=True))
        self.assertEqual(search.call_count, 2)
        self.assertEqual(datetime.fromisoformat(research.get_campaign_research_topic()["next_run_at"]), next_morning)
        self.assertEqual(research.list_campaign_opportunities()["opportunities"][0]["title"], "New release")

    def test_single_topic_storage_is_migrated_and_new_topics_keep_independent_state(self):
        morning = datetime(2026, 12, 7, 11, tzinfo=ZoneInfo("America/Toronto"))
        self.file.parent.mkdir()
        with sqlite3.connect(self.file) as db:
            db.executescript("""
                CREATE TABLE monitor (singleton INTEGER PRIMARY KEY, topic TEXT, checkpoints TEXT,
                                      next_run REAL, lease_until REAL, lease_id TEXT);
                CREATE TABLE manual_research (singleton INTEGER PRIMARY KEY, status TEXT, requested_at REAL, result TEXT);
                CREATE TABLE opportunities (id TEXT PRIMARY KEY, topic TEXT, kind TEXT, title TEXT,
                                            summary TEXT, detected_at REAL, sources TEXT);
            """)
            checkpoint = morning.replace(day=6).isoformat()
            db.execute("INSERT INTO monitor VALUES (1, ?, ?, ?, NULL, NULL)",
                       ("Model releases", json.dumps({"news": checkpoint}), morning.timestamp()))
            db.execute("INSERT INTO opportunities VALUES ('legacy', ?, 'confirmed_event', 'Release', 'Summary', ?, '[]')",
                       ("Model releases", morning.timestamp()))
        with patch.object(local_research, "_now", return_value=morning.replace(hour=10)) as now:
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(research.set_campaign_research_topic, ["Inference pricing", "Model releases"]))
            state = research.get_campaign_research_topic()
            self.assertEqual({row["topic"]: row["last_success_by_source"] for row in state["topics"]},
                             {"Model releases": {"news": checkpoint}, "Inference pricing": {}})
            now.return_value = morning
            batch = {"successful_sources": ["reddit"], "source_errors": [], "candidates": [], "evidence": []}
            seen = {}

            def fetch(topic, checkpoints, now, existing):
                seen[topic] = (checkpoints.copy(), [row["id"] for row in existing])
                return batch

            local_research.run_search(due_only=True, fetch=fetch)
            self.assertEqual(seen, {"Model releases": ({"news": checkpoint}, ["legacy"]), "Inference pricing": ({}, [])})
            self.assertIsNone(local_research.run_search(due_only=True, fetch=fetch))
            state = research.get_campaign_research_topic()
            self.assertEqual([set(row["last_success_by_source"]) for row in state["topics"]],
                             [{"reddit"}, {"news", "reddit"}])
            self.assertEqual(research.list_campaign_opportunities()["opportunities"][0]["topic"], "Model releases")
            self.assertEqual(research.list_campaign_opportunities(topic="Inference pricing")["opportunities"], [])

    def test_standalone_stdio_shares_a_local_profile_across_chats(self):
        @asynccontextmanager
        async def connect(path):
            params = StdioServerParameters(
                command=sys.executable,
                args=["-c", "from campaign_mcp.cli import main; main()", "serve"],
                env={**os.environ, "CAMPAIGN_MCP_SANDBOX_FILE": path},
            )
            async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
                await session.initialize()
                yield session

        async def verify():
            async with connect("") as local:
                local_tools = (await local.list_tools()).tools
            async with connect(str(self.file)) as first_chat:
                self.assertEqual((await first_chat.list_tools()).tools, local_tools)
                self.assertFalse(self.file.exists())
                result = await first_chat.call_tool("set_campaign_research_topic", {"topic": "Model releases"})
                self.assertFalse(result.isError)
            async with connect(str(self.file)) as second_chat:
                result = await second_chat.call_tool("get_campaign_research_topic", {})
                self.assertFalse(result.isError)
                payload = result.structuredContent or json.loads(result.content[0].text)
                self.assertEqual(payload["topic"], "Model releases")

        asyncio.run(verify())
