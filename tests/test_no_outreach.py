"""Enforce NO_OUTREACH.md: Campaign MCP never sends messages to people."""

import ast
import re
import tomllib
import unittest
from pathlib import Path

from campaign_mcp import catalog

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "campaign_mcp"

MESSAGING_MODULES = {
    "smtplib", "aiosmtplib", "yagmail", "twilio", "sendgrid", "mailgun", "mailchimp_transactional",
    "mailchimp_marketing", "postmarker", "resend", "vonage", "plivo", "slack_sdk", "slack_bolt",
    "discord", "telegram", "telethon", "tweepy", "praw", "asyncpraw", "linkedin_api", "pywhatkit",
    "apollo", "hubspot", "firebase_admin.messaging",
}

SENDING_ENDPOINTS = re.compile(
    "|".join([
        r"gmail\.googleapis\.com",
        r"messages/send",
        r"graph\.microsoft\.com/.*/sendmail",
        r"chat\.postmessage",
        r"hooks\.slack\.com",
        r"discord(app)?\.com/api/(webhooks|channels/.*/messages)",
        r"api\.telegram\.org",
        r"dm_conversations",
        r"/2/dm_events",
        r"/2/tweets\b",
        r"/1\.1/statuses/update",
        r"oauth\.reddit\.com/api/(compose|comment|submit)",
        r"/api/(compose|comment|submit)\b",
        r"api\.linkedin\.com/.*/(messages|conversations|invitations)",
        r"graph\.facebook\.com/.*/(messages|comments|feed)\b",
        r"api\.twilio\.com",
        r"api\.sendgrid\.com",
        r"api\.mailgun\.net",
        r"api\.resend\.com",
        r"api\.postmarkapp\.com",
        r"mandrillapp\.com",
        r"api\.apollo\.io/.*/(emailer|sequences)",
    ]),
    re.IGNORECASE,
)

SENDING_TOOL_WORDS = {
    "send", "email", "emails", "mail", "dm", "dms", "message", "messages", "sms", "text",
    "outreach", "reply", "replies", "comment", "comments", "invite", "invites", "inbox",
    "sequence", "sequences", "tweet", "notify", "follow", "connect_request",
}


def _imports(tree: ast.AST) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _strings(tree: ast.AST) -> list[str]:
    return [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)]


def violations(source: str, filename: str = "<source>") -> list[str]:
    tree = ast.parse(source, filename)
    found = []
    for name in _imports(tree):
        root = name.split(".")[0]
        if name in MESSAGING_MODULES or root in MESSAGING_MODULES:
            found.append(f"{filename}: imports messaging module {name}")
    for value in _strings(tree):
        if match := SENDING_ENDPOINTS.search(value):
            found.append(f"{filename}: references sending endpoint {match.group(0)!r}")
    return found


def tool_name_violations(names: list[str]) -> list[str]:
    return [name for name in names if SENDING_TOOL_WORDS & set(name.lower().split("_"))]


def _tool_names() -> list[str]:
    return [tool.name or tool.function.__name__ for tool in catalog.TOOLS]


class NoOutreachGuardTests(unittest.TestCase):
    def test_source_has_no_messaging_imports_or_sending_endpoints(self):
        found = []
        for path in sorted(SOURCE.rglob("*.py")):
            found.extend(violations(path.read_text(encoding="utf-8"), str(path.relative_to(ROOT))))
        self.assertEqual(found, [], "Outreach is out of scope. See NO_OUTREACH.md.")

    def test_registered_tools_do_not_send_messages(self):
        self.assertEqual(tool_name_violations(_tool_names()), [], "See NO_OUTREACH.md.")

    def test_runtime_dependencies_exclude_messaging_sdks(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        requirements = list(project.get("dependencies", []))
        for extra in project.get("optional-dependencies", {}).values():
            requirements.extend(extra)
        packages = {re.split(r"[\s\[<>=!~;]", item, maxsplit=1)[0].lower().replace("-", "_") for item in requirements}
        self.assertEqual(packages & MESSAGING_MODULES, set(), "See NO_OUTREACH.md.")


class GuardCatchesViolationsTests(unittest.TestCase):
    """The guard must not pass vacuously."""

    def test_flags_messaging_imports(self):
        self.assertTrue(violations("import smtplib"))
        self.assertTrue(violations("from twilio.rest import Client"))
        self.assertTrue(violations("from slack_sdk import WebClient"))

    def test_flags_sending_endpoints_including_f_strings(self):
        self.assertTrue(violations('URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"'))
        self.assertTrue(violations('client.post(f"{API}/2/dm_conversations/with/{user}/messages")'))
        self.assertTrue(violations('client.post("https://oauth.reddit.com/api/compose")'))
        self.assertTrue(violations('client.post("https://slack.com/api/chat.postMessage")'))

    def test_flags_sending_tool_names(self):
        self.assertEqual(
            tool_name_violations(["send_email", "linkedin_send_message", "reddit_reply", "ads_summary"]),
            ["send_email", "linkedin_send_message", "reddit_reply"],
        )

    def test_allows_reporting_and_paused_ad_code(self):
        self.assertEqual(violations('client.post(f"{ADS_API}/ad_accounts/{account}/reports")'), [])
        self.assertEqual(tool_name_violations(["google_ads_create_paused_ad", "posthog_query"]), [])


if __name__ == "__main__":
    unittest.main()
