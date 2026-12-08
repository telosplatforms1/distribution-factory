"""Read-only PostHog product analytics with the user's own personal API key.

Set ``POSTHOG_PERSONAL_API_KEY`` (a personal API key with only the Query Read
permission), ``POSTHOG_PROJECT_ID`` and, for EU Cloud or self-hosted PostHog,
``POSTHOG_HOST`` (default ``https://us.posthog.com``). Queries go through
PostHog's HogQL query endpoint and must be a single SELECT statement.
"""

import os
import re
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import reporting

DEFAULT_HOST = "https://us.posthog.com"
MAX_ROWS = 10_000
_LIMIT = re.compile(r"\blimit\s+\d+", re.IGNORECASE)
_READ_START = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)


class PostHogError(ValueError):
    """A PostHog error safe to report in MCP."""

    def __init__(self, message: str, status: str = "api_error"):
        super().__init__(message)
        self.status = status


def _settings() -> tuple[str, str, str]:
    key = os.environ.get("POSTHOG_PERSONAL_API_KEY", "").strip()
    project = os.environ.get("POSTHOG_PROJECT_ID", "").strip()
    host = os.environ.get("POSTHOG_HOST", DEFAULT_HOST).strip().rstrip("/")
    if not key or not project:
        raise PostHogError("Set POSTHOG_PERSONAL_API_KEY and POSTHOG_PROJECT_ID to read PostHog.", "signed_out")
    if not project.isdigit():
        raise PostHogError("POSTHOG_PROJECT_ID must be the numeric project ID.", "invalid_request")
    url = urlsplit(host)
    if url.scheme != "https" or not url.netloc:
        raise PostHogError("POSTHOG_HOST must be an https URL such as https://eu.posthog.com.", "invalid_request")
    return host, project, key


def _check_read_only(hogql: str) -> str:
    statement = hogql.strip().rstrip(";").strip()
    if not _READ_START.match(statement) or ";" in statement:
        raise PostHogError("Use a single HogQL SELECT statement.", "invalid_request")
    return statement


def _run(hogql: str, name: str) -> dict[str, Any]:
    host, project, key = _settings()
    statement = _check_read_only(hogql)
    try:
        response = httpx.post(
            f"{host}/api/projects/{project}/query/",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={"query": {"kind": "HogQLQuery", "query": statement}, "name": name},
            timeout=60,
        )
    except httpx.RequestError:
        raise PostHogError("Could not reach PostHog.", "unavailable") from None
    if response.status_code == 401:
        raise PostHogError("PostHog rejected the personal API key.", "unauthorized")
    if response.status_code == 403:
        raise PostHogError("PostHog denied access. Give the key the Query Read permission for this project.", "access_denied")
    if response.status_code == 429:
        raise PostHogError("PostHog query limit reached. Retry later.", "rate_limited")
    if not response.is_success:
        try:
            reason = response.json().get("detail", "")
        except (AttributeError, ValueError):
            reason = ""
        raise PostHogError(f"PostHog HTTP {response.status_code}. {reason}".strip())
    try:
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError
    except ValueError:
        raise PostHogError("PostHog returned an unexpected response.") from None
    columns = payload.get("columns") or []
    results = payload.get("results") or []
    rows = [dict(zip(columns, row)) if columns and isinstance(row, list) else row for row in results]
    return {"columns": columns, "rows": rows, "row_count": len(rows)}


def connection_status() -> dict[str, Any]:
    """Check the PostHog personal API key and project with a trivial read query."""
    try:
        _run("SELECT 1", "campaign-mcp connection check")
    except PostHogError as error:
        return {"status": error.status, "message": str(error)}
    host, project, _ = _settings()
    return {"status": "connected", "message": "PostHog accepted the connection.", "host": host, "project_id": project}


def query(hogql: str, limit: int = 1000) -> dict[str, Any]:
    """Run a read-only HogQL SELECT against the configured PostHog project.

    Adds LIMIT when the query has none. Tables include events, persons and sessions.
    """
    if not 1 <= limit <= MAX_ROWS:
        raise PostHogError(f"Use a limit between 1 and {MAX_ROWS}.", "invalid_request")
    statement = _check_read_only(hogql)
    if not _LIMIT.search(statement):
        statement = f"{statement}\nLIMIT {limit}"
    return _run(statement, "campaign-mcp query")


def _literal(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def get_event_trends(
    start_date: str,
    end_date: str,
    events: list[str] | None = None,
) -> dict[str, Any]:
    """Count daily events and unique users in PostHog for a date range (YYYY-MM-DD).

    Defaults to $pageview. Pass signup, activation or purchase event names to
    see how ad traffic converts inside the product.
    """
    try:
        start, end = reporting.date_range(start_date, end_date)
    except ValueError as error:
        raise PostHogError(str(error), "invalid_request") from None
    names = list(events or ["$pageview"])
    if not 1 <= len(names) <= 20 or not all(isinstance(n, str) and n.strip() for n in names):
        raise PostHogError("Pass between 1 and 20 event names.", "invalid_request")
    event_list = ", ".join(_literal(name) for name in names)
    statement = (
        "SELECT toDate(timestamp) AS day, event, count() AS events, count(DISTINCT person_id) AS users "
        f"FROM events WHERE event IN ({event_list}) "
        f"AND timestamp >= toDateTime({_literal(start.isoformat())}) "
        f"AND timestamp < toDateTime({_literal((end + timedelta(days=1)).isoformat())}) "
        f"GROUP BY day, event ORDER BY day, event LIMIT {MAX_ROWS}"
    )
    result = _run(statement, "campaign-mcp event trends")
    return {"start_date": start.isoformat(), "end_date": end.isoformat(), "events": names, **result}
