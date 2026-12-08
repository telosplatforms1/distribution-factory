"""Read-only Meta Ads reporting through the Marketing API with the advertiser's own Meta app.

Creating and editing Meta ads stays with Meta's official MCP server
(https://mcp.facebook.com/ads). This connector only reads accounts, campaigns and
insights so Meta can appear in ads_summary next to the other platforms.
Docs: https://developers.facebook.com/docs/marketing-api/insights
"""

import json
import time
from decimal import Decimal
from typing import Any, Literal

import httpx

from . import oauth, providers, reporting

API_VERSION = "v27.0"
GRAPH = f"https://graph.facebook.com/{API_VERSION}"
AUTHORIZE_URL = f"https://www.facebook.com/{API_VERSION}/dialog/oauth"
CALLBACK_PORT = 8765
CALLBACK_PATH = "/meta/callback"
SCOPES = ("ads_read", "ads_management", "business_management")
READ_ONLY_SCOPES = ("ads_read",)
LOGIN = "campaign-mcp login --provider meta"
PLATFORM = "Meta Ads"
Level = Literal["account", "campaign", "adset", "ad"]
INSIGHT_FIELDS = ("account_currency", "spend", "impressions", "clicks", "inline_link_clicks", "reach",
                  "frequency", "ctr", "cpc", "cpm", "date_start", "date_stop")
LEVEL_FIELDS = {"account": ("account_id", "account_name"), "campaign": ("campaign_id", "campaign_name"),
                "adset": ("campaign_id", "adset_id", "adset_name"), "ad": ("campaign_id", "adset_id", "ad_id", "ad_name")}


class MetaAdsError(providers.ProviderError):
    pass


# ---------------------------------------------------------------------------
# Sign-in


def _token_request(params: dict[str, str]) -> tuple[str, float]:
    try:
        response = httpx.get(f"{GRAPH}/oauth/access_token", params=params, timeout=15)
    except httpx.RequestError:
        raise oauth.SignInError("Could not reach Meta's token endpoint.") from None
    if not response.is_success:
        raise oauth.SignInError(f"Meta rejected the token exchange (HTTP {response.status_code}).")
    try:
        payload = response.json()
        token = payload["access_token"]
        if not isinstance(token, str) or not token:
            raise ValueError
        expires_in = int(payload.get("expires_in") or 60 * 24 * 3600)
    except (KeyError, TypeError, ValueError):
        raise oauth.SignInError("Meta returned an invalid token response.") from None
    return token, time.time() + expires_in


def login(app_id: str, app_secret: str, *, read_only: bool = False) -> dict[str, str]:
    """Authorize ads access with the advertiser's own Meta app and keep a long-lived token.

    By default this asks for every ads permission (ads_read, ads_management, business_management);
    read_only asks for ads_read alone. Campaign MCP's Meta tools only read today.
    """
    scopes = READ_ONLY_SCOPES if read_only else SCOPES
    code, redirect_uri = oauth.await_authorization(
        AUTHORIZE_URL, {"client_id": app_id, "scope": ",".join(scopes)}, port=CALLBACK_PORT, path=CALLBACK_PATH,
    )
    short, _ = _token_request({"client_id": app_id, "client_secret": app_secret,
                               "redirect_uri": redirect_uri, "code": code})
    token, expires_at = _token_request({"grant_type": "fb_exchange_token", "client_id": app_id,
                                        "client_secret": app_secret, "fb_exchange_token": short})
    grant = oauth.Grant(token, expires_at, scopes, client_id=app_id)
    status = check_access(grant)
    if status["status"] not in {"connected", "no_ad_accounts"}:
        raise oauth.SignInError(status["message"])
    oauth.save_grant("meta", grant)
    return status


def _client(grant: oauth.Grant) -> httpx.Client:
    return httpx.Client(headers={"Authorization": f"Bearer {grant.access_token}", "Accept": "application/json"},
                        timeout=60)


def _get(client: httpx.Client, url: str, params: dict | None = None) -> dict:
    payload = providers.request_json(client, "GET", url, platform=PLATFORM, login=LOGIN, error=MetaAdsError,
                                     params=params)
    if not isinstance(payload, dict):
        raise MetaAdsError("invalid_response", "Meta returned an unexpected response.")
    return payload


def _pages(client: httpx.Client, path: str, params: dict) -> list[dict]:
    rows, url, query, seen = [], f"{GRAPH}{path}", {**params, "limit": 100}, set()
    while url and url not in seen:
        seen.add(url)
        payload = _get(client, url, query)
        batch = payload.get("data")
        if not isinstance(batch, list):
            raise MetaAdsError("invalid_response", "Meta returned an unexpected list.")
        rows.extend(batch)
        next_url = (payload.get("paging") or {}).get("next")
        if next_url and not httpx.URL(next_url).host == "graph.facebook.com":
            raise MetaAdsError("invalid_pagination", "Meta returned a pagination URL outside the Graph API.")
        url, query = next_url, None
    return rows


def check_access(grant: oauth.Grant) -> dict[str, str]:
    try:
        with _client(grant) as client:
            rows = _get(client, f"{GRAPH}/me/adaccounts", {"fields": "id", "limit": 1}).get("data") or []
    except MetaAdsError as error:
        return {"status": error.status, "message": str(error)}
    if not rows:
        return {"status": "no_ad_accounts", "message": "Meta accepted the sign-in. This user has no ad accounts."}
    return {"status": "connected", "message": "Meta Marketing API read access verified."}


def connection_status() -> dict[str, str]:
    return oauth.connection_status("meta", LOGIN, check_access)


# ---------------------------------------------------------------------------
# Reporting and inventory (read-only)


def _account(value: str) -> str:
    return f"act_{providers.numeric_id(value, PLATFORM, MetaAdsError)}"


def list_ad_accounts() -> dict[str, Any]:
    """List the Meta ad accounts this user can read, with currency, time zone and status."""
    with _client(oauth.load_grant("meta", LOGIN)) as client:
        rows = _pages(client, "/me/adaccounts",
                      {"fields": "id,account_id,name,currency,timezone_name,account_status"})
    return {"data": rows, "count": len(rows)}


def list_campaigns(ad_account_id: str) -> dict[str, Any]:
    """List Meta campaigns with objective, status and budgets (in the currency's minor unit, as Meta returns them)."""
    with _client(oauth.load_grant("meta", LOGIN)) as client:
        rows = _pages(client, f"/{_account(ad_account_id)}/campaigns", {
            "fields": "id,name,objective,status,effective_status,daily_budget,lifetime_budget,start_time,stop_time"})
    return {"data": rows, "count": len(rows)}


def get_performance(
    ad_account_id: str, start_date: str, end_date: str, level: Level = "campaign", daily: bool = False,
) -> dict[str, Any]:
    """Report Meta insights between inclusive dates (YYYY-MM-DD) in the ad account time zone.

    level is account, campaign, adset or ad. Spend is in the account currency. Meta
    returns metric values as strings, which are passed through unchanged.
    """
    start, end = reporting.date_range(start_date, end_date)
    params = {
        "level": level, "fields": ",".join((*LEVEL_FIELDS[level], *INSIGHT_FIELDS)),
        "time_range": json.dumps({"since": str(start), "until": str(end)}),
    }
    if daily:
        params["time_increment"] = "1"
    with _client(oauth.load_grant("meta", LOGIN)) as client:
        rows = _pages(client, f"/{_account(ad_account_id)}/insights", params)
    return {"data": rows, "count": len(rows), "start_date": str(start), "end_date": str(end)}


# ---------------------------------------------------------------------------
# ads_summary source


def summary_accounts() -> dict[str, dict]:
    return {str(row.get("account_id") or row["id"].removeprefix("act_")): row for row in list_ad_accounts()["data"]}


def summary_totals(account: dict, start, end):
    report = get_performance(str(account.get("account_id") or account["id"]), str(start), str(end), level="account")
    rows = [(Decimal(str(row.get("spend") or "0")), int(row.get("impressions") or 0), int(row.get("clicks") or 0))
            for row in report["data"]]
    currencies = {row["account_currency"] for row in report["data"] if row.get("account_currency")}
    currency = currencies.pop() if len(currencies) == 1 else account.get("currency")
    return currency, rows
