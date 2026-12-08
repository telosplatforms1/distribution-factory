"""Google Ads reporting and paused creation from an approved preview."""

import base64
import os
import shlex
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

import httpx

from . import credential_context, drafts, oauth, reporting

API = "https://googleads.googleapis.com/v26"
SCOPE = "https://www.googleapis.com/auth/adwords"
DISPLAY = "Responsive Display"
AUDIENCE = {"location_mode": "presence", "optimized_targeting": False}
HOSTED_REPORT_RESOURCES = {
    "customer", "campaign", "ad_group", "ad_group_ad", "ad_group_criterion", "campaign_criterion",
    "search_term_view", "asset", "asset_group", "asset_group_asset", "ad_group_ad_asset_view",
    "campaign_asset", "ad_group_asset", "detail_placement_view", "group_placement_view",
    "geographic_view", "user_location_view", "keyword_view", "conversion_action",
    "shopping_performance_view", "campaign_budget",
}


class GoogleAdsError(ValueError):
    """A Google Ads API error safe to report in MCP."""


def _headers() -> dict[str, str]:
    provided = credential_context.request_grant("google")
    if provided is not None:
        headers = {"Authorization": f"Bearer {provided.access_token}"}
        if developer_token := os.environ.get("GOOGLE_ADS_DEVELOPER_TOKEN"):
            headers["developer-token"] = developer_token
        return headers
    if oauth.sign_in_broker() is not None:
        grant = oauth.load_grant("google", "connect_ad_accounts")
        return {"Authorization": f"Bearer {grant.access_token}"}
    try:
        import google.auth
        from google.auth.exceptions import GoogleAuthError
        from google.auth.transport.requests import Request
    except ImportError:
        raise GoogleAdsError("Install Campaign MCP with the google extra to connect Google Ads.") from None

    try:
        credentials, _ = google.auth.default(scopes=[SCOPE])
        credentials.refresh(Request())
    except GoogleAuthError:
        raise GoogleAdsError("Google Ads credentials are unavailable. Set up Application Default Credentials with the Google Ads scope.") from None
    headers = {}
    credentials.apply(headers)
    return headers


def _check_headers(headers: dict[str, str]) -> dict[str, Any]:
    try:
        response = httpx.get(f"{API}/customers:listAccessibleCustomers", headers=headers, timeout=10)
    except httpx.RequestError:
        return {"status": "unavailable", "message": "Could not reach Google Ads."}
    credential_context.check_provider_access(response)
    if not response.is_success:
        return {"status": "access_denied", "message": f"Google Ads returned HTTP {response.status_code}."}
    try:
        accounts = response.json().get("resourceNames", [])
        if not isinstance(accounts, list):
            raise ValueError
    except (AttributeError, ValueError):
        return {"status": "api_error", "message": "Google Ads returned an unexpected account response."}
    return {
        "status": "connected" if accounts else "no_ad_accounts",
        "message": "Google Ads accepted the connection.",
        "accounts": accounts,
    }


def check_access(grant: oauth.Grant) -> dict[str, Any]:
    return _check_headers({"Authorization": f"Bearer {grant.access_token}"})


def connection_status() -> dict[str, Any]:
    try:
        headers = _headers()
    except oauth.GrantUnavailable as error:
        return {"status": error.status, "message": str(error)}
    except GoogleAdsError as error:
        return {"status": "signed_out", "message": str(error)}
    return _check_headers(headers)


def _request(client: httpx.Client, path: str, payload: dict) -> dict:
    try:
        response = client.post(f"{API}/{path}", json=payload)
    except httpx.RequestError:
        if path.endswith(":mutate"):
            raise GoogleAdsError("Google Ads did not respond. Check the campaign before retrying any creation.") from None
        raise GoogleAdsError("Google Ads did not respond to the read request.") from None

    credential_context.check_provider_access(response)
    if not response.is_success:
        request_id = response.headers.get("request-id", "unavailable")
        try:
            body = response.json()["error"]
            details = [
                f"{error.get('errorCode', {})}: {error.get('message', '')}"
                for detail in body.get("details", [])
                for error in detail.get("errors", [])
            ]
            reason = "; ".join(details) or body.get("message", "")
        except (KeyError, TypeError, ValueError):
            reason = "No structured error returned."
        raise GoogleAdsError(f"Google Ads HTTP {response.status_code} ({request_id}). {reason}")
    return response.json()


def _query(client: httpx.Client, customer: str, query: str) -> list[dict]:
    path = f"customers/{customer}/googleAds:search"
    rows = []
    request = {"query": query}
    while True:
        response = _request(client, path, request)
        rows.extend(response.get("results", []))
        next_page = response.get("nextPageToken")
        if not next_page:
            return rows
        request["pageToken"] = next_page


def _customer_id(customer_id: str) -> str:
    customer = customer_id.removeprefix("customers/").replace("-", "")
    if len(customer) != 10 or not customer.isascii() or not customer.isdigit():
        raise GoogleAdsError("Use the 10-digit Google Ads customer ID.")
    return customer


def search(customer_id: str, query: str, page_token: str | None = None) -> dict[str, Any]:
    """Run a read-only Google Ads Query Language query, one page per call.

    Query campaign, ad_group or ad_group_ad without metrics to list inventory,
    including paused or zero-activity ads. Select status, primary_status and
    primary_status_reasons where available. Use ad_group_ad.policy_summary for
    review. GAQL also supports search terms, assets, placements, devices and
    conversion data with resource-specific fields. Use LIMIT for small samples.
    Returns native units, such
    as cost_micros. Continue with nextPageToken until it is absent.
    Hosted clients can query campaign inventory and reporting resources.
    """
    if credential_context.uses_reporting_grants():
        try:
            tokens = shlex.split(query.lower())
            resource = tokens[tokens.index("from") + 1] if tokens and tokens[0] == "select" else ""
        except (ValueError, IndexError):
            resource = ""
        if resource not in HOSTED_REPORT_RESOURCES:
            raise credential_context.ReportingAccessDenied("Use a Google Ads campaign inventory or reporting resource.")
    customer = _customer_id(customer_id)
    payload = {"query": query}
    if page_token:
        payload["pageToken"] = page_token
    with httpx.Client(headers=_headers(), timeout=60) as client:
        return _request(client, f"customers/{customer}/googleAds:search", payload)


def get_performance(
    customer_id: str, start_date: str, end_date: str,
    level: Literal["account", "campaign", "ad_group", "ad"] = "campaign",
    daily: bool = False,
) -> dict[str, Any]:
    """Report Google Ads spend, impressions, clicks, CTR (%), eCPM, CPC,
    conversions, conversion value, CPA and ROAS. Use inclusive YYYY-MM-DD
    dates in the account's time zone. Money is in the account currency.
    Use google_ads_search for platform-specific fields, segments or filters.
    """
    customer = _customer_id(customer_id)
    start, end = reporting.date_range(start_date, end_date)
    resource, dimensions = {
        "account": ("customer", "customer.id, customer.descriptive_name"),
        "campaign": ("campaign", "campaign.id, campaign.name"),
        "ad_group": ("ad_group", "campaign.id, ad_group.id, ad_group.name"),
        "ad": ("ad_group_ad", "campaign.id, ad_group.id, ad_group_ad.ad.id, ad_group_ad.resource_name"),
    }[level]
    segment = ", segments.date" if daily else ""
    query = (
        f"SELECT {dimensions}, customer.currency_code, customer.time_zone{segment}, "
        "metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions, "
        f"metrics.conversions_value FROM {resource} WHERE segments.date BETWEEN '{start}' AND '{end}'"
    )
    with httpx.Client(headers=_headers(), timeout=60) as client:
        rows = _query(client, customer, query)
    for row in rows:
        raw = row.get("metrics", {})
        micros = raw.get("costMicros")
        row["performance"] = reporting.metrics(
            Decimal(micros) / 1_000_000 if micros is not None else None,
            raw.get("impressions"), raw.get("clicks"), raw.get("conversions"), raw.get("conversionsValue"),
        )
    return {"data": rows, "count": len(rows), "start_date": str(start), "end_date": str(end), "level": level}


def _quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _create(resource: str, fields: dict) -> dict:
    return {f"{resource}Operation": {"create": fields}}


def _budget(placement: dict, account_currency: str) -> str:
    try:
        currency, daily = (placement["budget"] or "").split()
        amount = Decimal(daily.removesuffix("/day")) * 1_000_000
        if (
            currency != account_currency or not daily.endswith("/day")
            or not amount.is_finite() or not 0 < amount < 2**63
            or amount != amount.to_integral_value()
        ):
            raise ValueError
    except (ValueError, InvalidOperation):
        raise GoogleAdsError(f"Set an explicit daily budget for review in the account currency, for example {account_currency} 10/day.") from None
    return str(int(amount))


def _locations(client: httpx.Client, customer: str, countries: list[str]) -> dict[str, str]:
    codes = ", ".join(map(_quote, countries))
    rows = _query(client, customer,
        "SELECT geo_target_constant.resource_name, geo_target_constant.country_code "
        "FROM geo_target_constant WHERE geo_target_constant.target_type = 'Country' "
        f"AND geo_target_constant.status = 'ENABLED' AND geo_target_constant.country_code IN ({codes})")
    locations = {
        row["geoTargetConstant"]["countryCode"]: row["geoTargetConstant"]["resourceName"] for row in rows
    }
    if set(locations) != set(countries) or len(rows) != len(countries):
        raise GoogleAdsError("Google Ads could not resolve the exact approved countries.")
    return locations


def _operations(draft_id: str, variant: dict, locations: dict, amount: str, name: str) -> list[dict]:
    customer = f"customers/{variant['account_id'].replace('-', '')}"
    budget = f"{customer}/campaignBudgets/-1"
    campaign = f"{customer}/campaigns/-2"
    group = f"{customer}/adGroups/-3"
    placement = variant["placement"]
    operations = [
        _create("campaignBudget", {
            "resourceName": budget, "name": name, "amountMicros": amount, "explicitlyShared": False,
        }),
        _create("campaign", {
            "resourceName": campaign, "name": name, "status": "PAUSED", "advertisingChannelType": "DISPLAY",
            "campaignBudget": budget, "targetSpend": {},
            "containsEuPoliticalAdvertising": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
            "geoTargetTypeSetting": {"positiveGeoTargetType": "PRESENCE"},
        }),
        _create("adGroup", {
            "resourceName": group, "name": placement["group_name"], "status": "PAUSED", "campaign": campaign,
            "type": "DISPLAY_STANDARD", "optimizedTargetingEnabled": False,
        }),
        *(_create("campaignCriterion", {"campaign": campaign, "status": "ENABLED",
                                       "location": {"geoTargetConstant": location}})
          for location in locations.values()),
    ]

    creative = variant["extra_creative"]
    try:
        display = {
            "businessName": creative["business_name"],
            "headlines": [{"text": variant["headline"]}],
            "longHeadline": {"text": creative["long_headline"]},
            "descriptions": [{"text": variant["description"]}],
            "controlSpec": {"enableAssetEnhancements": False, "enableAutogenVideo": False},
        }
        images = {"marketingImages": creative["landscape_image_id"], "squareMarketingImages": creative["square_image_id"]}
    except KeyError:
        raise GoogleAdsError("Review the Display creative with a business name, long headline, landscape image and square image.") from None
    for temporary_id, (field, image_id) in enumerate(images.items(), 4):
        if image_id not in variant["image_ids"]:
            raise GoogleAdsError("Include both Display images in the Google preview.")
        mime, data = drafts.preview_image(draft_id, image_id)
        asset = f"{customer}/assets/-{temporary_id}"
        operations.append(_create("asset", {
            "resourceName": asset, "type": "IMAGE", "name": f"Display image {image_id[:12]}",
            "imageAsset": {"data": base64.b64encode(data).decode("ascii"), "mimeType": f"IMAGE_{mime.upper()}"},
        }))
        display[field] = [{"asset": asset}]

    operations.append(_create("adGroupAd", {
        "adGroup": group, "status": "PAUSED",
        "ad": {"finalUrls": [variant["destination_url"]], "responsiveDisplayAd": display},
    }))
    return operations


def _verify(client: httpx.Client, customer: str, name: str, variant: dict, locations: dict, amount: str) -> dict | None:
    campaigns = _query(client, customer,
        "SELECT campaign.resource_name, campaign.status, campaign.advertising_channel_type, "
        "campaign.geo_target_type_setting.positive_geo_target_type, campaign_budget.amount_micros "
        f"FROM campaign WHERE campaign.name = {_quote(name)} AND campaign.status != 'REMOVED'")
    if not campaigns:
        return None
    if len(campaigns) != 1:
        raise GoogleAdsError("Google returned multiple matching campaigns. Review them before retrying.")
    row = campaigns[0]
    campaign = row["campaign"]
    resource = campaign["resourceName"]
    criteria = _query(client, customer,
        "SELECT campaign_criterion.status, campaign_criterion.negative, campaign_criterion.location.geo_target_constant "
        f"FROM campaign_criterion WHERE campaign_criterion.campaign = {_quote(resource)} "
        "AND campaign_criterion.status != 'REMOVED' AND campaign_criterion.type IN ('LOCATION', 'PROXIMITY', 'LOCATION_GROUP')")
    countries = {
        item["campaignCriterion"].get("location", {}).get("geoTargetConstant")
        for item in criteria if item["campaignCriterion"]["status"] == "ENABLED"
        and not item["campaignCriterion"].get("negative")
    }
    ads = _query(client, customer,
        "SELECT ad_group.name, ad_group.status, ad_group.optimized_targeting_enabled, ad_group_ad.resource_name, "
        "ad_group_ad.status, ad_group_ad.ad.type, ad_group_ad.ad.final_urls, "
        "ad_group_ad.ad.responsive_display_ad.headlines, ad_group_ad.ad.responsive_display_ad.long_headline, "
        "ad_group_ad.ad.responsive_display_ad.descriptions "
        f"FROM ad_group_ad WHERE campaign.resource_name = {_quote(resource)} AND ad_group_ad.status != 'REMOVED'")
    if len(ads) != 1:
        raise GoogleAdsError(f"The campaign {resource} exists. Google did not return exactly one ad to verify.")
    group, ad = ads[0]["adGroup"], ads[0]["adGroupAd"]
    creative = ad["ad"].get("responsiveDisplayAd", {})
    if (
        campaign["status"] != "PAUSED" or campaign["advertisingChannelType"] != "DISPLAY"
        or campaign["geoTargetTypeSetting"]["positiveGeoTargetType"] != "PRESENCE"
        or countries != set(locations.values()) or len(criteria) != len(locations)
        or row["campaignBudget"]["amountMicros"] != amount
        or group["name"] != variant["placement"]["group_name"] or group["status"] != "PAUSED"
        or group.get("optimizedTargetingEnabled", False) or ad["status"] != "PAUSED"
        or ad["ad"]["type"] != "RESPONSIVE_DISPLAY_AD"
        or ad["ad"]["finalUrls"] != [variant["destination_url"]]
        or [item.get("text") for item in creative.get("headlines", [])] != [variant["headline"]]
        or creative.get("longHeadline", {}).get("text") != variant["extra_creative"]["long_headline"]
        or [item.get("text") for item in creative.get("descriptions", [])] != [variant["description"]]
    ):
        raise GoogleAdsError(f"Readback for {resource} did not match the approved paused ad. Review it before retrying.")
    return {
        "campaign": resource, "ad": ad["resourceName"], "campaign_status": campaign["status"],
        "ad_group_status": group["status"], "ad_status": ad["status"], "countries": sorted(locations),
        "location_mode": "presence", "destination_url": variant["destination_url"],
    }


def create_paused_ad(draft_id: str, revision: str, validate_only: bool = True) -> dict[str, Any]:
    """Validate or create a paused Google Responsive Display ad from a saved preview.

    Supply a new campaign and ad group, a daily budget such as "CAD 10/day",
    presence-only countries, and optimized targeting disabled. Set the creative's
    business_name, long_headline, landscape_image_id and square_image_id.
    Keep validate_only true to check the proposal with Google without writing.
    To create, approve the exact Google revision first and set validate_only false.
    Repeating creation for the same approved preview checks the existing campaign.
    """
    draft = drafts.get_preview(draft_id)
    variant = draft["preview"]["platforms"].get("google")
    if revision != draft["revision"] or variant is None:
        raise GoogleAdsError("Use the current preview revision with a Google proposal.")
    if not validate_only and "google" not in draft["approved_platforms"]:
        raise GoogleAdsError("Approve this exact Google preview before creating the paused ad.")
    placement = variant["placement"]
    if variant["format"] != DISPLAY or placement["action"] != "new_campaign" or not placement["group_name"]:
        raise GoogleAdsError("This tool accepts a Responsive Display proposal with a new campaign and ad group.")
    if variant["audience"] != AUDIENCE:
        raise GoogleAdsError("The Google preview must specify presence and disable optimized targeting.")
    customer = _customer_id(variant["account_id"])

    name = f"{placement['campaign_name']} [{draft_id[:12]}]"
    with httpx.Client(headers=_headers(), timeout=60) as client:
        accounts = _query(client, customer,
            "SELECT customer.id, customer.descriptive_name, customer.currency_code FROM customer")
        if len(accounts) != 1 or accounts[0]["customer"]["id"] != customer:
            raise GoogleAdsError("Google did not verify the proposed customer ID.")
        amount = _budget(placement, accounts[0]["customer"]["currencyCode"])
        locations = _locations(client, customer, variant["countries"])
        existing = _verify(client, customer, name, variant, locations, amount)
        if existing:
            return existing
        operations = _operations(draft_id, variant, locations, amount, name)
        request = {"mutateOperations": operations, "partialFailure": False, "validateOnly": True}
        _request(client, f"customers/{customer}/googleAds:mutate", request)
        if validate_only:
            return {"validated": True, "campaign_name": name, "countries": sorted(locations)}
        if drafts.get_preview(draft_id)["revision"] != revision:
            raise GoogleAdsError("The preview changed after validation. Review it before creating.")
        response = _request(client, f"customers/{customer}/googleAds:mutate", {**request, "validateOnly": False})
        existing = _verify(client, customer, name, variant, locations, amount)
        if existing:
            return existing
        ad = response["mutateOperationResponses"][-1]["adGroupAdResult"]["resourceName"]
        raise GoogleAdsError(f"Google returned {ad}. Campaign readback is pending. Retry the same preview to verify.")
