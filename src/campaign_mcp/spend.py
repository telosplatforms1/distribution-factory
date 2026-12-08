"""Approved spend changes: set a daily budget, pause or resume delivery.

Every change follows the same local approval flow as ad creation. The agent
prepares a proposal from the provider's current state. The advertiser approves
that exact revision in an interactive terminal with ``campaign-mcp
approve-spend``. Only then can ``apply_spend_change`` write to the provider.
The write is refused if the live value moved since the proposal was prepared,
and the result is read back and verified.
"""

import hashlib
import json
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal
from uuid import uuid4

import httpx
from pydantic import Field

from . import (apple_ads, drafts, google, linkedin, linkedin_ads, microsoft_ads, oauth, providers, reddit,
               tiktok_ads)

SpendPlatform = Literal["google", "linkedin", "reddit", "tiktok", "microsoft", "apple"]
# Platforms that also accept level ad_group for budgets and status.
AD_GROUP_PLATFORMS = {"reddit", "tiktok"}
SpendAction = Literal["set_daily_budget", "pause", "resume"]
SpendLevel = Literal["campaign", "ad_group"]
APPROVE_COMMAND = "campaign-mcp approve-spend"
LINKEDIN_WRITE_LOGIN = "campaign-mcp login --provider linkedin --write"
MICROS = Decimal(1_000_000)


class SpendError(ValueError):
    """A spend change error safe to show in a client."""


# ---------------------------------------------------------------------------
# Shared helpers


def parse_daily_budget(value: str, currency: str) -> Decimal:
    """Parse "USD 25/day" style budgets in the account currency."""
    try:
        given_currency, per_day = (value or "").split()
        amount = Decimal(per_day.removesuffix("/day"))
        if (
            given_currency.upper() != currency.upper() or not per_day.endswith("/day")
            or not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2
        ):
            raise ValueError
    except (ValueError, InvalidOperation):
        raise SpendError(f"Give a daily budget in the account currency, for example {currency} 25/day.") from None
    return amount


def _money(amount: Decimal | None, currency: str) -> str | None:
    if amount is None:
        return None
    return f"{currency} {amount.normalize():f}/day"


def _fingerprint(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


@contextmanager
def _database():
    with drafts._database() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS spend_changes (
                id TEXT PRIMARY KEY, revision TEXT NOT NULL, proposal TEXT NOT NULL,
                approved INTEGER NOT NULL DEFAULT 0, result TEXT
            )
        """)
        yield connection


def _row(connection, change_id: str) -> dict:
    row = connection.execute(
        "SELECT revision, proposal, approved, result FROM spend_changes WHERE id = ?", (change_id,),
    ).fetchone()
    if row is None:
        raise SpendError("Spend change not found.")
    revision, proposal, approved, result = row
    return {
        "change_id": change_id, "revision": revision, "proposal": json.loads(proposal),
        "approved": bool(approved), "result": json.loads(result) if result else None,
    }


# ---------------------------------------------------------------------------
# Provider adapters. Each returns and accepts a normalized state:
# {"name", "status": "active" | "paused" | other, "daily_budget": Decimal | None,
#  "currency", "budget_editable": bool, "budget_note": str | None, "ref": {...}}


def _google_id(value: str) -> str:
    if not value.isascii() or not value.isdecimal():
        raise SpendError("Use the numeric Google Ads campaign ID.")
    return value


def _google_read(account_id: str, level: str, target_id: str) -> dict:
    if level != "campaign":
        raise SpendError("Google Ads spend changes apply to campaigns.")
    customer = google._customer_id(account_id)
    campaign_id = _google_id(target_id)
    with httpx.Client(headers=google._headers(), timeout=60) as client:
        rows = google._query(client, customer,
            "SELECT campaign.resource_name, campaign.name, campaign.status, customer.currency_code, "
            "campaign_budget.resource_name, campaign_budget.amount_micros, campaign_budget.explicitly_shared, "
            f"campaign_budget.period FROM campaign WHERE campaign.id = {campaign_id}")
    if len(rows) != 1:
        raise SpendError("Google Ads did not return that campaign in this account.")
    campaign, budget = rows[0]["campaign"], rows[0].get("campaignBudget", {})
    micros = budget.get("amountMicros")
    note = None
    if budget.get("explicitlyShared"):
        note = "This campaign uses a shared budget. Changing it would change other campaigns too."
    elif budget.get("period", "DAILY") != "DAILY":
        note = "This campaign does not use a daily budget."
    elif micros is None:
        note = "Google did not return a budget amount for this campaign."
    return {
        "name": campaign["name"],
        "status": {"ENABLED": "active", "PAUSED": "paused"}.get(campaign["status"], campaign["status"].lower()),
        "daily_budget": Decimal(micros) / MICROS if micros is not None else None,
        "currency": rows[0]["customer"]["currencyCode"],
        "budget_editable": note is None,
        "budget_note": note,
        "ref": {"customer": customer, "campaign": campaign["resourceName"], "budget": budget.get("resourceName")},
    }


def _google_write(proposal: dict) -> None:
    ref, after = proposal["ref"], proposal["after"]
    if "status" in after:
        operation = {"campaignOperation": {
            "update": {"resourceName": ref["campaign"], "status": "PAUSED" if after["status"] == "paused" else "ENABLED"},
            "updateMask": "status",
        }}
    else:
        micros = Decimal(after["daily_budget_amount"]) * MICROS
        operation = {"campaignBudgetOperation": {
            "update": {"resourceName": ref["budget"], "amountMicros": str(int(micros))},
            "updateMask": "amountMicros",
        }}
    with httpx.Client(headers=google._headers(), timeout=60) as client:
        google._request(client, f"customers/{ref['customer']}/googleAds:mutate",
                        {"mutateOperations": [operation], "partialFailure": False})


def _linkedin_ids(account_id: str, level: str, target_id: str) -> tuple[str, str]:
    if level != "campaign":
        raise SpendError("LinkedIn spend changes apply to campaigns.")
    for value in (account_id, target_id):
        if not value.isascii() or not value.isdecimal():
            raise SpendError("Use the numeric LinkedIn Ads account and campaign IDs.")
    return account_id, target_id


def _linkedin_read(account_id: str, level: str, target_id: str) -> dict:
    account, campaign_id = _linkedin_ids(account_id, level, target_id)
    grant = oauth.load_grant("linkedin", linkedin.LOGIN)
    with httpx.Client(headers=linkedin_ads._headers(grant), timeout=30) as client:
        account_row = linkedin_ads._request(client, "GET", f"adAccounts/{account}").json()
        campaign = linkedin_ads._request(client, "GET", f"adAccounts/{account}/adCampaigns/{campaign_id}").json()
    if campaign.get("account") != f"urn:li:sponsoredAccount:{account}":
        raise SpendError("LinkedIn did not return that campaign in this account.")
    budget = campaign.get("dailyBudget") or {}
    currency = account_row["currency"]
    note = None
    if budget and budget.get("currencyCode") != currency:
        note = "The campaign budget currency does not match the account currency."
    return {
        "name": campaign.get("name"),
        "status": campaign.get("status", "").lower(),
        "daily_budget": Decimal(budget["amount"]) if budget.get("amount") is not None else None,
        "currency": currency,
        "budget_editable": note is None,
        "budget_note": note,
        "ref": {"account": account, "campaign": campaign_id},
    }


def _linkedin_write(proposal: dict) -> None:
    ref, after = proposal["ref"], proposal["after"]
    grant = oauth.load_grant("linkedin", LINKEDIN_WRITE_LOGIN)
    if "rw_ads" not in grant.scopes:
        raise SpendError(f"Authorize the LinkedIn Ads rw_ads scope with {LINKEDIN_WRITE_LOGIN} before changing spend.")
    if "status" in after:
        patch = {"status": after["status"].upper()}
    else:
        patch = {"dailyBudget": {"amount": after["daily_budget_amount"], "currencyCode": proposal["before"]["currency"]}}
    with httpx.Client(headers=linkedin_ads._headers(grant), timeout=30) as client:
        linkedin_ads._request(
            client, "POST", f"adAccounts/{ref['account']}/adCampaigns/{ref['campaign']}",
            headers={"X-Restli-Method": "PARTIAL_UPDATE"}, json={"patch": {"$set": patch}},
        )


def _reddit_path(level: str, target_id: str) -> str:
    return f"/{'campaigns' if level == 'campaign' else 'ad_groups'}/{reddit._resource_id(target_id)}"


def _reddit_read(account_id: str, level: str, target_id: str) -> dict:
    account = reddit._resource_id(account_id)
    grant = oauth.load_grant("reddit", reddit.LOGIN_COMMAND)
    with reddit._ads_client(grant) as client:
        account_row = reddit._get_resource(client, f"/ad_accounts/{account}")
        record = reddit._get_resource(client, _reddit_path(level, target_id))
    if record.get("ad_account_id") != account:
        raise SpendError("Reddit did not return that campaign or ad group in this account.")
    goal_value = record.get("goal_value")
    note = None
    if level == "campaign" and not record.get("is_campaign_budget_optimization"):
        note = "This Reddit campaign sets budgets on its ad groups. Change the ad group budget instead."
    elif record.get("goal_type") != "DAILY_SPEND":
        note = "This Reddit budget is not a daily spend goal."
    elif not isinstance(goal_value, int):
        note = "Reddit did not return a budget amount."
    return {
        "name": record.get("name"),
        "status": str(record.get("configured_status", "")).lower(),
        "daily_budget": Decimal(goal_value) / MICROS if isinstance(goal_value, int) else None,
        "currency": account_row.get("currency", ""),
        "budget_editable": note is None,
        "budget_note": note,
        "ref": {"account": account, "path": _reddit_path(level, target_id)},
    }


def _reddit_write(proposal: dict) -> None:
    after = proposal["after"]
    grant = oauth.load_grant("reddit", reddit.WRITE_LOGIN_COMMAND)
    if "adsedit" not in grant.scopes:
        raise SpendError(f"Run {reddit.WRITE_LOGIN_COMMAND} to authorize adsedit before changing spend.")
    if "status" in after:
        body = {"configured_status": after["status"].upper()}
    else:
        body = {"goal_value": int(Decimal(after["daily_budget_amount"]) * MICROS)}
    with reddit._ads_client(grant) as client:
        reddit._request(client, httpx.URL(f"{reddit.ADS_API}{proposal['ref']['path']}"), body,
                        mutation=True, method="PATCH")


PROVIDERS = {
    "google": (_google_read, _google_write),
    "linkedin": (_linkedin_read, _linkedin_write),
    "reddit": (_reddit_read, _reddit_write),
    "tiktok": (tiktok_ads.read_spend_state, tiktok_ads.write_spend_change),
    "microsoft": (microsoft_ads.read_spend_state, microsoft_ads.write_spend_change),
    "apple": (apple_ads.read_spend_state, apple_ads.write_spend_change),
}
PROVIDER_ERRORS = (google.GoogleAdsError, linkedin_ads.LinkedInAdsError, reddit.RedditAdsError,
                   providers.ProviderError, oauth.SignInError)


def _read(platform: str, account_id: str, level: str, target_id: str) -> dict:
    try:
        return PROVIDERS[platform][0](account_id, level, target_id)
    except PROVIDER_ERRORS as error:
        raise SpendError(str(error)) from None


def _view(state: dict) -> dict:
    return {
        "name": state["name"], "status": state["status"], "currency": state["currency"],
        "daily_budget": _money(state["daily_budget"], state["currency"]),
    }


def _matches(state: dict, expected: dict, fields: list[str]) -> bool:
    """Compare only the field being changed, so an unrelated edit does not block the change."""
    view = _view(state)
    return all(view[field] == expected[field] for field in fields)


# ---------------------------------------------------------------------------
# MCP tools


def get_spend_state(
    platform: SpendPlatform, account_id: str, target_id: str, level: SpendLevel = "campaign",
) -> dict[str, Any]:
    """Read the current delivery status and daily budget of a campaign (or a Reddit or TikTok ad group).

    Use this before proposing a spend change. Reddit campaigns without campaign
    budget optimization and TikTok campaigns without a campaign budget keep budgets
    on their ad groups, so use level ad_group. account_id is the platform's ad
    account: TikTok advertiser ID, Microsoft Advertising account ID or Apple Ads ad
    account ID.
    """
    state = _read(platform, account_id, level, target_id)
    return {**_view(state), "budget_editable": state["budget_editable"], "budget_note": state["budget_note"]}


def prepare_spend_change(
    platform: SpendPlatform,
    account_id: str,
    target_id: str,
    action: SpendAction,
    daily_budget: str | None = None,
    level: SpendLevel = "campaign",
) -> dict[str, Any]:
    """Save a proposed budget change, pause or resume for the advertiser to approve. Writes nothing to the ad platform.

    For set_daily_budget give the new budget in the account currency, such as
    "USD 25/day". Google, LinkedIn, Microsoft Advertising and Apple Ads change
    campaigns. Reddit and TikTok change a campaign that holds the budget, or an ad
    group with level ad_group.
    Show the advertiser the before and after values and the approval command. The
    advertiser approves this exact revision in an interactive terminal. Call
    apply_spend_change only after they confirm approval.
    """
    if (action == "set_daily_budget") != (daily_budget is not None):
        raise SpendError("Give daily_budget only, and always, for set_daily_budget.")
    if platform not in AD_GROUP_PLATFORMS and level != "campaign":
        raise SpendError(f"{platform.title()} spend changes apply to campaigns.")
    state = _read(platform, account_id, level, target_id)
    before = _view(state)
    if action == "set_daily_budget":
        if not state["budget_editable"]:
            raise SpendError(state["budget_note"])
        amount = parse_daily_budget(daily_budget, state["currency"])
        if amount == state["daily_budget"]:
            raise SpendError(f"The daily budget is already {before['daily_budget']}.")
        after = {"daily_budget": _money(amount, state["currency"]), "daily_budget_amount": f"{amount.normalize():f}"}
    else:
        current, target = ("active", "paused") if action == "pause" else ("paused", "active")
        if state["status"] == target:
            raise SpendError(f"This {level.replace('_', ' ')} is already {target}.")
        if state["status"] != current:
            raise SpendError(f"Only an {current} {level.replace('_', ' ')} can be {'paused' if action == 'pause' else 'resumed'}. Its status is {state['status']}.")
        after = {"status": target}

    proposal = {
        "platform": platform, "account_id": account_id, "level": level, "target_id": target_id,
        "action": action, "before": before, "after": after, "ref": state["ref"],
    }
    change_id = uuid4().hex
    revision = _fingerprint({**proposal, "nonce": change_id})
    with _database() as connection:
        connection.execute("INSERT INTO spend_changes (id, revision, proposal) VALUES (?, ?, ?)",
                           (change_id, revision, json.dumps(proposal)))
    return {
        "change_id": change_id, "revision": revision, "platform": platform, "action": action,
        "target": {"level": level, "id": target_id, "name": before["name"], "account_id": account_id},
        "before": before, "after": {k: v for k, v in after.items() if k != "daily_budget_amount"},
        "approve_command": f"{APPROVE_COMMAND} {change_id} {revision}",
    }


def get_spend_change(change_id: str) -> dict[str, Any]:
    """Read a proposed spend change, whether it is approved, and its applied result."""
    with _database() as connection:
        return _row(connection, change_id)


def list_spend_changes(limit: Annotated[int, Field(ge=1, le=50)] = 20) -> dict:
    """List the latest proposed spend changes with their approval and applied state."""
    with _database() as connection:
        ids = [row[0] for row in connection.execute(
            "SELECT id FROM spend_changes ORDER BY rowid DESC LIMIT ?", (limit,))]
        changes = []
        for change_id in ids:
            change = _row(connection, change_id)
            proposal = change["proposal"]
            changes.append({
                "change_id": change_id, "revision": change["revision"], "platform": proposal["platform"],
                "action": proposal["action"], "target_name": proposal["before"]["name"],
                "before": proposal["before"], "after": {k: v for k, v in proposal["after"].items() if k != "daily_budget_amount"},
                "approved": change["approved"], "applied": change["result"] is not None,
            })
    return {"changes": changes}


def approve_spend_change(change_id: str, revision: str) -> dict:
    """Record the advertiser's approval. Called only from the interactive CLI."""
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        change = _row(connection, change_id)
        if revision != change["revision"]:
            raise SpendError("Approve the exact revision that was prepared.")
        if change["result"] is not None:
            raise SpendError("This spend change was already applied.")
        connection.execute("UPDATE spend_changes SET approved = 1 WHERE id = ?", (change_id,))
        return _row(connection, change_id)


def apply_spend_change(change_id: str, revision: str) -> dict[str, Any]:
    """Apply an approved spend change to the ad platform and verify it by reading it back.

    Call only after the advertiser has approved this exact revision with
    campaign-mcp approve-spend. The change is refused if the live status or
    budget moved since it was prepared. Calling again after a lost response
    verifies the change without writing twice.
    """
    with _database() as connection:
        change = _row(connection, change_id)
    if revision != change["revision"] or not change["approved"]:
        raise SpendError(f"Approve this exact spend change first: {APPROVE_COMMAND} {change_id} {revision}")
    if change["result"] is not None:
        return {**change["result"], "already_applied": True}

    proposal = change["proposal"]
    platform, after = proposal["platform"], proposal["after"]
    args = (platform, proposal["account_id"], proposal["level"], proposal["target_id"])
    fields = [field for field in ("status", "daily_budget") if field in after]
    state = _read(*args)
    if not _matches(state, after, fields):
        if not _matches(state, proposal["before"], fields):
            raise SpendError(
                f"The live value changed since this was prepared (now {_view(state)}). Prepare and approve a new change.")
        try:
            PROVIDERS[platform][1](proposal)
        except PROVIDER_ERRORS as error:
            raise SpendError(f"{error} Read the current state before retrying.") from None
        state = _read(*args)
        if not _matches(state, after, fields):
            raise SpendError(f"{platform.title()} accepted the change but readback shows {_view(state)}. Review it in Ads Manager.")

    result = {
        "change_id": change_id, "platform": platform, "action": proposal["action"],
        "target": {"level": proposal["level"], "id": proposal["target_id"], "name": state["name"]},
        "before": proposal["before"], "verified": _view(state),
    }
    with _database() as connection:
        connection.execute("UPDATE spend_changes SET result = ? WHERE id = ?", (json.dumps(result), change_id))
    return result
