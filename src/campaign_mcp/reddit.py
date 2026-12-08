import hashlib
import json
import os
from collections.abc import Iterator
from typing import Any

import httpx

from . import credential_context, drafts, oauth
from .storage import managed_file

AUTHORIZE_URL = "https://www.reddit.com/api/v1/authorize"
TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
ADS_API = "https://ads-api.reddit.com/api/v3"
CALLBACK_PORT = 8765
CALLBACK_PATH = "/reddit/callback"
LOGIN_COMMAND = "campaign-mcp login --provider reddit"
WRITE_LOGIN_COMMAND = f"{LOGIN_COMMAND} --write"
DEFAULT_REPORT_FIELDS = ("SPEND", "IMPRESSIONS", "CLICKS", "CTR", "CPC", "ECPM")


class RedditAdsError(RuntimeError):
    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


def headers() -> dict[str, str]:
    return {"User-Agent": os.environ.get("REDDIT_ADS_USER_AGENT", "desktop:campaign-mcp:v0.1.0")}


def _ads_client(grant: oauth.Grant) -> httpx.Client:
    return httpx.Client(
        headers={**headers(), "Authorization": f"Bearer {grant.access_token}", "Accept": "application/json"},
        timeout=30,
    )


def _request(
    client: httpx.Client,
    url: httpx.URL,
    report_query: dict[str, Any] | None = None,
    *,
    mutation: bool = False,
    method: str = "POST",
) -> dict[str, Any]:
    try:
        if report_query is None:
            response = client.get(url)
        else:
            response = client.request(method, url, json={"data": report_query})
    except httpx.RequestError:
        if mutation:
            raise RedditAdsError("outcome_unknown", "Reddit did not confirm the write. Check for the ad before retrying.") from None
        raise RedditAdsError("unavailable", "Could not reach Reddit Ads.") from None

    if not mutation:
        credential_context.check_provider_access(response)
    if response.status_code == 401:
        raise RedditAdsError("unauthorized", f"Reddit rejected the token. Run {LOGIN_COMMAND} again.")
    if response.status_code == 403:
        scope = "adsedit" if mutation else "adsread"
        raise RedditAdsError("access_denied", f"Reddit denied Ads API access. Check the app's {scope} scope and your business role.")
    if response.status_code == 429:
        raise RedditAdsError("rate_limited", "Reddit Ads rate limit reached. Retry after the limit resets.")
    if not response.is_success:
        if mutation:
            if response.status_code == 408 or response.status_code >= 500:
                raise RedditAdsError("outcome_unknown", f"Reddit did not confirm the write (HTTP {response.status_code}).")
            raise RedditAdsError("write_rejected", f"Reddit rejected the write (HTTP {response.status_code}).")
        raise RedditAdsError("api_error", f"Reddit Ads returned HTTP {response.status_code}.")

    try:
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError
        return payload
    except ValueError:
        raise RedditAdsError("invalid_response", "Reddit Ads returned an unexpected response.") from None


def _rows(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
        raise RedditAdsError("invalid_response", "Reddit Ads returned an unexpected list of records.")
    return data


def _pages(path: str, report_query: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
    first = httpx.URL(f"{ADS_API}{path}", params={"page.size": 100})
    seen = set()
    url = first
    grant = oauth.load_grant("reddit", LOGIN_COMMAND)
    with _ads_client(grant) as client:
        while url not in seen:
            seen.add(url)
            payload = _request(client, url, report_query)
            yield payload
            pagination = payload.get("pagination")
            if not isinstance(pagination, dict):
                raise RedditAdsError("invalid_response", "Reddit Ads returned invalid pagination metadata.")
            next_url = pagination.get("next_url")
            if next_url is None:
                return
            if not isinstance(next_url, str) or not next_url:
                raise RedditAdsError("invalid_pagination", "Reddit Ads returned an invalid pagination URL.")
            try:
                url = httpx.URL(next_url)
            except (httpx.InvalidURL, ValueError):
                raise RedditAdsError("invalid_pagination", "Reddit Ads returned an invalid pagination URL.") from None
            if (
                url.scheme != first.scheme
                or url.netloc != first.netloc
                or url.raw_path.split(b"?", 1)[0] != first.raw_path.split(b"?", 1)[0]
                or url.userinfo
                or url.fragment
            ):
                raise RedditAdsError("invalid_pagination", "Reddit Ads returned a pagination URL outside the requested endpoint.")
    raise RedditAdsError("invalid_pagination", "Reddit Ads repeated a pagination URL.")


def _resource_id(value: str) -> str:
    if not value or not value.isascii() or not all(character.isalnum() or character in "_-" for character in value):
        raise RedditAdsError("invalid_id", "Use the business or ad account ID returned by Reddit Ads.")
    return value


def _list(path: str, fields: tuple[str, ...]) -> dict[str, Any]:
    data = [
        {field: row[field] for field in fields if field in row}
        for page in _pages(path)
        for row in _rows(page.get("data"))
    ]
    return {"data": data, "count": len(data)}


def list_businesses() -> dict[str, Any]:
    """List all Reddit Ads businesses accessible with the current OAuth grant."""
    return _list("/me/businesses", ("id", "name", "website_url"))


def list_ad_accounts(business_id: str) -> dict[str, Any]:
    """List all accessible ad accounts for a Reddit Ads business. Use the ID from list businesses."""
    return _list(
        f"/businesses/{_resource_id(business_id)}/ad_accounts",
        ("id", "name", "business_id", "currency", "time_zone_id", "created_at"),
    )


def list_campaigns(ad_account_id: str) -> dict[str, Any]:
    """List all campaigns Reddit returns for an ad account, without applying a status filter."""
    return _list(
        f"/ad_accounts/{_resource_id(ad_account_id)}/campaigns",
        (
            "id", "name", "objective", "configured_status", "delivery_status", "effective_status",
            "created_at", "start_time", "end_time", "schedule", "spend_cap", "bid_strategy",
        ),
    )


def list_ad_groups(ad_account_id: str) -> dict[str, Any]:
    """List Reddit ad groups in this account with campaign IDs, targeting and delivery settings."""
    return _list(
        f"/ad_accounts/{_resource_id(ad_account_id)}/ad_groups",
        (
            "id", "campaign_id", "name", "configured_status", "effective_status",
            "targeting", "start_time", "end_time", "bid_type", "bid_value",
            "goal_type", "goal_value", "updated_at",
        ),
    )


def list_ads(ad_account_id: str) -> dict[str, Any]:
    """List all ads Reddit returns for an ad account, with campaign IDs, destinations, and delivery status."""
    return _list(
        f"/ad_accounts/{_resource_id(ad_account_id)}/ads",
        (
            "id", "name", "campaign_id", "ad_group_id", "configured_status", "delivery_status",
            "effective_status", "rejection_reason", "created_at", "type", "click_url", "destination",
            "post_id", "supplementary_text",
        ),
    )


def get_performance(
    ad_account_id: str,
    starts_at: str,
    ends_at: str,
    breakdowns: list[str] | None = None,
    fields: list[str] | None = None,
    time_zone_id: str | None = None,
) -> dict[str, Any]:
    """Run a read-only Reddit Ads v3 report using YYYY-MM-DDTHH:00:00Z timestamps.

    Omit breakdowns for account totals, use CAMPAIGN_ID for campaigns or AD_ID for ads.
    Use Reddit's documented field names. Monetary metrics such as SPEND, CPC and ECPM
    are returned in millionths of the ad account currency. Use time_zone_id for date
    breakdowns when needed. The response includes the source timestamp for the metrics.
    """
    query = {"starts_at": starts_at, "ends_at": ends_at, "fields": fields or list(DEFAULT_REPORT_FIELDS)}
    if breakdowns:
        query["breakdowns"] = breakdowns
    if time_zone_id:
        query["time_zone_id"] = time_zone_id

    data = []
    updated_at = []
    for page in _pages(f"/ad_accounts/{_resource_id(ad_account_id)}/reports", report_query=query):
        report = page.get("data")
        if not isinstance(report, dict):
            raise RedditAdsError("invalid_response", "Reddit Ads returned an unexpected report.")
        data.extend(_rows(report.get("metrics")))
        if isinstance(report.get("metrics_updated_at"), str):
            updated_at.append(report["metrics_updated_at"])
    return {"data": data, "count": len(data), "metrics_updated_at": min(updated_at, default=None), "query": query}


def connection_status() -> dict[str, Any]:
    try:
        grant = oauth.load_grant("reddit", LOGIN_COMMAND)
    except oauth.GrantUnavailable as error:
        return {"status": error.status, "message": str(error), "write_authorized": False}
    result = check_access(grant)
    return {**result, "write_authorized": result["status"] == "connected" and "adsedit" in grant.scopes}


def check_access(grant: oauth.Grant) -> dict[str, str]:
    try:
        with _ads_client(grant) as client:
            url = httpx.URL(f"{ADS_API}/me/businesses", params={"page.size": 1})
            businesses = _rows(_request(client, url).get("data"))
    except RedditAdsError as error:
        return {"status": error.status, "message": str(error)}
    if not businesses:
        return {"status": "connected", "message": "Reddit accepted the connection. This member has no accessible ad businesses."}
    return {"status": "connected", "message": "Reddit Ads API access verified."}


def login(client_id: str, client_secret: str, *, write: bool = False) -> dict[str, str]:
    code, redirect_uri = oauth.await_authorization(
        AUTHORIZE_URL,
        {"client_id": client_id, "scope": "adsread,adsedit" if write else "adsread", "duration": "temporary"},
        port=CALLBACK_PORT,
        path=CALLBACK_PATH,
    )
    grant = oauth.exchange_code(
        TOKEN_URL,
        {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri},
        platform="Reddit",
        auth=(client_id, client_secret),
        headers=headers(),
    )
    if write and not {"adsread", "adsedit"}.issubset(grant.scopes):
        raise oauth.SignInError("Reddit did not grant both adsread and adsedit. The existing connection was kept.")
    status = check_access(grant)
    if status["status"] != "connected":
        raise oauth.SignInError(status["message"])
    oauth.save_grant("reddit", grant)
    if write:
        status["message"] = "Reddit Ads read and write authorization saved."
    return status


def _get_resource(client: httpx.Client, path: str) -> dict[str, Any]:
    payload = _request(client, httpx.URL(f"{ADS_API}{path}")).get("data")
    if not isinstance(payload, dict):
        raise RedditAdsError("invalid_response", "Reddit did not return the expected resource.")
    return payload


def _fingerprint(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _copy_preview(
    client: httpx.Client, ad_account_id: str, source_ad_id: str, name: str,
) -> dict[str, Any]:
    source = _get_resource(client, f"/ads/{_resource_id(source_ad_id)}")
    if source.get("ad_account_id") != ad_account_id:
        raise RedditAdsError("account_mismatch", "The source ad belongs to a different Reddit account.")
    if source.get("shopping_creative") or source.get("products"):
        raise RedditAdsError("unsupported_ad", "Use a standard ad backed by a Reddit post.")
    if not name.strip() or name == source.get("name"):
        raise RedditAdsError("invalid_name", "Choose a distinct name for the paused copy.")

    post_id = source.get("post_id")
    if not isinstance(post_id, str) or not post_id.startswith("t3_"):
        raise RedditAdsError("unsupported_ad", "The source ad must reference a Reddit post.")
    post = _get_resource(client, f"/structured_posts/{_resource_id(post_id)}")
    group = _get_resource(client, f"/ad_groups/{_resource_id(source['ad_group_id'])}")
    campaign = _get_resource(client, f"/campaigns/{_resource_id(source['campaign_id'])}")
    if group.get("ad_account_id") != ad_account_id or campaign.get("ad_account_id") != ad_account_id:
        raise RedditAdsError("account_mismatch", "The ad group or campaign belongs to a different Reddit account.")
    if group.get("campaign_id") != campaign.get("id"):
        raise RedditAdsError("placement_mismatch", "The Reddit ad group's campaign changed.")

    creative = post.get("creative")
    targeting = group.get("targeting")
    if post.get("id") != post_id or not isinstance(creative, dict) or not isinstance(targeting, dict):
        raise RedditAdsError("invalid_response", "Reddit did not return the source creative and group targeting.")
    if creative.get("type") not in {"TEXT", "IMAGE", "VIDEO", "CAROUSEL", "FREE_FORM", "PROMOTED_POST"}:
        raise RedditAdsError("unsupported_ad", "Reddit did not return a supported standard post format.")
    if group.get("configured_status") not in {"ACTIVE", "PAUSED"} or campaign.get("configured_status") not in {"ACTIVE", "PAUSED"}:
        raise RedditAdsError("placement_unavailable", "This Reddit ad group or campaign cannot be reused.")

    # Reddit can return the same targeting selections in a different order.
    audience = {key: sorted(value, key=json.dumps) if isinstance(value, list) else value for key, value in targeting.items()}
    preview = {
        "source_ad_id": source_ad_id, "ad_account_id": ad_account_id,
        "post": {"id": post_id, "profile_id": post.get("profile_id"), "creative": creative},
        "group": {"id": group["id"], "name": group["name"], "targeting": audience},
        "campaign": {key: campaign.get(key) for key in ("id", "name", "objective", "goal_type", "goal_value")},
        "create": {
            "name": name, "ad_group_id": group["id"], "post_id": post_id,
            "configured_status": "PAUSED",
        },
    }
    for field in ("click_url", "click_url_query_parameters", "event_trackers"):
        if source.get(field):
            preview["create"][field] = source[field]
    return {"revision": _fingerprint(preview), **preview}


def preview_paused_copy(ad_account_id: str, source_ad_id: str, name: str) -> dict[str, Any]:
    """Preview a paused copy using the source ad's existing post, campaign, and group.

    Inspect the creative (including inline links in text posts) and the group's targeting.
    Use the revision with create_paused_copy after the advertiser authorizes the copy.
    """
    grant = oauth.load_grant("reddit", LOGIN_COMMAND)
    with _ads_client(grant) as client:
        proposal = _copy_preview(client, _resource_id(ad_account_id), source_ad_id, name)
    if managed_file():
        return drafts.save_reddit_copy(proposal)
    return proposal


def _verified_copy(client: httpx.Client, ad_id: str, preview: dict[str, Any]) -> dict[str, Any]:
    record = _get_resource(client, f"/ads/{_resource_id(ad_id)}")
    expected = {
        "ad_account_id": preview["ad_account_id"], "id": ad_id,
        "campaign_id": preview["campaign"]["id"], **preview["create"],
    }
    if any(record.get(key) != value for key, value in expected.items()):
        raise RedditAdsError("verification_failed", f"Reddit returned ad {ad_id} but it did not match the paused proposal.")
    return {**expected, "effective_status": record.get("effective_status"),
            "delivery_status": record.get("delivery_status"), "revision": preview["revision"]}


def create_paused_copy(
    ad_account_id: str, source_ad_id: str, name: str, revision: str,
) -> dict[str, Any]:
    """Create the authorized Reddit ad copy as PAUSED and read it back.

    Reuses the existing creative and placement. Supply the exact revision returned by
    preview_paused_copy. Reconcile a previous attempt by passing the same arguments.
    """
    grant = oauth.load_grant("reddit", WRITE_LOGIN_COMMAND)
    if "adsedit" not in grant.scopes:
        raise RedditAdsError("write_authorization_required", f"Run {WRITE_LOGIN_COMMAND} to authorize adsedit.")
    ad_account_id = _resource_id(ad_account_id)
    with _ads_client(grant) as client:
        preview = _copy_preview(client, ad_account_id, source_ad_id, name)
        if revision != preview["revision"]:
            raise RedditAdsError("preview_changed", "The Reddit creative or placement changed. Review it again before creating the copy.")

        # Reserve one attempt for this account and name before sending a write.
        # A NULL ID means the request might still be in flight or its outcome is unknown.
        key = _fingerprint({"account": ad_account_id, "name": name})
        matches = [ad for ad in list_ads(ad_account_id)["data"] if ad.get("name") == name]
        if len(matches) > 1:
            raise RedditAdsError("copy_name_in_use", "Multiple Reddit ads have this name. Inspect them before continuing.")
        matched = _verified_copy(client, matches[0]["id"], preview) if matches else None
        with drafts._database() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS reddit_ad_copies (
                    key TEXT PRIMARY KEY, revision TEXT NOT NULL, ad_id TEXT
                )
            """)
            existing = connection.execute(
                "SELECT revision, ad_id FROM reddit_ad_copies WHERE key = ?", (key,),
            ).fetchone()
            if existing and existing[0] != revision:
                raise RedditAdsError("copy_name_in_use", "This copy name was reserved for another preview. Verify the earlier attempt.")
            prior_id = (existing[1] if existing else None) or (matched["id"] if matched else None)
            if prior_id:
                connection.execute("INSERT OR REPLACE INTO reddit_ad_copies VALUES (?, ?, ?)", (key, revision, prior_id))
            elif existing:
                raise RedditAdsError("outcome_unknown", "The earlier Reddit write remains unconfirmed. No second create request was sent.")
            else:
                connection.execute("INSERT INTO reddit_ad_copies VALUES (?, ?, NULL)", (key, revision))
        if prior_id:
            return matched if matched and matched["id"] == prior_id else _verified_copy(client, prior_id, preview)

        try:
            response = _request(
                client, httpx.URL(f"{ADS_API}/ad_accounts/{ad_account_id}/ads"),
                preview["create"], mutation=True,
            )
        except RedditAdsError as error:
            if error.status in {"unauthorized", "access_denied", "rate_limited", "write_rejected"}:
                with drafts._database() as connection:
                    connection.execute("DELETE FROM reddit_ad_copies WHERE key = ? AND ad_id IS NULL", (key,))
            raise
        record = response.get("data")
        if not isinstance(record, dict) or not isinstance(record.get("id"), str):
            raise RedditAdsError("outcome_unknown", "Reddit did not return the new ad ID. Check for the ad before retrying.")
        with drafts._database() as connection:
            connection.execute("UPDATE reddit_ad_copies SET ad_id = ? WHERE key = ?", (record["id"], key))
        return _verified_copy(client, record["id"], preview)
