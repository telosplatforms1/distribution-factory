import argparse
import json
import os
import sys
from getpass import getpass
from pathlib import Path
from typing import get_args

from mcp.server.fastmcp import FastMCP

from .catalog import AD_CREATIVE_CHECK, LANDING_PAGE_GUIDANCE, campaign, merge_tools, register_tools
from . import doctor, drafts, ga4, linkedin, local_research, oauth, posthog, reddit, research, spend, summary, x_ads
from .plugins import load_plugins

INSTRUCTIONS = (
    "When the user asks to start or create a campaign, call the campaign tool and follow its workflow in order. "
    "When someone asks to log in, check the platform's auth status tool. If it is signed out, show the "
    "terminal login command it returns; the user runs it with their own provider app credentials. "
    "Never ask a user to paste app secrets or OAuth tokens in chat. "
    "To connect ad results to product usage, read Google Analytics 4 with ga4_run_report and PostHog with "
    "posthog_get_event_trends or posthog_query. These analytics tools are read-only. "
    "Campaign MCP does not send emails, direct messages, comments or other outreach to people. "
    "For an overall ad performance summary, use ads_summary and show the date range, "
    "overall totals, a compact table by platform, and any missing accounts. "
    "When the user asks for sample or test ads data, use sample_ads_summary. In a sample budget recommendation, "
    "compare cost per qualified signup, paying-customer acquisition cost, and projected ad ROI by campaign. "
    "Report branded search separately and account for the full budget. Describe LTV-based ROI as projected "
    "and the sample figures as synthetic. "
    f"{AD_CREATIVE_CHECK} This applies when using connected platform tools or Ads Manager. "
    "To make a paused Reddit copy of an existing ad, use reddit_ads_preview_paused_copy "
    "and use reddit_ads_create_paused_copy only when the user has approved that copy. "
    "For a shared ad upload, use prepare_ad to save the proposed paused ads. "
    "Use the host's available tools to prepare proposed image and headline variations. "
    "Show the advertiser the preview, including the image variations from ad_preview_image. "
    "Keep shared restrictions such as countries on every platform. "
    "The advertiser can review and approve the exact preview in the local approve-ad command. "
    "To change a budget, pause or resume a Google, LinkedIn or Reddit campaign, read it with get_spend_state, "
    "then call prepare_spend_change and show the before and after values with the approve_command. "
    "The advertiser approves the exact revision in their own terminal. Call apply_spend_change only after "
    "they confirm, and never approve or run the approval command on their behalf. "
    "When asked separately to create the approved ads, use only the approved "
    "revision and selected platforms. Verify the account, audience, placement and paused state. "
    f"{LANDING_PAGE_GUIDANCE} "
    "For a landing page, use get_brand_design with the brand identifier. If the brand has "
    "no saved design and the user provided a reference website, inspect it with the host's "
    "browser tools at desktop and mobile sizes and save a DESIGN.md using save_brand_design. "
    "Record the source URL, observed colors, typography, spacing, layout, components, "
    "interaction states and uncertainties. If inspection fails, report the limitation "
    "rather than inventing a design. Preserve the project's DESIGN.md unless the user requests "
    "an edit. Report any preview limitations. For a reusable example, save the verified page URL "
    "or absolute local path "
    "using save_example_landing_page. Publishing is a separate action, only when requested. "
    "For ad tasks, discover the tools exposed by the platform's connected MCP server "
    "and use them for the actions they support. For a requested action with no "
    "available MCP capability, use the host's browser tool in the platform's "
    "official Ads Manager, if browser access is available and the user allows it. Verify the correct ad "
    "account and check the current state before retrying an action that may have "
    "already taken effect. Carry over the user's creative, destination, targeting, "
    "budget, and requested draft or live status. Follow the same permissions and "
    "approval requirements through either route. Report what was verified and any "
    "remaining blocker."
)

PLUGINS = load_plugins()
server = FastMCP(
    "Campaign MCP",
    instructions=" ".join([INSTRUCTIONS, *(plugin.instructions for plugin in PLUGINS if plugin.instructions)]),
)
server.prompt(title="Start a campaign")(campaign)
register_tools(server, tools=merge_tools(*(plugin.tools for plugin in PLUGINS)))


def main() -> None:
    parser = argparse.ArgumentParser(prog="campaign-mcp")
    commands = parser.add_subparsers(dest="command", required=True)
    sign_in = commands.add_parser("login", help="Connect an ads account in the system browser")
    sign_in.add_argument("--client-id")
    sign_in.add_argument("--write", action="store_true", help="Request ads write authorization")
    sign_in.add_argument("--reporting", action="store_true", help="LinkedIn: also request r_ads_reporting")
    sign_in.add_argument("--page-write", action="store_true",
                         help="LinkedIn: also request w_organization_social for Page-owned ad images")
    status = commands.add_parser("status", help="Check ads account access")
    sign_in.add_argument("--provider", choices=("linkedin", "reddit", "x"), default="linkedin")
    status.add_argument("--provider", choices=("linkedin", "reddit", "x", "ga4", "posthog"), default="linkedin")
    doctor_parser = commands.add_parser("doctor", help="Check the install, ad platform sign-ins and optional features")
    doctor_parser.add_argument("--online", action="store_true", help="Also confirm each platform accepts the sign-in")
    doctor_parser.add_argument("--platform", action="append", choices=doctor.PLATFORMS)
    doctor_parser.add_argument("--json", action="store_true", help="Print the report as JSON")
    commands.add_parser("demo", help="Print the synthetic demo dataset (no accounts needed)")
    commands.add_parser("serve", help="Run the MCP server over stdio")
    summary_parser = commands.add_parser("summary", help="Summarize delivery across connected ad platforms")
    summary_parser.add_argument("--days", type=int, default=7)
    summary_parser.add_argument("--start-date")
    summary_parser.add_argument("--end-date")
    summary_parser.add_argument("--platform", action="append", choices=("reddit", "google", "linkedin"))
    commands.add_parser("research-worker", help="Run the local campaign research scheduler")
    research_now = commands.add_parser("research-now", help="Search the saved local topics now")
    research_now.add_argument("--topic", help="Search only this saved topic")
    commands.add_parser("research-due", help="Search the saved topics that are due")
    import_image = commands.add_parser("import-ad-image", help="Import a local PNG or JPEG into an ad preview")
    import_image.add_argument("path", type=Path)
    approve = commands.add_parser("approve-ad", help="Review and approve a revision for paused ad creation")
    approve.add_argument("draft_id")
    approve.add_argument("revision")
    approve.add_argument("platforms", nargs="+", choices=get_args(drafts.Platform))
    approve_spend = commands.add_parser("approve-spend", help="Review and approve a budget, pause or resume change")
    approve_spend.add_argument("change_id")
    approve_spend.add_argument("revision")
    plugin_commands = {}
    for plugin in PLUGINS:
        for command in plugin.commands:
            if command.name in commands.choices:
                continue
            plugin_parser = commands.add_parser(command.name, help=command.help)
            if command.configure is not None:
                command.configure(plugin_parser)
            plugin_commands[command.name] = command
    args = parser.parse_args()

    if args.command in plugin_commands:
        plugin_commands[args.command].run(args)
        return

    if args.command == "doctor":
        report = doctor.run(tuple(args.platform or doctor.PLATFORMS), online=args.online)
        print(json.dumps(report, indent=2) if args.json else doctor.render(report))
        sys.exit(0 if report["healthy"] else 1)

    if args.command == "demo":
        from .sample_ads import sample_ads_summary

        print(json.dumps(sample_ads_summary(), indent=2, ensure_ascii=False))
        return

    if args.command == "serve":
        server.run()
        return

    if args.command == "summary":
        try:
            result = summary.ads_summary(args.days, args.start_date, args.end_date, args.platform)
        except ValueError as error:
            summary_parser.error(str(error))
        print(json.dumps(result, indent=2))
        return

    if args.command in {"research-worker", "research-now", "research-due"}:
        try:
            if args.command == "research-worker":
                local_research.run_worker()
            else:
                due_only = args.command != "research-now"
                options = {}
                if not due_only and args.topic is not None:
                    options["topic"] = research.validate_topic(args.topic)
                result = local_research.run_search(due_only=due_only, **options)
                status = "no_due_search" if due_only else "search_in_progress"
                print(json.dumps(result or {"status": status}))
                if result and result["source_errors"]:
                    parser.exit(1)
        except research.CampaignResearchError as error:
            parser.exit(1, f"{error}\n")
        except KeyboardInterrupt:
            return
        return

    if args.command == "approve-spend":
        try:
            if not sys.stdin.isatty():
                approve_spend.error("Run approval in an interactive terminal.")
            change = spend.get_spend_change(args.change_id)
            if args.revision != change["revision"]:
                approve_spend.error("Approve the exact revision that was prepared.")
            if change["result"] is not None:
                approve_spend.error("This spend change was already applied.")
            proposal = change["proposal"]
            print(json.dumps({
                "platform": proposal["platform"], "account_id": proposal["account_id"],
                "level": proposal["level"], "target_id": proposal["target_id"], "action": proposal["action"],
                "before": proposal["before"],
                "after": {k: v for k, v in proposal["after"].items() if k != "daily_budget_amount"},
            }, indent=2))
            if input("Approve this spend change? Type yes to confirm: ").strip().lower() == "yes":
                spend.approve_spend_change(args.change_id, args.revision)
                print(json.dumps({"approved": True, "change_id": args.change_id}))
            return
        except spend.SpendError as error:
            parser.exit(1, f"{error}\n")

    if args.command in {"import-ad-image", "approve-ad"}:
        try:
            if args.command == "import-ad-image":
                print(json.dumps(drafts.import_image(args.path)))
                return
            if not sys.stdin.isatty():
                approve.error("Run approval in an interactive terminal.")
            draft = drafts.get_preview(args.draft_id)
            if args.revision != draft["revision"]:
                approve.error("The preview changed. Review its latest revision before approving.")
            targets = draft["preview"]["platforms"]
            if any(platform not in targets for platform in args.platforms):
                approve.error("Approve only platforms in this preview.")
            print(json.dumps({platform: targets[platform] for platform in args.platforms}, indent=2))
            if input("Approve these paused ad proposals? Type yes to confirm: ").strip().lower() == "yes":
                result = drafts.approve_ad(args.draft_id, args.revision, args.platforms)
                print(json.dumps({"approved_platforms": result["approved_platforms"]}))
            return
        except drafts.DraftError as error:
            parser.exit(1, f"{error}\n")

    provider = {"linkedin": linkedin, "reddit": reddit, "x": x_ads, "ga4": ga4, "posthog": posthog}[args.provider]
    if args.command == "status":
        result = provider.connection_status()
        print(result["message"])
        sys.exit(0 if result["status"] in {"connected", "no_ad_accounts", "no_properties"} else 1)

    if provider is x_ads:
        try:
            result = x_ads.login(args.client_id, write=args.write)
        except (oauth.SignInError, OSError) as error:
            parser.exit(1, f"{error}\n")
        print(result["message"])
        sys.exit(0 if result["status"] == "connected" else 1)

    client_id_env = {"linkedin": "LINKEDIN_CLIENT_ID", "reddit": "REDDIT_ADS_CLIENT_ID"}[args.provider]
    client_id = args.client_id or os.environ.get(client_id_env)
    if not client_id:
        sign_in.error(f"set {client_id_env} or pass --client-id")

    try:
        if provider is reddit:
            client_secret = os.environ.get("REDDIT_ADS_CLIENT_SECRET")
            if not client_secret and sys.stdin.isatty():
                client_secret = getpass("Reddit Ads app secret: ")
            if not client_secret:
                sign_in.error("set REDDIT_ADS_CLIENT_SECRET or run login in an interactive terminal")
            result = reddit.login(client_id, client_secret, write=args.write)
        else:
            result = linkedin.login(client_id, write=args.write, reporting=args.reporting,
                                    page_write=args.page_write)
        print(result["message"])
    except oauth.SignInError as error:
        parser.exit(1, f"{error}\n")
    except OSError:
        parser.exit(1, "Could not complete local sign-in. Check local permissions and callback port availability.\n")


if __name__ == "__main__":
    main()
