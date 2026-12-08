"""Apple Ads (App Store search and placement ads) through the Apple Ads Platform API v1.

The Platform API replaces the Campaign Management API v5, which Apple shuts down on
26 January 2027. Docs: https://developer.apple.com/documentation/apple-ads-platform-api

Apple uses OAuth client credentials instead of a browser sign-in. The advertiser
creates an API user in Apple Ads, uploads a public key, and signs a client secret
(an ES256 JWT, valid up to 180 days) with the matching private key. Campaign MCP
signs that secret once at login and keeps only the secret and the hourly access
token in the user-only profile, never the private key.
"""

import json
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import httpx
import jwt

from . import credential_context, oauth, providers, reporting

API = "https://api.ads.apple.com/v1"
TOKEN_URL = "https://appleid.apple.com/auth/oauth2/token"
AUDIENCE = "https://appleid.apple.com"
SCOPE = "searchadsorg"
LOGIN = "campaign-mcp login --provider apple"
PLATFORM = "Apple Ads"
SECRET_LIFETIME = 180 * 24 * 3600 - 3600
PAGE_SIZE = 1000
ReportLevel = Literal["campaigns", "adgroups", "keywords", "searchterms"]


class AppleAdsError(providers.ProviderError):
    pass


# ---------------------------------------------------------------------------
# Sign-in


def make_client_secret(client_id: str, team_id: str, key_id: str, private_key_pem: str, now: float | None = None) -> tuple[str, float]:
    issued = int(now if now is not None else time.time())
    expires = issued + SECRET_LIFETIME
    token = jwt.encode(
        {"sub": client_id, "aud": AUDIENCE, "iat": issued, "exp": expires, "iss": team_id},
        private_key_pem, algorithm="ES256", headers={"kid": key_id},
    )
    return token, float(expires)


def _request_token(client_id: str, client_secret: str) -> tuple[str, float]:
    try:
        response = httpx.post(TOKEN_URL, data={
            "grant_type": "client_credentials", "client_id": client_id,
            "client_secret": client_secret, "scope": SCOPE,
        }, headers={"Host": "appleid.apple.com"}, timeout=15)
    except httpx.RequestError:
        raise oauth.SignInError("Could not reach Apple's token endpoint.") from None
    if not response.is_success:
        raise oauth.SignInError(
            f"Apple rejected the client secret (HTTP {response.status_code}). Check the client, team and key IDs "
            "and that the uploaded public key matches the private key.")
    try:
        payload = response.json()
        token, expires_in = payload["access_token"], int(payload["expires_in"])
        if not isinstance(token, str) or not token or expires_in <= 0:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise oauth.SignInError("Apple returned an invalid token response.") from None
    return token, time.time() + expires_in


def _settings_path() -> Path:
    return oauth.credential_path("apple")


def _read_settings() -> dict:
    try:
        values = json.loads(_settings_path().read_text(encoding="utf-8"))
        if not isinstance(values, dict) or not values.get("client_id") or not values.get("client_secret"):
            raise ValueError
        return values
    except FileNotFoundError:
        raise oauth.GrantUnavailable("signed_out", f"Run {LOGIN} in your terminal.") from None
    except (OSError, ValueError):
        raise oauth.GrantUnavailable("credentials_unreadable", f"Run {LOGIN} again.") from None


def login(client_id: str, team_id: str, key_id: str, private_key_path: Path) -> dict[str, str]:
    try:
        private_key = private_key_path.read_text(encoding="utf-8")
    except OSError:
        raise oauth.SignInError("Could not read the private key file.") from None
    try:
        secret, secret_expires = make_client_secret(client_id, team_id, key_id, private_key)
    except (ValueError, TypeError, jwt.PyJWTError):
        raise oauth.SignInError("Could not sign the client secret. Use the EC (prime256v1) private key in PEM format.") from None
    token, expires_at = _request_token(client_id, secret)
    grant = oauth.Grant(token, expires_at, (SCOPE,), client_id=client_id)
    status = check_access(grant)
    if status["status"] not in {"connected", "no_ad_accounts"}:
        raise oauth.SignInError(status["message"])
    oauth.save_private_json(_settings_path(), {
        "client_id": client_id, "team_id": team_id, "key_id": key_id, "client_secret": secret,
        "client_secret_expires_at": secret_expires, "access_token": token, "expires_at": expires_at,
        "scopes": [SCOPE],
    })
    return status


def load_grant() -> oauth.Grant:
    provided = credential_context.request_grant("apple")
    if provided is not None:
        return provided
    settings = _read_settings()
    expires_at = float(settings.get("expires_at") or 0)
    if settings.get("access_token") and expires_at > time.time() + 60:
        return oauth.Grant(settings["access_token"], expires_at, (SCOPE,), client_id=settings["client_id"])
    if float(settings.get("client_secret_expires_at") or 0) <= time.time() + 60:
        raise oauth.GrantUnavailable("expired", f"The Apple Ads client secret expired. Run {LOGIN} again.")
    try:
        token, expires_at = _request_token(settings["client_id"], settings["client_secret"])
    except oauth.SignInError as error:
        raise oauth.GrantUnavailable("refresh_failed", str(error)) from None
    oauth.save_private_json(_settings_path(), {**settings, "access_token": token, "expires_at": expires_at})
    return oauth.Grant(token, expires_at, (SCOPE,), client_id=settings["client_id"])


def _client(grant: oauth.Grant, ad_account_id: str | None = None) -> httpx.Client:
    headers = {"Authorization": f"Bearer {grant.access_token}", "Accept": "application/json"}
    if ad_account_id is not None:
        headers["X-AP-Context"] = f"adAccountId={ad_account_id}"
    return httpx.Client(headers=headers, timeout=30)


def _call(client: httpx.Client, method: str, path: str, *, mutation: bool = False, **kwargs) -> dict:
    payload = providers.request_json(client, method, f"{API}{path}", platform=PLATFORM, login=LOGIN,
                                     error=AppleAdsError, mutation=mutation, **kwargs)
    if not isinstance(payload, dict):
        raise AppleAdsError("invalid_response", "Apple Ads returned an unexpected response.")
    if payload.get("error"):
        raise AppleAdsError("write_rejected" if mutation else "api_error", "Apple Ads returned an error for this request.")
    return payload


def check_access(grant: oauth.Grant) -> dict[str, str]:
    try:
        with _client(grant) as client:
            acls = (_call(client, "GET", "/acls").get("result") or {}).get("acls") or []
    except AppleAdsError as error:
        return {"status": error.status, "message": str(error)}
    if not acls:
        return {"status": "no_ad_accounts", "message": "Apple accepted the credentials. This API user has no ad accounts."}
    return {"status": "connected", "message": f"Apple Ads Platform API access verified for {len(acls)} ad account(s)."}


def connection_status() -> dict[str, str]:
    try:
        grant = load_grant()
    except oauth.GrantUnavailable as error:
        return {"status": error.status, "message": str(error)}
    return check_access(grant)


# ---------------------------------------------------------------------------
# Reporting and inventory (read-only)


def _account(value: str) -> str:
    return providers.numeric_id(value, PLATFORM, AppleAdsError)


def list_ad_accounts() -> dict[str, Any]:
    """List the Apple Ads ad accounts this API user can access, with roles."""
    with _client(load_grant()) as client:
        acls = (_call(client, "GET", "/acls").get("result") or {}).get("acls") or []
    data = [{**providers.pick(acl.get("adAccount") or {}, ("id", "name", "orgId")), "roles": acl.get("roles", [])}
            for acl in acls]
    return {"data": data, "count": len(data)}


def _query(client: httpx.Client, path: str, filters: list[dict] | None = None, **body) -> list[dict]:
    rows, offset = [], 0
    while True:
        payload = _call(client, "POST", path, json={
            **body, "filters": filters or [], "pagination": {"offset": offset, "pageSize": PAGE_SIZE, "fetchTotalCount": True},
        })
        result = payload.get("result")
        batch = result.get("rows") if isinstance(result, dict) else result
        if not isinstance(batch, list):
            raise AppleAdsError("invalid_response", "Apple Ads returned an unexpected list.")
        rows.extend(batch)
        total = (payload.get("pagination") or {}).get("totalCount")
        offset += len(batch)
        if not batch or total is None or offset >= int(total):
            return rows


CAMPAIGN_FIELDS = ("id", "name", "adAccountId", "status", "systemStatus", "promotedObjectType", "promotedObjectId",
                   "dailyBudget", "billingEvent", "bidStrategy", "targeting", "startTime", "endTime", "deleted")


def list_campaigns(ad_account_id: str) -> dict[str, Any]:
    """List Apple Ads campaigns in an ad account with status, daily budget, placement and countries."""
    account = _account(ad_account_id)
    with _client(load_grant(), account) as client:
        rows = _query(client, "/campaigns/query")
    data = [providers.pick(row, CAMPAIGN_FIELDS) for row in rows]
    return {"data": data, "count": len(data)}


def list_ad_groups(ad_account_id: str, campaign_id: str) -> dict[str, Any]:
    """List Apple Ads ad groups for a campaign with status, bid strategy and schedule."""
    account = _account(ad_account_id)
    with _client(load_grant(), account) as client:
        rows = _query(client, "/adgroups/query", [
            {"field": "campaignId", "operator": "EQUALS", "value": _account(campaign_id)}])
    data = [providers.pick(row, ("id", "name", "campaignId", "status", "systemStatus", "pricingModel",
                                 "bidStrategy", "startTime", "endTime", "deleted")) for row in rows]
    return {"data": data, "count": len(data)}


def get_performance(
    ad_account_id: str,
    start_date: str,
    end_date: str,
    level: ReportLevel = "campaigns",
    campaign_id: str | None = None,
    daily: bool = False,
) -> dict[str, Any]:
    """Report Apple Ads App Store metrics between inclusive dates (YYYY-MM-DD, UTC).

    level is campaigns, adgroups, keywords or searchterms; every level except
    campaigns needs a campaign_id. Rows include localSpend (amount string and
    currency), impressions, taps, ttr, cpt and install metrics as Apple returns them.
    Daily breakdowns cover at most 90 days.
    """
    start, end = reporting.date_range(start_date, end_date)
    if level != "campaigns" and not campaign_id:
        raise AppleAdsError("invalid_request", "Give a campaign_id for ad group, keyword and search term reports.")
    if daily and (end - start).days >= 90:
        raise AppleAdsError("invalid_range", "Apple limits daily reports to 90 days.")
    time_range = {"start": str(start), "end": str(end), "timeZone": "UTC"}
    if daily and start != end:
        time_range["granularity"] = "DAILY"
    filters = [{"field": "campaignId", "operator": "EQUALS", "value": _account(campaign_id)}] if campaign_id else []
    account = _account(ad_account_id)
    with _client(load_grant(), account) as client:
        rows = _query(client, f"/reports/apps/{level}/query", filters, timeRange=time_range)
    return {"data": rows, "count": len(rows), "start_date": str(start), "end_date": str(end), "time_zone": "UTC"}


# ---------------------------------------------------------------------------
# ads_summary source


def summary_accounts() -> dict[str, dict]:
    return {str(row["id"]): row for row in list_ad_accounts()["data"]}


def _account_currency(account_id: str) -> str:
    with _client(load_grant(), account_id) as client:
        result = _call(client, "GET", f"/ad-accounts/{account_id}").get("result") or {}
    return result.get("currency") or result.get("currencyCode")


def summary_totals(account: dict, start, end):
    account_id = str(account["id"])
    report = get_performance(account_id, str(start), str(end))
    currencies, rows = set(), []
    for row in report["data"]:
        metrics = row.get("totalMetrics") or {}
        spend = metrics.get("localSpend") or {"amount": "0"}
        if spend.get("currency"):
            currencies.add(spend["currency"])
        rows.append((Decimal(str(spend["amount"])), int(metrics.get("impressions") or 0), int(metrics.get("taps") or 0)))
    if len(currencies) > 1:
        raise AppleAdsError("invalid_response", "Apple returned more than one currency for one ad account.")
    currency = currencies.pop() if currencies else _account_currency(account_id)
    return currency, rows


# ---------------------------------------------------------------------------
# Spend adapter: see spend.py for the approval flow.


def read_spend_state(account_id: str, level: str, target_id: str) -> dict:
    if level != "campaign":
        raise AppleAdsError("invalid_request", "Apple Ads budgets and status changes apply to campaigns.")
    account, campaign = _account(account_id), _account(target_id)
    with _client(load_grant(), account) as client:
        row = _call(client, "GET", f"/campaigns/{campaign}").get("result") or {}
    if str(row.get("adAccountId")) != account or row.get("deleted"):
        raise AppleAdsError("not_found", "Apple Ads did not return that campaign in this ad account.")
    money = (row.get("dailyBudget") or {}).get("value") or {}
    return {
        "name": row.get("name"),
        "status": {"ENABLED": "active", "PAUSED": "paused"}.get(row.get("status"), str(row.get("status", "")).lower()),
        "daily_budget": Decimal(str(money["amount"])) if money.get("amount") is not None else None,
        "currency": money.get("currency") or _account_currency(account),
        "budget_editable": money.get("amount") is not None,
        "budget_note": None if money.get("amount") is not None else "Apple did not return a daily budget for this campaign.",
        "ref": {"account": account, "campaign": campaign},
    }


def write_spend_change(proposal: dict) -> None:
    ref, after = proposal["ref"], proposal["after"]
    if "status" in after:
        body = {"status": "ENABLED" if after["status"] == "active" else "PAUSED"}
    else:
        body = {"dailyBudget": {"value": {"amount": f"{Decimal(after['daily_budget_amount']):.2f}",
                                          "currency": proposal["before"]["currency"]}}}
    with _client(load_grant(), ref["account"]) as client:
        _call(client, "PUT", f"/campaigns/{ref['campaign']}", mutation=True, json=body)
