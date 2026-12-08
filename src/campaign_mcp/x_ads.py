"""Connect Campaign MCP to X's Ads MCP server with your own X developer app."""

import asyncio
import os
from dataclasses import replace

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from . import oauth, providers

CLIENT_ID_ENV = "X_ADS_CLIENT_ID"
REDIRECT_PORT = 8765
REDIRECT_PATH = "/x/callback"
AUTHORIZE_URL = "https://x.com/i/oauth2/authorize"
TOKEN_URL = "https://api.x.com/2/oauth2/token"
MCP_URL = "https://ads-api.x.com/mcp"
READ_SCOPES = ("ads.read", "offline.access")
WRITE_SCOPES = (*READ_SCOPES, "ads.write", "media.write")
LOGIN = "campaign-mcp login --provider x"


async def discover_tools(grant: oauth.Grant):
    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {grant.access_token}"}, timeout=30,
    ) as client:
        async with streamable_http_client(MCP_URL, http_client=client) as (reader, writer, _):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                page = await session.list_tools()
                result = list(page.tools)
                while page.nextCursor:
                    page = await session.list_tools(cursor=page.nextCursor)
                    result.extend(page.tools)
                return result


def check_access(grant: oauth.Grant) -> dict[str, str]:
    try:
        available = asyncio.run(discover_tools(grant))
    except Exception as error:
        # The SDK can nest the HTTP error in task-group errors during shutdown.
        pending = [error]
        while pending:
            current = pending.pop()
            if isinstance(current, BaseExceptionGroup):
                pending.extend(current.exceptions)
            elif isinstance(current, httpx.HTTPStatusError):
                code = current.response.status_code
                return {"status": "access_denied" if code in {401, 403} else "api_error",
                        "message": f"X Ads MCP returned HTTP {code}."}
        return {"status": "unavailable", "message": "Could not complete tool discovery on X Ads MCP."}
    if not available:
        return {"status": "unavailable", "message": "X Ads MCP returned an empty tool list."}
    return {"status": "connected", "message": f"Connected to X Ads MCP. Discovered {len(available)} tools."}


def configured_client_id(client_id: str | None = None) -> str:
    """Return the X OAuth 2.0 client ID of the user's own app (public client with PKCE)."""
    value = (client_id or os.environ.get(CLIENT_ID_ENV, "")).strip()
    if not value:
        raise oauth.SignInError(
            f"Set {CLIENT_ID_ENV} or pass --client-id with the OAuth 2.0 client ID of your X developer app."
        )
    return value


def login(client_id: str | None = None, *, write: bool = False) -> dict[str, str]:
    client_id = configured_client_id(client_id)
    verifier, challenge = oauth.pkce_pair()
    scopes = WRITE_SCOPES if write else READ_SCOPES
    code, callback = oauth.await_authorization(
        AUTHORIZE_URL, {"client_id": client_id, "scope": " ".join(scopes),
                        "code_challenge": challenge, "code_challenge_method": "S256"},
        port=REDIRECT_PORT, path=REDIRECT_PATH,
    )
    grant = oauth.exchange_code(
        TOKEN_URL, {"client_id": client_id, "grant_type": "authorization_code",
                    "code": code, "code_verifier": verifier, "redirect_uri": callback},
        platform="X", requested_scopes=scopes,
    )
    if not grant.refresh_token:
        raise oauth.SignInError("X did not issue a refresh token. Authorize offline access.")
    grant = replace(grant, client_id=client_id)
    oauth.save_grant("x", grant)
    return check_access(grant)


def refresh(grant: oauth.Grant) -> oauth.Grant:
    client_id = configured_client_id(grant.client_id)
    updated = oauth.exchange_code(
        TOKEN_URL, {"client_id": client_id, "grant_type": "refresh_token",
                    "refresh_token": grant.refresh_token}, platform="X", requested_scopes=grant.scopes,
    )
    return replace(updated, refresh_token=updated.refresh_token or grant.refresh_token, client_id=client_id)


def connection_status() -> dict[str, str]:
    return oauth.connection_status("x", LOGIN, check_access)


# ---------------------------------------------------------------------------
# Read-only REST reporting for ads_summary. X accepts OAuth 2.0 bearer tokens
# with the ads.read scope on the Ads API; apps created before OAuth 2.0 support
# can still use OAuth 1.0a until 31 March 2027, which Campaign MCP does not use.
# Docs: https://docs.x.com/x-ads-api/analytics

ADS_API = "https://ads-api.x.com/12"
STATS_MAX_DAYS = 7


class XAdsError(providers.ProviderError):
    pass


def _rest(client: httpx.Client, path: str, params: dict | None = None) -> dict:
    payload = providers.request_json(client, "GET", f"{ADS_API}{path}", platform="X Ads", login=LOGIN,
                                     error=XAdsError, params=params)
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise XAdsError("invalid_response", "X Ads returned an unexpected response.")
    return payload


def _rest_client() -> httpx.Client:
    grant = oauth.load_grant("x", LOGIN)
    return httpx.Client(headers={"Authorization": f"Bearer {grant.access_token}", "Accept": "application/json"},
                        timeout=30)


def _all(client: httpx.Client, path: str, params: dict) -> list[dict]:
    rows, cursor = [], None
    while True:
        payload = _rest(client, path, {**params, **({"cursor": cursor} if cursor else {})})
        rows.extend(payload["data"])
        cursor = payload.get("next_cursor")
        if not cursor:
            return rows


def summary_accounts() -> dict[str, dict]:
    with _rest_client() as client:
        accounts = _all(client, "/accounts", {"count": 1000})
    return {str(account["id"]): account for account in accounts if not account.get("deleted")}


def _metric(metrics: dict, name: str) -> int:
    return sum(value for value in (metrics.get(name) or []) if value is not None)


def summary_totals(account: dict, start, end):
    from datetime import timedelta
    from decimal import Decimal

    account_id = str(account["id"])
    with _rest_client() as client:
        instruments = _all(client, f"/accounts/{account_id}/funding_instruments", {"count": 1000})
        currencies = {item["currency"] for item in instruments if item.get("currency") and not item.get("deleted")}
        if len(currencies) != 1:
            raise XAdsError("invalid_response", "X did not return a single funding currency for this account.")
        rows = []
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(end, chunk_start + timedelta(days=STATS_MAX_DAYS - 1))
            # Date-only times are midnight in the ads account's time zone; end_time is exclusive.
            payload = _rest(client, f"/stats/accounts/{account_id}", {
                "entity": "ACCOUNT", "entity_ids": account_id, "granularity": "TOTAL",
                "metric_groups": "ENGAGEMENT,BILLING", "placement": "ALL_ON_TWITTER",
                "start_time": str(chunk_start), "end_time": str(chunk_end + timedelta(days=1)),
            })
            for entity in payload["data"]:
                for segment in entity.get("id_data") or []:
                    metrics = segment.get("metrics") or {}
                    rows.append((Decimal(_metric(metrics, "billed_charge_local_micro")) / 1_000_000,
                                 _metric(metrics, "impressions"), _metric(metrics, "clicks")))
            chunk_start = chunk_end + timedelta(days=1)
    return currencies.pop(), rows
