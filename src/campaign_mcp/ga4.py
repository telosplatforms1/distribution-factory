"""Read-only Google Analytics 4 reporting with the user's own Google credentials.

Authentication uses Application Default Credentials with the
``analytics.readonly`` scope, for example
``gcloud auth application-default login --scopes=https://www.googleapis.com/auth/analytics.readonly,https://www.googleapis.com/auth/cloud-platform``
or a service account key in ``GOOGLE_APPLICATION_CREDENTIALS`` that has Viewer
access to the property. This module never writes to Google Analytics.
"""

import re
from typing import Any

import httpx

from . import reporting

SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
DATA_API = "https://analyticsdata.googleapis.com/v1beta"
ADMIN_API = "https://analyticsadmin.googleapis.com/v1beta"
DEFAULT_METRICS = ("activeUsers", "newUsers", "sessions", "keyEvents")
DEFAULT_DIMENSIONS = ("date",)
MAX_ROWS = 10_000
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_:]*$")


class GA4Error(ValueError):
    """A Google Analytics error safe to report in MCP."""

    def __init__(self, message: str, status: str = "api_error"):
        super().__init__(message)
        self.status = status


def _headers() -> dict[str, str]:
    try:
        import google.auth
        from google.auth.exceptions import GoogleAuthError
        from google.auth.transport.requests import Request
    except ImportError:
        raise GA4Error("Install Campaign MCP with the google extra to read Google Analytics.", "signed_out") from None
    try:
        credentials, _ = google.auth.default(scopes=[SCOPE])
        credentials.refresh(Request())
    except GoogleAuthError:
        raise GA4Error(
            "Google Analytics credentials are unavailable. Set up Application Default Credentials "
            f"with the {SCOPE} scope.",
            "signed_out",
        ) from None
    headers: dict[str, str] = {}
    credentials.apply(headers)
    return headers


def _call(method: str, url: str, headers: dict[str, str], **kwargs) -> dict[str, Any]:
    try:
        response = httpx.request(method, url, headers=headers, timeout=30, **kwargs)
    except httpx.RequestError:
        raise GA4Error("Could not reach Google Analytics.", "unavailable") from None
    if response.status_code == 401:
        raise GA4Error("Google rejected the credentials. Refresh Application Default Credentials.", "unauthorized")
    if response.status_code == 403:
        raise GA4Error("Google Analytics denied access. Check the analytics.readonly scope and property access.", "access_denied")
    if response.status_code == 429:
        raise GA4Error("Google Analytics quota reached. Retry later.", "rate_limited")
    if not response.is_success:
        try:
            reason = response.json()["error"]["message"]
        except (KeyError, TypeError, ValueError):
            reason = "No structured error returned."
        raise GA4Error(f"Google Analytics HTTP {response.status_code}. {reason}")
    try:
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError
        return payload
    except ValueError:
        raise GA4Error("Google Analytics returned an unexpected response.") from None


def _property_summaries(headers: dict[str, str]) -> list[dict[str, str]]:
    properties = []
    params: dict[str, str] = {"pageSize": "200"}
    while True:
        payload = _call("GET", f"{ADMIN_API}/accountSummaries", headers, params=params)
        for account in payload.get("accountSummaries", []):
            for prop in account.get("propertySummaries", []):
                properties.append({
                    "property_id": str(prop.get("property", "")).removeprefix("properties/"),
                    "property_name": prop.get("displayName"),
                    "account": account.get("displayName"),
                })
        if not (token := payload.get("nextPageToken")):
            return properties
        params["pageToken"] = token


def connection_status() -> dict[str, Any]:
    """Check the Google Analytics 4 connection and list the readable properties."""
    try:
        properties = _property_summaries(_headers())
    except GA4Error as error:
        return {"status": error.status, "message": str(error)}
    return {
        "status": "connected" if properties else "no_properties",
        "message": "Google Analytics accepted the connection.",
        "properties": properties,
    }


def list_properties() -> list[dict[str, str]]:
    """List the Google Analytics 4 properties the credentials can read."""
    return _property_summaries(_headers())


def _property_id(property_id: str) -> str:
    value = str(property_id).strip().removeprefix("properties/")
    if not value.isdigit():
        raise GA4Error("Use the numeric GA4 property ID, such as 123456789.", "invalid_request")
    return value


def _names(values: list[str] | None, default: tuple[str, ...], label: str, limit: int) -> list[str]:
    names = list(values or default)
    if not names or len(names) > limit:
        raise GA4Error(f"Request between 1 and {limit} {label}.", "invalid_request")
    for name in names:
        if not _NAME.match(name):
            raise GA4Error(f"Invalid GA4 {label[:-1]} name: {name!r}.", "invalid_request")
    return names


def run_report(
    property_id: str,
    start_date: str,
    end_date: str,
    metrics: list[str] | None = None,
    dimensions: list[str] | None = None,
    limit: int = 1000,
) -> dict[str, Any]:
    """Run a read-only GA4 report for a property and date range (YYYY-MM-DD).

    Defaults to daily activeUsers, newUsers, sessions and keyEvents. Use GA4 API
    names such as sessionDefaultChannelGroup, sessionSource, landingPage or
    eventName for dimensions, and totalUsers, engagementRate or totalRevenue for metrics.
    """
    try:
        start, end = reporting.date_range(start_date, end_date)
    except ValueError as error:
        raise GA4Error(str(error), "invalid_request") from None
    prop = _property_id(property_id)
    metric_names = _names(metrics, DEFAULT_METRICS, "metrics", 10)
    dimension_names = _names(dimensions, DEFAULT_DIMENSIONS, "dimensions", 9)
    if not 1 <= limit <= MAX_ROWS:
        raise GA4Error(f"Use a limit between 1 and {MAX_ROWS}.", "invalid_request")

    body = {
        "dateRanges": [{"startDate": start.isoformat(), "endDate": end.isoformat()}],
        "metrics": [{"name": name} for name in metric_names],
        "dimensions": [{"name": name} for name in dimension_names],
        "limit": str(limit),
    }
    payload = _call("POST", f"{DATA_API}/properties/{prop}:runReport", _headers(), json=body)
    dimension_headers = [h.get("name") for h in payload.get("dimensionHeaders", [])]
    metric_headers = [h.get("name") for h in payload.get("metricHeaders", [])]
    rows = []
    for row in payload.get("rows", []):
        item: dict[str, Any] = {
            name: value.get("value") for name, value in zip(dimension_headers, row.get("dimensionValues", []))
        }
        for name, value in zip(metric_headers, row.get("metricValues", [])):
            item[name] = _number(value.get("value"))
        rows.append(item)
    return {
        "property_id": prop,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "dimensions": dimension_headers,
        "metrics": metric_headers,
        "row_count": payload.get("rowCount", len(rows)),
        "rows": rows,
    }


def _number(value):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    return int(number) if number.is_integer() else number
