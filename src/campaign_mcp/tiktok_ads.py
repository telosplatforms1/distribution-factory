"""TikTok Ads (TikTok API for Business v1.3) with the advertiser's own developer app.

Docs: https://business-api.tiktok.com/portal/docs?id=1740302848100353 (API reference, v1.3).
Every response is wrapped as {"code", "message", "request_id", "data"}; a non-zero
code is an error even when the HTTP status is 200.
"""

import json
import secrets
import time
from decimal import Decimal
from typing import Any, Literal

import httpx

from . import oauth, providers, reporting

API = "https://business-api.tiktok.com/open_api/v1.3"
AUTHORIZE_URL = "https://business-api.tiktok.com/portal/auth"
CALLBACK_PORT = 8765
CALLBACK_PATH = "/tiktok/callback"
LOGIN = "campaign-mcp login --provider tiktok"
PLATFORM = "TikTok Ads"
# Advertiser access tokens issued by the advertiser authorization flow do not
# carry an expiry. Treat them as valid until TikTok rejects them.
LONG_LIVED_SECONDS = 365 * 24 * 3600
PAGE_SIZE = 100
# Error codes from TikTok's v1.3 return-code list. Not yet confirmed against a live account.
UNAUTHORIZED_CODES = {40104, 40105}
ACCESS_DENIED_CODES = {40001}
RATE_LIMIT_CODES = {40100}
DataLevel = Literal["AUCTION_ADVERTISER", "AUCTION_CAMPAIGN", "AUCTION_ADGROUP", "AUCTION_AD"]
DEFAULT_METRICS = ("spend", "impressions", "clicks", "ctr", "cpc", "cpm", "conversion", "cost_per_conversion")


class TikTokAdsError(providers.ProviderError):
    pass


def _client(grant: oauth.Grant) -> httpx.Client:
    return httpx.Client(headers={"Access-Token": grant.access_token, "Accept": "application/json"}, timeout=30)


def _grant() -> oauth.Grant:
    return oauth.load_grant("tiktok", LOGIN)


def _unwrap(payload: Any, *, mutation: bool = False) -> dict:
    if not isinstance(payload, dict) or "code" not in payload:
        raise TikTokAdsError("invalid_response", "TikTok Ads returned an unexpected response.")
    code = payload["code"]
    if code == 0:
        data = payload.get("data")
        return data if isinstance(data, dict) else {}
    message = str(payload.get("message") or "")[:200]
    if code in UNAUTHORIZED_CODES:
        raise TikTokAdsError("unauthorized", f"TikTok rejected the access token. Run {LOGIN} again.")
    if code in ACCESS_DENIED_CODES:
        raise TikTokAdsError("access_denied", "TikTok denied access. Check the app's permissions and your advertiser role.")
    if code in RATE_LIMIT_CODES:
        raise TikTokAdsError("rate_limited", "TikTok Ads rate limit reached. Retry after the limit resets.")
    if mutation:
        raise TikTokAdsError("write_rejected", f"TikTok rejected the change (code {code}): {message}")
    raise TikTokAdsError("api_error", f"TikTok Ads returned code {code}: {message}")


def _encode(params: dict[str, Any]) -> dict[str, str]:
    # TikTok expects list and object query parameters as JSON strings.
    return {key: json.dumps(value) if isinstance(value, (list, dict)) else str(value)
            for key, value in params.items() if value is not None}


def _get(client: httpx.Client, path: str, params: dict[str, Any]) -> dict:
    payload = providers.request_json(client, "GET", f"{API}{path}", platform=PLATFORM, login=LOGIN,
                                     error=TikTokAdsError, params=_encode(params))
    return _unwrap(payload)


def _post(client: httpx.Client, path: str, body: dict[str, Any]) -> dict:
    payload = providers.request_json(client, "POST", f"{API}{path}", platform=PLATFORM, login=LOGIN,
                                     error=TikTokAdsError, mutation=True, json=body)
    return _unwrap(payload, mutation=True)


def _pages(client: httpx.Client, path: str, params: dict[str, Any]) -> list[dict]:
    rows, page = [], 1
    while True:
        data = _get(client, path, {**params, "page": page, "page_size": PAGE_SIZE})
        batch = data.get("list") or []
        if not isinstance(batch, list) or any(not isinstance(row, dict) for row in batch):
            raise TikTokAdsError("invalid_response", "TikTok Ads returned an unexpected list.")
        rows.extend(batch)
        info = data.get("page_info") or {}
        total = info.get("total_page") or 1
        if page >= int(total) or not batch:
            return rows
        page += 1


def _advertiser_id(value: str) -> str:
    return providers.numeric_id(value, PLATFORM, TikTokAdsError)


# ---------------------------------------------------------------------------
# Sign-in


def login(app_id: str, secret: str) -> dict[str, str]:
    """Authorize the advertiser's own TikTok for Business app and save the token locally."""
    code, redirect_uri = oauth.await_authorization(
        AUTHORIZE_URL, {"app_id": app_id, "rid": secrets.token_hex(8)},
        port=CALLBACK_PORT, path=CALLBACK_PATH, code_param="auth_code",
    )
    try:
        response = httpx.post(f"{API}/oauth2/access_token/",
                              json={"app_id": app_id, "secret": secret, "auth_code": code}, timeout=15)
    except httpx.RequestError:
        raise oauth.SignInError("Could not reach TikTok's token endpoint.") from None
    if not response.is_success:
        raise oauth.SignInError(f"TikTok rejected the token exchange (HTTP {response.status_code}).")
    try:
        data = _unwrap(response.json())
        token = data["access_token"]
        advertisers = [str(value) for value in data.get("advertiser_ids") or []]
        if not isinstance(token, str) or not token:
            raise ValueError
    except (TikTokAdsError, KeyError, TypeError, ValueError):
        raise oauth.SignInError("TikTok returned an invalid token response.") from None
    scope = data.get("scope") or []
    grant = oauth.Grant(token, time.time() + LONG_LIVED_SECONDS,
                        tuple(str(item) for item in scope) if isinstance(scope, list) else (), client_id=app_id)
    status = check_access(grant, advertisers)
    if status["status"] not in {"connected", "no_ad_accounts"}:
        raise oauth.SignInError(status["message"])
    oauth.save_grant("tiktok", grant)
    oauth.save_app_settings("tiktok", {"app_id": app_id, "advertiser_ids": advertisers})
    return status


def _advertiser_ids() -> list[str]:
    return [str(value) for value in oauth.load_app_settings("tiktok").get("advertiser_ids", [])]


def check_access(grant: oauth.Grant, advertiser_ids: list[str] | None = None) -> dict[str, str]:
    advertisers = _advertiser_ids() if advertiser_ids is None else advertiser_ids
    if not advertisers:
        return {"status": "no_ad_accounts", "message": "TikTok accepted the sign-in, but no advertiser accounts were authorized."}
    try:
        with _client(grant) as client:
            _get(client, "/advertiser/info/", {"advertiser_ids": advertisers[:1], "fields": ["advertiser_id"]})
    except TikTokAdsError as error:
        return {"status": error.status, "message": str(error)}
    return {"status": "connected", "message": f"TikTok Ads API access verified for {len(advertisers)} advertiser account(s)."}


def connection_status() -> dict[str, str]:
    return oauth.connection_status("tiktok", LOGIN, check_access)


# ---------------------------------------------------------------------------
# Reporting and inventory (read-only)


def list_advertisers() -> dict[str, Any]:
    """List the TikTok advertiser accounts authorized for this sign-in, with currency and time zone."""
    ids = _advertiser_ids()
    if not ids:
        return {"data": [], "count": 0}
    rows = []
    with _client(_grant()) as client:
        for start in range(0, len(ids), 100):
            data = _get(client, "/advertiser/info/", {
                "advertiser_ids": ids[start:start + 100],
                "fields": ["advertiser_id", "name", "currency", "timezone", "status"],
            })
            rows.extend(data.get("list") or [])
    return {"data": rows, "count": len(rows)}


def _list(path: str, advertiser_id: str, fields: tuple[str, ...], filtering: dict | None = None) -> dict[str, Any]:
    with _client(_grant()) as client:
        rows = _pages(client, path, {"advertiser_id": _advertiser_id(advertiser_id),
                                     "fields": list(fields), "filtering": filtering})
    data = [providers.pick(row, fields) for row in rows]
    return {"data": data, "count": len(data)}


def list_campaigns(advertiser_id: str) -> dict[str, Any]:
    """List TikTok campaigns for an advertiser with status, objective and budget (account currency)."""
    return _list("/campaign/get/", advertiser_id, (
        "campaign_id", "campaign_name", "objective_type", "operation_status", "secondary_status",
        "budget", "budget_mode", "is_smart_performance_campaign", "create_time", "modify_time",
    ))


def list_ad_groups(advertiser_id: str, campaign_id: str | None = None) -> dict[str, Any]:
    """List TikTok ad groups, optionally for one campaign, with budget, placement and schedule."""
    filtering = {"campaign_ids": [_advertiser_id(campaign_id)]} if campaign_id else None
    return _list("/adgroup/get/", advertiser_id, (
        "adgroup_id", "adgroup_name", "campaign_id", "operation_status", "secondary_status",
        "budget", "budget_mode", "placement_type", "placements", "optimization_goal", "bid_type",
        "schedule_type", "schedule_start_time", "schedule_end_time", "location_ids",
    ), filtering)


def list_ads(advertiser_id: str, campaign_id: str | None = None) -> dict[str, Any]:
    """List TikTok ads, optionally for one campaign, with status, format and landing page."""
    filtering = {"campaign_ids": [_advertiser_id(campaign_id)]} if campaign_id else None
    return _list("/ad/get/", advertiser_id, (
        "ad_id", "ad_name", "adgroup_id", "campaign_id", "operation_status", "secondary_status",
        "ad_format", "ad_text", "landing_page_url", "call_to_action", "create_time",
    ), filtering)


def get_performance(
    advertiser_id: str,
    start_date: str,
    end_date: str,
    data_level: DataLevel = "AUCTION_CAMPAIGN",
    daily: bool = False,
    metrics: list[str] | None = None,
) -> dict[str, Any]:
    """Report TikTok delivery for an advertiser between inclusive dates (YYYY-MM-DD, advertiser time zone).

    data_level picks the row entity. Monetary metrics are in the advertiser currency.
    TikTok returns metric values as strings; they are passed through unchanged.
    """
    start, end = reporting.date_range(start_date, end_date)
    if (end - start).days > 364:
        raise TikTokAdsError("invalid_range", "TikTok reports cover at most 365 days per request.")
    entity = {"AUCTION_ADVERTISER": "advertiser_id", "AUCTION_CAMPAIGN": "campaign_id",
              "AUCTION_ADGROUP": "adgroup_id", "AUCTION_AD": "ad_id"}[data_level]
    dimensions = [entity, "stat_time_day"] if daily else [entity]
    with _client(_grant()) as client:
        rows = _pages(client, "/report/integrated/get/", {
            "advertiser_id": _advertiser_id(advertiser_id), "report_type": "BASIC", "data_level": data_level,
            "dimensions": dimensions, "metrics": list(metrics or DEFAULT_METRICS),
            "start_date": str(start), "end_date": str(end),
        })
    data = [{**(row.get("dimensions") or {}), **(row.get("metrics") or {})} for row in rows]
    return {"data": data, "count": len(data), "start_date": str(start), "end_date": str(end)}


# ---------------------------------------------------------------------------
# ads_summary source


def summary_accounts() -> dict[str, dict]:
    return {str(row["advertiser_id"]): row for row in list_advertisers()["data"]}


def summary_totals(account: dict, start, end):
    report = get_performance(str(account["advertiser_id"]), str(start), str(end),
                             data_level="AUCTION_ADVERTISER", metrics=["spend", "impressions", "clicks"])
    rows = [(Decimal(str(row["spend"])), int(row["impressions"]), int(row["clicks"])) for row in report["data"]]
    return account["currency"], rows


# ---------------------------------------------------------------------------
# Spend adapter: see spend.py for the approval flow.


def read_spend_state(account_id: str, level: str, target_id: str) -> dict:
    advertiser = _advertiser_id(account_id)
    target = _advertiser_id(target_id)
    with _client(_grant()) as client:
        info = _get(client, "/advertiser/info/", {"advertiser_ids": [advertiser], "fields": ["advertiser_id", "currency"]})
        path, key = ("/campaign/get/", "campaign_ids") if level == "campaign" else ("/adgroup/get/", "adgroup_ids")
        rows = _get(client, path, {
            "advertiser_id": advertiser, "filtering": {key: [target]},
            "fields": ["campaign_id", "campaign_name", "adgroup_id", "adgroup_name", "operation_status",
                       "budget", "budget_mode"],
        }).get("list") or []
    accounts = info.get("list") or []
    if len(rows) != 1 or len(accounts) != 1:
        raise TikTokAdsError("not_found", "TikTok did not return that campaign or ad group for this advertiser.")
    row = rows[0]
    mode = row.get("budget_mode")
    note = None
    if mode == "BUDGET_MODE_INFINITE":
        note = ("This campaign has no campaign budget. Its ad groups hold the budgets, so change the ad group "
                "with level ad_group." if level == "campaign" else "This ad group has no budget limit.")
    elif mode not in {"BUDGET_MODE_DAY", "BUDGET_MODE_DYNAMIC_DAILY_BUDGET"}:
        note = "This budget is not a daily budget."
    budget = row.get("budget")
    return {
        "name": row.get("campaign_name") if level == "campaign" else row.get("adgroup_name"),
        "status": {"ENABLE": "active", "DISABLE": "paused"}.get(row.get("operation_status"),
                                                                  str(row.get("operation_status", "")).lower()),
        "daily_budget": Decimal(str(budget)) if note is None and budget is not None else None,
        "currency": accounts[0].get("currency", ""),
        "budget_editable": note is None,
        "budget_note": note,
        "ref": {"advertiser_id": advertiser, "level": level, "id": target},
    }


def write_spend_change(proposal: dict) -> None:
    ref, after = proposal["ref"], proposal["after"]
    with _client(_grant()) as client:
        if "status" in after:
            status = "ENABLE" if after["status"] == "active" else "DISABLE"
            if ref["level"] == "campaign":
                _post(client, "/campaign/status/update/", {
                    "advertiser_id": ref["advertiser_id"], "campaign_ids": [ref["id"]], "operation_status": status})
            else:
                _post(client, "/adgroup/status/update/", {
                    "advertiser_id": ref["advertiser_id"], "adgroup_ids": [ref["id"]], "operation_status": status})
        elif ref["level"] == "campaign":
            _post(client, "/campaign/update/", {
                "advertiser_id": ref["advertiser_id"], "campaign_id": ref["id"],
                "budget": float(after["daily_budget_amount"])})
        else:
            _post(client, "/adgroup/budget/update/", {
                "advertiser_id": ref["advertiser_id"],
                "budget": [{"adgroup_id": ref["id"], "budget": float(after["daily_budget_amount"])}]})
