"""Shared HTTP handling for ad platform connectors that call a JSON API with a bearer token."""

from typing import Any

import httpx

from . import credential_context


class ProviderError(RuntimeError):
    """A provider error safe to show in a client. ``status`` is a stable machine-readable code."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


def request_json(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    platform: str,
    login: str,
    error: type[ProviderError] = ProviderError,
    mutation: bool = False,
    **kwargs: Any,
) -> Any:
    """Send one request and map transport and HTTP failures to ``error``.

    A write that times out or gets a server error reports ``outcome_unknown`` so the
    caller reads the current state before retrying instead of writing twice.
    """
    try:
        response = client.request(method, url, **kwargs)
    except httpx.RequestError:
        if mutation:
            raise error("outcome_unknown", f"{platform} did not confirm the change. Read the current state before retrying.") from None
        raise error("unavailable", f"Could not reach {platform}.") from None

    if not mutation:
        credential_context.check_provider_access(response)
    if response.status_code == 401:
        raise error("unauthorized", f"{platform} rejected the sign-in. Run {login} again.")
    if response.status_code == 403:
        raise error("access_denied", f"{platform} denied access. Check the app's permissions and your account role.")
    if response.status_code == 429:
        raise error("rate_limited", f"{platform} rate limit reached. Retry after the limit resets.")
    if not response.is_success:
        if mutation and (response.status_code == 408 or response.status_code >= 500):
            raise error("outcome_unknown", f"{platform} did not confirm the change (HTTP {response.status_code}).")
        if mutation:
            raise error("write_rejected", f"{platform} rejected the change (HTTP {response.status_code}).")
        raise error("api_error", f"{platform} returned HTTP {response.status_code}.")
    try:
        return response.json()
    except ValueError:
        raise error("invalid_response", f"{platform} returned an unexpected response.") from None


def numeric_id(value: Any, platform: str, error: type[ProviderError] = ProviderError) -> str:
    text = str(value).removeprefix("act_")
    if not text.isascii() or not text.isdecimal():
        raise error("invalid_id", f"Use the numeric ID returned by {platform}.")
    return text


def pick(row: dict, fields: tuple[str, ...]) -> dict:
    return {field: row[field] for field in fields if field in row}
