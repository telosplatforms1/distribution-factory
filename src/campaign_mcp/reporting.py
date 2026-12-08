"""Common dates and derived metrics for ad platform reports."""

from datetime import date
from decimal import Decimal


def date_range(start_date: str, end_date: str) -> tuple[date, date]:
    try:
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    except ValueError:
        raise ValueError("Use YYYY-MM-DD dates.") from None
    if end < start:
        raise ValueError("The end date must be on or after the start date.")
    return start, end


def ratio(numerator, denominator, scale=1):
    if numerator is None or denominator is None or not Decimal(str(denominator)):
        return None
    return float(Decimal(str(numerator)) * scale / Decimal(str(denominator)))


def delivery_metrics(spend, impressions, clicks) -> dict:
    return {
        "spend": float(spend) if spend is not None else None,
        "impressions": int(impressions) if impressions is not None else None,
        "clicks": int(clicks) if clicks is not None else None,
        "ctr_pct": ratio(clicks, impressions, 100),
        "ecpm": ratio(spend, impressions, 1000),
        "cpc": ratio(spend, clicks),
    }


def metrics(spend, impressions, clicks, conversions, conversion_value) -> dict:
    return {
        **delivery_metrics(spend, impressions, clicks),
        "conversions": float(conversions) if conversions is not None else None,
        "conversion_value": float(conversion_value) if conversion_value is not None else None,
        "cpa": ratio(spend, conversions),
        "roas": ratio(conversion_value, spend),
    }
