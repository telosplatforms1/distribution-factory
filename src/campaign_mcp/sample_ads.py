"""Synthetic campaign data for Fieldnote, a fictional app, used by the local demo."""

from typing import Any

from .reporting import delivery_metrics, ratio
from .sample_research import sample_research


def sample_ads_summary() -> dict[str, Any]:
    """Return synthetic ads and research for Fieldnote, a fictional app, for a demo or budget-planning dry run.

    Call this when the user says “start a demo” or asks for sample Campaign data.
    During that conversation's demo, use this data for ad reports, saved research
    topics, and search history until the user explicitly ends the demo. Keep
    live account data and tools out of demo answers. Label the figures synthetic.

    Includes six campaigns, paying-customer LTV and projected ad ROI, a USD
    6,000 budget for the next 14 days, and a USD 125 target cost per qualified
    signup. Fieldnote and its figures are invented; no real advertiser is implied. The research section contains synthetic saved topics and timestamped
    search history. Show the reporting dates and keep branded search separate
    when planning new-customer acquisition.
    """
    campaigns = [
        _campaign("google", "Fieldnote brand search", "brand_search", 650, 8_000, 640, 38, 21,
                  paying_customers=8, ltv=180),
        _campaign("google", "High-intent meeting notes search", "prospecting", 1_650, 20_000, 900, 31, 17,
                  paying_customers=7, ltv=310),
        _campaign("reddit", "Remote work and productivity communities", "prospecting", 1_300, 120_000, 960, 20, 13,
                  paying_customers=5, ltv=320),
        _campaign("reddit", "Broad tech interests", "prospecting", 850, 180_000, 900, 12, 3,
                  paying_customers=1, ltv=120),
        _campaign("linkedin", "Operations and team leads", "prospecting", 1_050, 26_000, 260, 13, 6,
                  paying_customers=2, ltv=475),
        _campaign("linkedin", "Website retargeting", "retargeting", 500, 7_500, 105, 9, 5,
                  paying_customers=2, ltv=330),
    ]
    totals = _metrics(
        spend=sum(row["spend"] for row in campaigns),
        impressions=sum(row["impressions"] for row in campaigns),
        clicks=sum(row["clicks"] for row in campaigns),
        signups=sum(row["signups"] for row in campaigns),
        qualified_signups=sum(row["qualified_signups"] for row in campaigns),
        paying_customers=sum(row["paying_customers"] for row in campaigns),
        lifetime_gross_profit=sum(row["estimated_lifetime_gross_profit"] for row in campaigns),
    )
    return {
        "source": "synthetic",
        "advertiser": "Fieldnote (fictional)",
        "product": "Fieldnote for Teams, an AI meeting notes app",
        "countries": ["US", "CA"],
        "audience": "Managers and team leads at companies with 10 to 200 people",
        "currency": "USD",
        "start_date": "2026-11-22",
        "end_date": "2026-12-05",
        "planning_days": 14,
        "budget": 6_000,
        "target_cost_per_qualified_signup": 125,
        "qualified_signup_definition": (
            "A signup that connects a calendar and records or imports a first meeting within seven days of signing up. "
            "Qualified signups are deduplicated across campaigns."
        ),
        "paying_customer_definition": "A qualified signup that converted to paid, attributed to one campaign.",
        "ltv_definition": "Estimated lifetime gross profit per paying customer before ad spend.",
        "roi_definition": "100 × (paying customers × LTV − ad spend) ÷ ad spend.",
        "totals": totals,
        "campaigns": campaigns,
        "research": sample_research(),
    }


def _campaign(platform, name, segment, spend, impressions, clicks, signups, qualified_signups, *,
              paying_customers, ltv):
    return {
        "platform": platform,
        "campaign": name,
        "segment": segment,
        **_metrics(spend, impressions, clicks, signups, qualified_signups, paying_customers=paying_customers,
                   lifetime_gross_profit=paying_customers * ltv),
    }


def _metrics(spend, impressions, clicks, signups, qualified_signups, *, paying_customers, lifetime_gross_profit):
    profit_after_ads = lifetime_gross_profit - spend
    return {
        **delivery_metrics(spend, impressions, clicks),
        "signups": signups,
        "qualified_signups": qualified_signups,
        "cost_per_qualified_signup": ratio(spend, qualified_signups),
        "paying_customers": paying_customers,
        "cost_per_paying_customer": ratio(spend, paying_customers),
        "ltv_per_paying_customer": ratio(lifetime_gross_profit, paying_customers),
        "estimated_lifetime_gross_profit": lifetime_gross_profit,
        "projected_profit_after_ad_spend": profit_after_ads,
        "projected_roi_pct": ratio(profit_after_ads, spend, 100),
    }
