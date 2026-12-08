"""Microsoft Advertising (Bing Ads API v13, REST) with the advertiser's own Entra app.

Microsoft stops new SOAP features on 1 October 2026 and turns SOAP off on
31 January 2027, so this connector uses only the v13 REST endpoints.
Docs: https://learn.microsoft.com/en-us/advertising/guides/?view=bingads-13

The sign-in is a public (desktop) client with PKCE, so no client secret is stored.
Every call also needs the advertiser's developer token from the Microsoft
Advertising Developer Portal; it is saved in a user-only file at login.
"""

import csv
import io
import os
import secrets
import time
import zipfile
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any, Literal

import httpx

from . import oauth, providers, reporting

AUTHORIZE_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
TOKEN_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
ADS_SCOPE = "https://ads.microsoft.com/msads.manage"
CAMPAIGN_API = "https://campaign.api.bingads.microsoft.com/CampaignManagement/v13"
CUSTOMER_API = "https://clientcenter.api.bingads.microsoft.com/CustomerManagement/v13"
REPORTING_API = "https://reporting.api.bingads.microsoft.com/Reporting/v13"
CALLBACK_PORT = 8765
CALLBACK_PATH = "/microsoft/callback"
CLIENT_ID_ENV = "MICROSOFT_ADS_CLIENT_ID"
DEVELOPER_TOKEN_ENV = "MICROSOFT_ADS_DEVELOPER_TOKEN"
LOGIN = "campaign-mcp login --provider microsoft"
PLATFORM = "Microsoft Advertising"
DEFAULT_CAMPAIGN_TYPES = "Search Shopping Audience PerformanceMax"
REPORT_POLL_SECONDS = 90
ReportLevel = Literal["account", "campaign", "ad_group"]
REPORTS = {
    "account": ("AccountPerformanceReportRequest", ["AccountId", "AccountName"]),
    "campaign": ("CampaignPerformanceReportRequest", ["AccountId", "CampaignId", "CampaignName", "CampaignStatus"]),
    "ad_group": ("AdGroupPerformanceReportRequest", ["AccountId", "CampaignId", "CampaignName", "AdGroupId", "AdGroupName"]),
}
METRIC_COLUMNS = ["CurrencyCode", "Spend", "Impressions", "Clicks", "Conversions", "Revenue"]


class MicrosoftAdsError(providers.ProviderError):
    pass


# ---------------------------------------------------------------------------
# Sign-in


def login(client_id: str, developer_token: str) -> dict[str, str]:
    verifier, challenge = oauth.pkce_pair()
    code, redirect_uri = oauth.await_authorization(AUTHORIZE_URL, {
        "client_id": client_id, "scope": f"openid profile {ADS_SCOPE} offline_access",
        "code_challenge": challenge, "code_challenge_method": "S256", "nonce": secrets.token_urlsafe(16),
    }, port=CALLBACK_PORT, path=CALLBACK_PATH)
    grant = oauth.exchange_code(TOKEN_URL, {
        "client_id": client_id, "grant_type": "authorization_code", "code": code,
        "redirect_uri": redirect_uri, "code_verifier": verifier, "scope": f"{ADS_SCOPE} offline_access",
    }, platform="Microsoft", requested_scopes=(ADS_SCOPE,))
    if not grant.refresh_token:
        raise oauth.SignInError("Microsoft did not issue a refresh token. Allow offline access.")
    grant = replace(grant, client_id=client_id)
    status = check_access(grant, developer_token)
    if status["status"] not in {"connected", "no_ad_accounts"}:
        raise oauth.SignInError(status["message"])
    oauth.save_grant("microsoft", grant)
    oauth.save_app_settings("microsoft", {"client_id": client_id, "developer_token": developer_token})
    return status


def refresh(grant: oauth.Grant) -> oauth.Grant:
    client_id = grant.client_id or oauth.load_app_settings("microsoft").get("client_id") or os.environ.get(CLIENT_ID_ENV)
    if not client_id:
        raise oauth.SignInError(f"Run {LOGIN} again.")
    updated = oauth.exchange_code(TOKEN_URL, {
        "client_id": client_id, "grant_type": "refresh_token", "refresh_token": grant.refresh_token,
        "scope": f"{ADS_SCOPE} offline_access",
    }, platform="Microsoft", requested_scopes=(ADS_SCOPE,))
    return replace(updated, refresh_token=updated.refresh_token or grant.refresh_token, client_id=client_id)


def developer_token() -> str:
    token = os.environ.get(DEVELOPER_TOKEN_ENV) or oauth.load_app_settings("microsoft").get("developer_token")
    if not token:
        raise MicrosoftAdsError("signed_out", f"Set {DEVELOPER_TOKEN_ENV} or run {LOGIN} again.")
    return token


def _client(grant: oauth.Grant, token: str | None, customer_id: str | None = None, account_id: str | None = None) -> httpx.Client:
    headers = {"Authorization": f"Bearer {grant.access_token}",
               "Accept": "application/json", "Content-Type": "application/json"}
    if customer_id:
        headers["CustomerId"] = customer_id
    if account_id:
        headers["CustomerAccountId"] = account_id
    relay = oauth.api_relay("microsoft", grant)
    if relay is None:
        headers["DeveloperToken"] = token or developer_token()
        return httpx.Client(headers=headers, timeout=60)

    # A sign-in broker's relay adds its developer token server-side. Calls keep their
    # Microsoft paths under the relay, e.g. {relay}/campaign/CampaignManagement/v13/...
    def through_relay(request: httpx.Request) -> None:
        service = request.url.host.split(".", 1)[0]
        request.url = httpx.URL(f"{relay.rstrip('/')}/{service}{request.url.raw_path.decode()}")
        request.headers["Host"] = request.url.netloc.decode()

    return httpx.Client(headers=headers, timeout=60, event_hooks={"request": [through_relay]})


def _session(customer_id: str | None = None, account_id: str | None = None) -> httpx.Client:
    return _client(oauth.load_grant("microsoft", LOGIN), None, customer_id, account_id)


def _call(client: httpx.Client, method: str, url: str, body: dict, *, mutation: bool = False) -> dict:
    payload = providers.request_json(client, method, url, platform=PLATFORM, login=LOGIN,
                                     error=MicrosoftAdsError, mutation=mutation, json=body)
    if not isinstance(payload, dict):
        raise MicrosoftAdsError("invalid_response", "Microsoft Advertising returned an unexpected response.")
    return payload


def _accounts(client: httpx.Client) -> list[dict]:
    user = _call(client, "POST", f"{CUSTOMER_API}/User/Query", {"UserId": None})
    accounts = []
    for role in user.get("CustomerRoles") or []:
        customer = str(role["CustomerId"])
        rows = _call(client, "POST", f"{CUSTOMER_API}/AccountsInfo/Query",
                     {"CustomerId": customer, "OnlyParentAccounts": False}).get("AccountsInfo") or []
        for row in rows:
            accounts.append({
                "id": str(row["Id"]), "name": row.get("Name"), "number": row.get("Number"),
                "status": row.get("AccountLifeCycleStatus"), "pause_reason": row.get("PauseReason"),
                "customer_id": customer,
            })
    return list({account["id"]: account for account in accounts}.values())


def check_access(grant: oauth.Grant, token: str | None = None) -> dict[str, str]:
    try:
        with _client(grant, token) as client:
            accounts = _accounts(client)
    except (MicrosoftAdsError, KeyError, TypeError) as error:
        return {"status": getattr(error, "status", "invalid_response"),
                "message": str(error) if isinstance(error, MicrosoftAdsError) else "Microsoft returned unexpected account data."}
    if not accounts:
        return {"status": "no_ad_accounts", "message": "Microsoft accepted the sign-in. This user has no ad accounts."}
    return {"status": "connected", "message": f"Microsoft Advertising API access verified for {len(accounts)} ad account(s)."}


def connection_status() -> dict[str, str]:
    return oauth.connection_status("microsoft", LOGIN, check_access)


# ---------------------------------------------------------------------------
# Reporting and inventory (read-only)


def _id(value: str) -> str:
    return providers.numeric_id(value, PLATFORM, MicrosoftAdsError)


def list_accounts() -> dict[str, Any]:
    """List the Microsoft Advertising ad accounts this user can access, with their manager (customer) IDs."""
    with _session() as client:
        data = _accounts(client)
    return {"data": data, "count": len(data)}


def _customer_for(account_id: str) -> str:
    for account in list_accounts()["data"]:
        if account["id"] == account_id:
            return account["customer_id"]
    raise MicrosoftAdsError("not_found", "This Microsoft Advertising user cannot access that ad account.")


def _account_details(client: httpx.Client, account_id: str) -> dict:
    return _call(client, "POST", f"{CUSTOMER_API}/Account/Query", {"AccountId": account_id}).get("Account") or {}


def list_campaigns(account_id: str, campaign_types: str = DEFAULT_CAMPAIGN_TYPES) -> dict[str, Any]:
    """List Microsoft Advertising campaigns with status, budget type, daily budget and shared budget ID."""
    account = _id(account_id)
    with _session(_customer_for(account), account) as client:
        rows = _call(client, "POST", f"{CAMPAIGN_API}/Campaigns/QueryByAccountId",
                     {"AccountId": account, "CampaignType": campaign_types}).get("Campaigns") or []
    fields = ("Id", "Name", "CampaignType", "Status", "BudgetType", "DailyBudget", "BudgetId", "TimeZone",
              "StartDate", "EndDate", "Languages")
    data = [providers.pick(row, fields) for row in rows]
    return {"data": data, "count": len(data)}


def list_ad_groups(account_id: str, campaign_id: str) -> dict[str, Any]:
    """List Microsoft Advertising ad groups in a campaign with status, bids and schedule."""
    account = _id(account_id)
    with _session(_customer_for(account), account) as client:
        rows = _call(client, "POST", f"{CAMPAIGN_API}/AdGroups/QueryByCampaignId",
                     {"CampaignId": _id(campaign_id)}).get("AdGroups") or []
    fields = ("Id", "Name", "Status", "CpcBid", "StartDate", "EndDate", "Network", "AdGroupType")
    data = [providers.pick(row, fields) for row in rows]
    return {"data": data, "count": len(data)}


def _date(value: date) -> dict[str, int]:
    return {"Day": value.day, "Month": value.month, "Year": value.year}


def _run_report(client: httpx.Client, request: dict) -> list[dict]:
    submitted = _call(client, "POST", f"{REPORTING_API}/GenerateReport/Submit", {"ReportRequest": request})
    request_id = submitted.get("ReportRequestId")
    if not request_id:
        raise MicrosoftAdsError("invalid_response", "Microsoft did not return a report request ID.")
    deadline = time.monotonic() + REPORT_POLL_SECONDS
    delay = 1.0
    while True:
        status = _call(client, "POST", f"{REPORTING_API}/GenerateReport/Poll",
                       {"ReportRequestId": request_id}).get("ReportRequestStatus") or {}
        state = status.get("Status")
        if state == "Success":
            break
        if state == "Error":
            raise MicrosoftAdsError("api_error", "Microsoft could not generate the report.")
        if time.monotonic() > deadline:
            raise MicrosoftAdsError("timeout", "Microsoft is still generating the report. Try again shortly.")
        time.sleep(delay)
        delay = min(delay * 2, 10)
    url = status.get("ReportDownloadUrl")
    if not url:
        return []  # Microsoft returns no file when the report has no rows.
    try:
        response = httpx.get(url, timeout=60)
        response.raise_for_status()
    except httpx.HTTPError:
        raise MicrosoftAdsError("unavailable", "Could not download the Microsoft Advertising report.") from None
    try:
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            text = archive.read(archive.namelist()[0]).decode("utf-8-sig")
    except (zipfile.BadZipFile, IndexError, KeyError, UnicodeDecodeError):
        raise MicrosoftAdsError("invalid_response", "Microsoft returned an unreadable report file.") from None
    return list(csv.DictReader(io.StringIO(text)))


def get_performance(
    account_id: str, start_date: str, end_date: str, level: ReportLevel = "campaign", daily: bool = False,
) -> dict[str, Any]:
    """Report Microsoft Advertising delivery between inclusive dates (YYYY-MM-DD) in the account time zone.

    level is account, campaign or ad_group. Spend and Revenue (conversion value) are in
    the account currency. Values are returned as the CSV strings Microsoft provides.
    """
    start, end = reporting.date_range(start_date, end_date)
    account = _id(account_id)
    report_type, columns = REPORTS[level]
    with _session(_customer_for(account), account) as client:
        time_zone = _account_details(client, account).get("TimeZone")
        request = {
            "Type": report_type, "ReportName": "campaign-mcp", "Format": "Csv", "FormatVersion": "2.0",
            "ExcludeReportHeader": True, "ExcludeReportFooter": True, "ExcludeColumnHeaders": False,
            "ReturnOnlyCompleteData": False, "Aggregation": "Daily" if daily else "Summary",
            "Columns": ([*columns, "TimePeriod"] if daily else columns) + METRIC_COLUMNS,
            "Scope": {"AccountIds": [account]},
            "Time": {"CustomDateRangeStart": _date(start), "CustomDateRangeEnd": _date(end),
                     **({"ReportTimeZone": time_zone} if time_zone else {})},
        }
        rows = _run_report(client, request)
    return {"data": rows, "count": len(rows), "start_date": str(start), "end_date": str(end), "time_zone": time_zone}


# ---------------------------------------------------------------------------
# ads_summary source


def summary_accounts() -> dict[str, dict]:
    return {account["id"]: account for account in list_accounts()["data"]}


def _number(value: str | None) -> Decimal:
    return Decimal((value or "0").replace(",", "") or "0")


def summary_totals(account: dict, start, end):
    report = get_performance(account["id"], str(start), str(end), level="account")
    currencies = {row["CurrencyCode"] for row in report["data"] if row.get("CurrencyCode")}
    if not currencies:
        with _session(account["customer_id"], account["id"]) as client:
            currencies = {_account_details(client, account["id"]).get("CurrencyCode")}
    if len(currencies) != 1:
        raise MicrosoftAdsError("invalid_response", "Microsoft returned more than one currency for one account.")
    rows = [(_number(row.get("Spend")), int(_number(row.get("Impressions"))), int(_number(row.get("Clicks"))))
            for row in report["data"]]
    return currencies.pop(), rows


# ---------------------------------------------------------------------------
# Spend adapter: see spend.py for the approval flow.


def read_spend_state(account_id: str, level: str, target_id: str) -> dict:
    if level != "campaign":
        raise MicrosoftAdsError("invalid_request", "Microsoft Advertising spend changes apply to campaigns.")
    account, campaign = _id(account_id), _id(target_id)
    customer = _customer_for(account)
    with _session(customer, account) as client:
        details = _account_details(client, account)
        rows = _call(client, "POST", f"{CAMPAIGN_API}/Campaigns/QueryByIds", {
            "AccountId": account, "CampaignIds": [campaign], "CampaignType": DEFAULT_CAMPAIGN_TYPES,
        }).get("Campaigns") or []
    rows = [row for row in rows if row and str(row.get("Id")) == campaign]
    if len(rows) != 1:
        raise MicrosoftAdsError("not_found", "Microsoft did not return that campaign in this account.")
    row = rows[0]
    note = None
    if row.get("BudgetId") not in (None, "", 0, "0"):
        note = "This campaign uses a shared budget. Changing it would change other campaigns too."
    elif row.get("BudgetType") not in {"DailyBudgetStandard", "DailyBudgetAccelerated"}:
        note = "This campaign does not use a daily budget."
    budget = row.get("DailyBudget")
    return {
        "name": row.get("Name"),
        "status": {"Active": "active", "Paused": "paused"}.get(row.get("Status"), str(row.get("Status", "")).lower()),
        "daily_budget": Decimal(str(budget)).normalize() if budget is not None else None,
        "currency": details.get("CurrencyCode", ""),
        "budget_editable": note is None and budget is not None,
        "budget_note": note if note or budget is not None else "Microsoft did not return a budget amount.",
        "ref": {"account": account, "customer": customer, "campaign": campaign},
    }


def write_spend_change(proposal: dict) -> None:
    ref, after = proposal["ref"], proposal["after"]
    update: dict[str, Any] = {"Id": ref["campaign"]}
    if "status" in after:
        update["Status"] = "Active" if after["status"] == "active" else "Paused"
    else:
        update["DailyBudget"] = float(after["daily_budget_amount"])
    with _session(ref["customer"], ref["account"]) as client:
        result = _call(client, "PUT", f"{CAMPAIGN_API}/Campaigns",
                       {"AccountId": ref["account"], "Campaigns": [update]}, mutation=True)
    errors = [error for error in result.get("PartialErrors") or [] if error]
    if errors:
        detail = errors[0].get("Message") or errors[0].get("ErrorCode") or "unknown error"
        raise MicrosoftAdsError("write_rejected", f"Microsoft rejected the change: {detail}")
