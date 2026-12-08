"""Read LinkedIn Ads and create an approved direct-sponsored image ad."""

from decimal import Decimal, InvalidOperation
from http.client import HTTPException, HTTPSConnection
from time import sleep, time
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx

from . import credential_context, drafts, linkedin, oauth, reporting

LOCATIONS = "urn:li:adTargetingFacet:locations"
LOCALES = "urn:li:adTargetingFacet:interfaceLocales"
GEO = {"CA": "urn:li:geo:101174742", "US": "urn:li:geo:103644278"}
FORMAT = "Single Image Ad"
AUDIENCE = {"locale": "en_US", "audience_expansion": False, "offsite_delivery": False}


class LinkedInAdsError(ValueError):
    """A LinkedIn Ads error safe to report to the MCP client."""


def _headers(grant):
    return {
        "Authorization": f"Bearer {grant.access_token}",
        "LinkedIn-Version": linkedin.API_VERSION,
        "X-Restli-Protocol-Version": "2.0.0",
    }


def _request(client, method, path, **kwargs):
    try:
        response = client.request(method, f"{linkedin.API}/{path}", **kwargs)
    except httpx.RequestError:
        if method == "GET":
            raise LinkedInAdsError("LinkedIn did not respond to the read request.") from None
        raise LinkedInAdsError("LinkedIn did not respond. Check the existing campaign before retrying.") from None
    credential_context.check_provider_access(response)
    if not response.is_success:
        try:
            problem = response.json()
            detail = problem.get("message", "")
            code = problem.get("code", "")
        except (ValueError, AttributeError):
            detail, code = "", ""
        raise LinkedInAdsError(f"LinkedIn {path} returned HTTP {response.status_code} {code}. {detail}")
    return response


def _find(client, path, query):
    headers = {"X-Restli-Method": "FINDER"}
    page_query = query
    while True:
        page = _request(client, "GET", f"{path}?{page_query}", headers=headers).json()
        yield from page["elements"]
        token = page.get("metadata", {}).get("nextPageToken")
        if not token:
            return
        page_query = f"{query}&pageToken={quote(token, safe='')}"


def _numeric_id(value: str) -> str:
    if not value.isascii() or not value.isdecimal():
        raise LinkedInAdsError("Use the numeric LinkedIn Ads account or campaign ID.")
    return value


def list_inventory(
    account_id: str | None = None,
    level: Literal["account", "campaign_group", "campaign", "ad"] = "account",
    campaign_id: str | None = None,
) -> dict[str, Any]:
    """List LinkedIn ad accounts, campaign groups, campaigns, or ads.

    Provide account_id for levels other than account. For ads, optionally
    filter by campaign_id. Inspect isServing, review and servingHoldReasons
    for ads and servingStatuses for campaigns. Inventory includes objects
    with no recent impressions.
    """
    grant = oauth.load_grant("linkedin", linkedin.LOGIN)
    with httpx.Client(headers=_headers(grant), timeout=30) as client:
        if level == "account":
            rows = list(_find(client, "adAccounts", "q=search"))
        else:
            root = f"adAccounts/{_numeric_id(account_id or '')}"
            if level == "ad":
                query = "q=criteria&fields=id,name,campaign,intendedStatus,isServing,review,servingHoldReasons,metadata"
                if campaign_id is not None:
                    urn = f"urn:li:sponsoredCampaign:{_numeric_id(campaign_id)}"
                    query += f"&campaigns=List({quote(urn, safe='')})"
                rows = list(_find(client, f"{root}/creatives", query))
            else:
                path = "adCampaignGroups" if level == "campaign_group" else "adCampaigns"
                rows = list(_find(client, f"{root}/{path}", "q=search"))
    return {"data": rows, "count": len(rows), "level": level, "account_id": account_id}


def get_performance(
    account_id: str, start_date: str, end_date: str, pivot: str = "CAMPAIGN",
    daily: bool = False, campaign_id: str | None = None, fields: list[str] | None = None,
) -> dict[str, Any]:
    """Report LinkedIn spend, impressions, clicks, CTR (%), eCPM, CPC and conversions.

    Use inclusive YYYY-MM-DD dates in UTC. Choose ACCOUNT, CAMPAIGN_GROUP,
    CAMPAIGN, CREATIVE or another documented LinkedIn Analytics Finder pivot.
    Pass fields to override the default selection, for example impressions,
    videoViews, or landingPageClicks. LinkedIn requires r_ads_reporting.
    Empty results may mean no activity or insufficient reporting access.
    """
    account = _numeric_id(account_id)
    start, end = reporting.date_range(start_date, end_date)
    grant = oauth.load_grant("linkedin", linkedin.LOGIN)
    if linkedin.REPORTING_SCOPE not in grant.scopes:
        raise LinkedInAdsError(f"Sign in to LinkedIn again with {linkedin.LOGIN} --reporting and approve reporting access.")

    selected = fields if fields is not None else [
        "costInLocalCurrency", "impressions", "clicks", "landingPageClicks", "externalWebsiteConversions",
    ]
    if fields is None and not pivot.startswith("MEMBER_"):
        selected.append("conversionValueInLocalCurrency")
    granularity = "DAILY" if daily else "ALL"
    projection = ",".join(quote(field, safe="") for field in dict.fromkeys(["dateRange", "pivotValues", *selected]))
    account_urn = quote(f"urn:li:sponsoredAccount:{account}", safe="")
    query = (
        f"q=analytics&pivot={quote(pivot, safe='')}&timeGranularity={granularity}"
        f"&dateRange=(start:(year:{start.year},month:{start.month},day:{start.day}),"
        f"end:(year:{end.year},month:{end.month},day:{end.day}))"
        f"&accounts=List({account_urn})&fields={projection}"
    )
    if campaign_id is not None:
        campaign_urn = quote(f"urn:li:sponsoredCampaign:{_numeric_id(campaign_id)}", safe="")
        query += f"&campaigns=List({campaign_urn})"
    with httpx.Client(headers=_headers(grant), timeout=30) as client:
        metadata = _request(client, "GET", f"adAccounts/{account}").json()
        rows = _request(client, "GET", f"adAnalytics?{query}",
                        headers={"X-Restli-Method": "FINDER"}).json()["elements"]
    for row in rows:
        row["performance"] = reporting.metrics(
            row.get("costInLocalCurrency"), row.get("impressions"), row.get("clicks"),
            row.get("externalWebsiteConversions"), row.get("conversionValueInLocalCurrency"),
        )
    result = {"data": rows, "count": len(rows), "currency": metadata["currency"], "pivot": pivot,
              "start_date": str(start), "end_date": str(end), "time_zone": "UTC"}
    if len(rows) >= 15_000:
        result["warning"] = "The result reached LinkedIn's 15,000-row limit. Narrow the dates or filter by campaign."
    elif not rows:
        result["warning"] = "LinkedIn returned no rows. Check activity and reporting access before assuming zero spend."
    return result


def _budget(value, currency):
    try:
        account_currency, per_day = (value or "").split()
        amount = Decimal(per_day.removesuffix("/day"))
        if account_currency != currency or not per_day.endswith("/day") or not amount.is_finite() or amount <= 0:
            raise ValueError
    except (ValueError, InvalidOperation):
        raise LinkedInAdsError("Approve an explicit daily budget in the account currency.") from None
    return {"amount": str(amount), "currencyCode": currency}


def _create_campaign(client, path, fields):
    response = _request(client, "POST", path, json=fields)
    identifier = response.headers.get("x-restli-id")
    if not identifier or not identifier.isdecimal():
        raise LinkedInAdsError("LinkedIn did not return the campaign ID. Search for the campaign before retrying.")
    return _request(client, "GET", f"{path}/{identifier}").json()


def _library_image(client, name, account, owner):
    params = {"q": "associatedAccount", "associatedAccount": account, "start": 0, "count": 100}
    owners = {owner, owner.replace("urn:li:organization:", "urn:li:company:")}
    matches = []
    while True:
        page = _request(client, "GET", "images", params=params, headers={"X-Restli-Method": "FINDER"}).json()
        for image in page["elements"]:
            metadata = image.get("mediaLibraryMetadata", {})
            if (
                image.get("owner") in owners
                and metadata.get("associatedAccount") == account
                and metadata.get("assetName") == name
                and metadata.get("mediaLibraryStatus") == "ACTIVE"
            ):
                matches.append(image)
        if not any(link.get("rel") == "next" for link in page.get("paging", {}).get("links", [])):
            break
        params["start"] += params["count"]
    if len(matches) > 1:
        raise LinkedInAdsError("Multiple LinkedIn media assets match this approved preview.")
    return matches[0] if matches else None


def _upload_image(client, draft_id, image_id, name, account, owner):
    # Direct Sponsored Content requires its image and author to use the same Page.
    name = f"{name} Image {image_id[:12]}"
    existing = _library_image(client, name, account, owner)
    if existing:
        if existing["status"] == "AVAILABLE":
            return existing["id"]
        raise LinkedInAdsError(f"LinkedIn media library image status is {existing['status']}.")

    image_format, data = drafts.preview_image(draft_id, image_id)
    response = _request(client, "POST", "images", params={"action": "initializeUpload"}, json={
        "initializeUploadRequest": {
            "owner": owner, "mediaLibraryMetadata": {"associatedAccount": account, "assetName": name},
        },
    }).json()["value"]
    image = response["image"]
    upload = urlsplit(response["uploadUrl"])
    if upload.scheme != "https" or upload.netloc != "www.linkedin.com" or not upload.path.startswith("/dms-uploads/"):
        raise LinkedInAdsError("LinkedIn returned an unexpected image upload location.")
    connection = HTTPSConnection(upload.hostname, timeout=30)
    try:
        connection.request("PUT", f"{upload.path}?{upload.query}", body=data, headers={
            "Content-Type": f"image/{image_format}",
            "Authorization": client.headers["Authorization"],
        })
        status = connection.getresponse().status
    except (OSError, HTTPException):
        raise LinkedInAdsError("LinkedIn did not complete the image upload. Check the campaign before retrying.") from None
    finally:
        connection.close()
    if not 200 <= status < 300:
        raise LinkedInAdsError(f"LinkedIn image upload returned HTTP {status}.")
    for _ in range(6):
        stored = _library_image(client, name, account, owner)
        if stored and stored["id"] == image and stored["status"] == "AVAILABLE":
            return image
        sleep(1)
    raise LinkedInAdsError("LinkedIn has not finished preparing the image. Retry this approved preview to check it.")


def _creative_fields(name, campaign, variant, owner, account, image):
    return {"creative": {
        "name": name,
        "campaign": campaign,
        "intendedStatus": "ACTIVE",
        "inlineContent": {"post": {
            "adContext": {"dscAdAccount": account, "dscStatus": "ACTIVE"},
            "author": owner,
            "commentary": variant["description"],
            "visibility": "PUBLIC",
            "distribution": {"feedDistribution": "NONE", "targetEntities": [], "thirdPartyDistributionChannels": []},
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": True,
            "contentCallToActionLabel": "LEARN_MORE",
            "contentLandingPage": variant["destination_url"],
            "content": {"media": {"title": variant["headline"], "id": image}},
        }},
    }}


def _targeting_clauses(targeting):
    return sorted(
        tuple(sorted((facet, tuple(sorted(values))) for facet, values in clause["or"].items()))
        for clause in targeting["include"]["and"]
    )


def _verify_campaign(campaign, fields):
    required = ("account", "campaignGroup", "associatedEntity", "type", "format", "objectiveType",
                "status", "audienceExpansionEnabled", "offsiteDeliveryEnabled")
    expected_budget = fields["dailyBudget"]
    budget = campaign.get("dailyBudget", {})
    if (
        any(campaign.get(key) != fields[key] for key in required)
        or campaign["targetingCriteria"].get("exclude")
        or _targeting_clauses(campaign["targetingCriteria"]) != _targeting_clauses(fields["targetingCriteria"])
        or budget.get("currencyCode") != expected_budget["currencyCode"]
        or Decimal(budget.get("amount", "0")) != Decimal(expected_budget["amount"])
    ):
        raise LinkedInAdsError("The saved LinkedIn campaign did not match the approved campaign. Review it before retrying.")


def _verify_ad(client, path, creative_id, campaign, variant):
    path = f"{path}/{quote(creative_id, safe='')}"
    read_path = f"{path}?fields=id,campaign,intendedStatus,isServing,review,metadata,servingHoldReasons"
    creative = _request(client, "GET", read_path).json()
    if creative.get("isServing") is not False or creative.get("campaign") != campaign:
        raise LinkedInAdsError(f"LinkedIn returned creative {creative_id}, but its delivery state could not be verified.")
    status = creative.get("intendedStatus")
    review = (creative.get("review") or {}).get("status")
    if status == "ACTIVE" and review == "APPROVED":
        _request(
            client, "POST", path, headers={"X-Restli-Method": "PARTIAL_UPDATE"},
            json={"patch": {"$set": {"intendedStatus": "PAUSED"}}},
        )
        creative = _request(client, "GET", read_path).json()
        status = creative.get("intendedStatus")
        if status != "PAUSED" or creative.get("isServing") is not False:
            raise LinkedInAdsError(f"LinkedIn returned creative {creative_id}, but the pause has not been verified.")
    metadata = creative.get("metadata", {})
    if metadata.get("landingPage") != variant["destination_url"]:
        raise LinkedInAdsError(f"LinkedIn API metadata for creative {creative_id} did not confirm the destination.")
    return {
        "ad": creative_id, "campaign": campaign, "ad_status": status, "campaign_status": "PAUSED",
        "review_status": review, "serving_hold_reasons": creative.get("servingHoldReasons", []),
        "is_serving": False, "countries": variant["countries"], "budget": variant["placement"]["budget"],
        "destination_url": variant["destination_url"],
    }


def create_paused_ad(draft_id: str, revision: str, submit_for_review: bool = False) -> dict:
    """Create a paused LinkedIn Single Image Ad from the approved preview.

    Use a new Sponsored Content campaign in an existing Campaign Group. Set a
    daily budget such as CAD 10/day, English locale, and disable audience
    expansion and offsite delivery. This implementation accepts US and Canada
    and uses the approved image, headline, body, and destination URL. The image
    post is direct-sponsored content with no organic feed distribution.
    LinkedIn first needs review. Set submit_for_review only if the advertiser
    explicitly approves the creative's ACTIVE review status under a PAUSED
    campaign. The campaign prevents delivery. Call again with the same
    approved revision to verify the state and pause the creative once its
    review is approved.
    """
    draft = drafts.get_preview(draft_id)
    if draft["revision"] != revision or "linkedin" not in draft["approved_platforms"]:
        raise LinkedInAdsError("Approve this exact LinkedIn preview before creating the ad.")
    variant = draft["preview"]["platforms"]["linkedin"]
    placement = variant["placement"]
    account_id = variant["account_id"]
    group_id = placement["group_id"] or ""
    if (
        placement["action"] != "new_campaign" or variant["format"] != FORMAT
        or variant["audience"] != AUDIENCE or variant["delivery_state"] != "paused"
        or len(variant["image_ids"]) != 1 or not set(variant["countries"]).issubset(GEO)
        or not account_id.isascii() or not account_id.isdecimal()
        or not group_id.isascii() or not group_id.isdecimal()
    ):
        raise LinkedInAdsError("The approved LinkedIn proposal must specify one image, US or Canada, and a new campaign in an existing group.")

    grant = oauth.load_grant("linkedin", "campaign-mcp login --provider linkedin --write")
    if "rw_ads" not in grant.scopes:
        raise LinkedInAdsError("Authorize the LinkedIn Ads rw_ads scope before creating an ad.")
    name = f"{placement['campaign_name']} [{draft_id[:12]}]"
    root = f"adAccounts/{account_id}"
    path = f"{root}/adCampaigns"
    creatives = f"{root}/creatives"

    with httpx.Client(headers=_headers(grant), timeout=30) as client:
        account = _request(client, "GET", root).json()
        group = _request(client, "GET", f"{root}/adCampaignGroups/{group_id}").json()
        account_urn = f"urn:li:sponsoredAccount:{account_id}"
        owner = account.get("reference", "")
        if str(account["id"]) != account_id or group.get("account") != account_urn or not owner.startswith("urn:li:organization:"):
            raise LinkedInAdsError("LinkedIn did not verify the selected account, organization and campaign group.")
        fields = {
            "account": account_urn, "associatedEntity": owner,
            "campaignGroup": f"urn:li:sponsoredCampaignGroup:{group_id}",
            "name": name, "status": "PAUSED", "type": "SPONSORED_UPDATES", "format": "STANDARD_UPDATE",
            "objectiveType": "WEBSITE_VISIT", "optimizationTargetType": "MAX_CLICK", "costType": "CPM",
            "politicalIntent": "NOT_DECLARED",
            "locale": {"country": "US", "language": "en"}, "creativeSelection": "OPTIMIZED",
            "audienceExpansionEnabled": False, "offsiteDeliveryEnabled": False,
            "dailyBudget": _budget(placement["budget"], account["currency"]),
            "runSchedule": {"start": max(int(time() * 1000), group["runSchedule"]["start"])},
            "targetingCriteria": {"include": {"and": [
                {"or": {LOCALES: ["urn:li:locale:en_US"]}},
                {"or": {LOCATIONS: [GEO[code] for code in variant["countries"]]}},
            ]}},
        }
        existing = [
            row for row in _find(client, path, "q=search")
            if row.get("name") == name
        ]
        if len(existing) > 1:
            raise LinkedInAdsError("Multiple LinkedIn campaigns match this approved preview. Inspect them before retrying.")
        campaign = existing[0] if existing else _create_campaign(client, path, fields)
        _verify_campaign(campaign, fields)
        campaign_urn = f"urn:li:sponsoredCampaign:{campaign['id']}"
        creative_query = f"q=criteria&campaigns=List({quote(campaign_urn, safe='')})"
        matching = [
            item for item in _find(client, creatives, creative_query)
            if item.get("name") == name
        ]
        if len(matching) > 1:
            raise LinkedInAdsError("Multiple LinkedIn creatives match this approved preview. Inspect them before retrying.")
        if matching:
            return _verify_ad(client, creatives, matching[0]["id"], campaign_urn, variant)
        if not submit_for_review:
            raise LinkedInAdsError("LinkedIn requires review before pausing a new creative. Obtain explicit approval to submit it under the paused campaign.")
        if "w_organization_social" not in grant.scopes:
            raise LinkedInAdsError("Authorize the LinkedIn Page write scope to upload the Page-owned image.")
        image = _upload_image(client, draft_id, variant["image_ids"][0], name, account_urn, owner)
        if drafts.get_preview(draft_id)["revision"] != revision:
            raise LinkedInAdsError("The preview changed during setup. Review it before creating the ad.")
        _verify_campaign(_request(client, "GET", f"{path}/{campaign['id']}").json(), fields)
        response = _request(client, "POST", creatives, params={"action": "createInline"},
                            json=_creative_fields(name, campaign_urn, variant, owner, account_urn, image))
        creative_id = response.headers.get("x-restli-id")
        if not creative_id:
            created = [item for item in _find(client, creatives, creative_query) if item.get("name") == name]
            if len(created) != 1:
                raise LinkedInAdsError(f"LinkedIn did not return a unique creative for {campaign_urn}. Check before retrying.")
            creative_id = created[0]["id"]
        if not creative_id.startswith("urn:li:sponsoredCreative:"):
            raise LinkedInAdsError(f"LinkedIn returned an invalid creative ID for {campaign_urn}.")
        return _verify_ad(client, creatives, creative_id, campaign_urn, variant)
