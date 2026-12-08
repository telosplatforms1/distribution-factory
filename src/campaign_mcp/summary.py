"""Account-level delivery rollups across the connected ad platforms."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from contextvars import copy_context
from decimal import Decimal, DecimalException
from typing import Any, Literal

from . import (apple_ads, credential_context, google, linkedin_ads, meta_ads, microsoft_ads, oauth, providers,
               reddit, reporting, tiktok_ads, x_ads)

ReportingProvider = Literal["reddit", "linkedin", "google", "meta", "tiktok", "x", "microsoft", "apple"]


class SummarySourceError(ValueError):
    """The provider could not supply data for a complete rollup."""


def _reddit_accounts():
    accounts = {}
    for business in reddit.list_businesses()["data"]:
        for account in reddit.list_ad_accounts(business["id"])["data"]:
            accounts[account["id"]] = account
    return accounts


def _reddit_report(account, start, end):
    report = reddit.get_performance(
        account["id"], f"{start}T00:00:00Z", f"{end + timedelta(days=1)}T00:00:00Z",
        fields=["SPEND", "IMPRESSIONS", "CLICKS"],
    )
    return account["currency"], _sum(
        (Decimal(str(row["spend"])) / 1_000_000, int(row["impressions"]), int(row["clicks"]))
        for row in report["data"]
    )


def _google_accounts():
    connection = google.connection_status()
    if connection["status"] not in {"connected", "no_ad_accounts"}:
        raise oauth.GrantUnavailable(connection["status"], connection["message"])
    return {account.removeprefix("customers/"): account for account in connection["accounts"]}


def _google_report(account, start, end):
    # A metadata read identifies manager accounts and gives currency even if there is no activity.
    metadata = google.search(account, "SELECT customer.currency_code, customer.manager FROM customer")["results"][0]["customer"]
    if metadata.get("manager"):
        raise SummarySourceError("This is a Google Ads manager account. The summary covers directly accessible advertiser accounts.")
    report = google.get_performance(account, str(start), str(end), level="account")
    return metadata["currencyCode"], _sum(
        (Decimal(str(row["metrics"]["costMicros"])) / 1_000_000,
         int(row["metrics"]["impressions"]), int(row["metrics"]["clicks"]))
        for row in report["data"]
    )


def _linkedin_accounts():
    return {str(account["id"]): str(account["id"]) for account in linkedin_ads.list_inventory()["data"]}


def _linkedin_report(account, start, end):
    report = linkedin_ads.get_performance(
        account, str(start), str(end), pivot="ACCOUNT", fields=["costInLocalCurrency", "impressions", "clicks"],
    )
    if report.get("warning"):
        raise SummarySourceError(report["warning"])
    return report["currency"], _sum(
        (Decimal(str(row["costInLocalCurrency"])), int(row["impressions"]), int(row["clicks"]))
        for row in report["data"]
    )


def _sum(rows):
    spend, impressions, clicks = Decimal(0), 0, 0
    for cost, views, visits in rows:
        spend += cost
        impressions += views
        clicks += visits
    return spend, impressions, clicks


def _module_report(module):
    def report(account, start, end):
        currency, rows = module.summary_totals(account, start, end)
        return currency, _sum(rows)
    return report


SOURCE_ERRORS = (credential_context.ReportingAccessDenied, oauth.SignInError, reddit.RedditAdsError, google.GoogleAdsError,
                 linkedin_ads.LinkedInAdsError, providers.ProviderError, SummarySourceError)


def _collect(discover, report, start, end):
    totals = defaultdict(list)
    issues = []
    reported = 0
    try:
        accounts = discover()
    except SOURCE_ERRORS as error:
        return totals, reported, [{"status": getattr(error, "status", "unavailable"), "message": str(error)}]
    except (KeyError, IndexError, TypeError, ValueError):
        return totals, reported, [{"status": "invalid_response", "message": "The platform returned unexpected account data."}]

    for account_id, account in accounts.items():
        try:
            currency, values = report(account, start, end)
            if not isinstance(currency, str) or len(currency) != 3 or not currency.isascii() or not currency.isalpha():
                raise SummarySourceError("The platform did not return an account currency.")
            if not values[0].is_finite():
                raise SummarySourceError("The platform returned an invalid spend value.")
        except SOURCE_ERRORS as error:
            issues.append({"account_id": account_id, "status": getattr(error, "status", "unavailable"), "message": str(error)})
        except (KeyError, IndexError, TypeError, ValueError, DecimalException):
            issues.append({"account_id": account_id, "status": "invalid_response", "message": "The platform returned incomplete or invalid delivery metrics."})
        else:
            totals[currency.upper()].append(values)
            reported += 1
    return totals, reported, issues


def _rollup(totals):
    by_currency = {currency: reporting.delivery_metrics(*_sum(rows)) for currency, rows in sorted(totals.items())}
    if not by_currency:
        return None, by_currency
    if len(by_currency) == 1:
        currency, metrics = next(iter(by_currency.items()))
        return {"currency": currency, **metrics}, by_currency

    _, impressions, clicks = _sum(row for rows in totals.values() for row in rows)
    return {"currency": None, **reporting.delivery_metrics(None, impressions, clicks)}, by_currency


# Lambdas resolve each source at call time so tests and plugins can patch it.
SOURCES = {
    "reddit": (lambda: _reddit_accounts(), lambda *args: _reddit_report(*args), "UTC"),
    "google": (lambda: _google_accounts(), lambda *args: _google_report(*args), "ad account time zone"),
    "linkedin": (lambda: _linkedin_accounts(), lambda *args: _linkedin_report(*args), "UTC"),
    "meta": (lambda: meta_ads.summary_accounts(), _module_report(meta_ads), "ad account time zone"),
    "tiktok": (lambda: tiktok_ads.summary_accounts(), _module_report(tiktok_ads), "advertiser time zone"),
    "x": (lambda: x_ads.summary_accounts(), _module_report(x_ads), "ad account time zone"),
    "microsoft": (lambda: microsoft_ads.summary_accounts(), _module_report(microsoft_ads), "ad account time zone"),
    "apple": (lambda: apple_ads.summary_accounts(), _module_report(apple_ads), "UTC"),
}


def ads_summary(
    days: int = 7, start_date: str | None = None, end_date: str | None = None,
    platforms: list[ReportingProvider] | None = None,
) -> dict[str, Any]:
    """Show a top-level ads summary with spend, impressions, clicks, CTR, eCPM and CPC.

    Defaults to the last seven completed calendar dates. Supply both inclusive
    dates (YYYY-MM-DD) to override, or change days. Includes account-level data
    for selected platforms (all connected platforms by default), a row per platform,
    and overall totals. Platforms: reddit, linkedin, google, meta, tiktok, x,
    microsoft and apple. Keep monetary values grouped by currency and show any issues for
    accounts missing from the totals. Click definitions can vary by platform.
    """
    if start_date is not None or end_date is not None:
        if start_date is None or end_date is None:
            raise ValueError("Provide both start_date and end_date.")
        start, end = reporting.date_range(start_date, end_date)
    else:
        end = date.today() - timedelta(days=1)
        if days < 1 or days > end.toordinal():
            raise ValueError("Days must be a positive number within the calendar range.")
        start = end - timedelta(days=days - 1)

    sources = SOURCES
    explicit = bool(platforms)
    selected = list(dict.fromkeys(platforms or sources))
    totals = defaultdict(list)
    breakdown = {}
    with ThreadPoolExecutor(max_workers=len(selected)) as workers:
        pending = {
            platform: workers.submit(copy_context().run, _collect, *sources[platform][:2], start, end)
            for platform in selected
        }
        for platform, task in pending.items():
            amounts, reported, issues = task.result()
            if not explicit and not reported and [issue.get("status") for issue in issues] == ["signed_out"]:
                # Platforms the advertiser never connected are listed, but do not make the summary partial.
                breakdown[platform] = {"status": "not_connected", "accounts_reported": 0, "totals": None,
                                       "by_currency": {}, "issues": [], "time_zone": sources[platform][2]}
                continue
            for currency, rows in amounts.items():
                totals[currency].extend(rows)
            metrics, by_currency = _rollup(amounts)
            status = ("partial" if reported else "unavailable") if issues else ("ok" if reported else "no_accounts")
            breakdown[platform] = {"status": status, "accounts_reported": reported, "totals": metrics,
                                   "by_currency": by_currency, "issues": issues, "time_zone": sources[platform][2]}

    metrics, by_currency = _rollup(totals)
    return {
        "start_date": str(start), "end_date": str(end), "totals": metrics, "by_currency": by_currency,
        "platforms": breakdown, "partial": any(result["issues"] for result in breakdown.values()),
    }
