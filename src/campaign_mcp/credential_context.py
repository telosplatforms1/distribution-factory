"""Provider grants supplied by the host for one reporting request."""

from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar

from .oauth import Grant, GrantUnavailable

_grants: ContextVar[Mapping[str, Grant] | None] = ContextVar("reporting_grants", default=None)


def uses_reporting_grants() -> bool:
    return _grants.get() is not None


@contextmanager
def use_grants(grants: Mapping[str, Grant]):
    token = _grants.set(grants)
    try:
        yield
    finally:
        _grants.reset(token)


def request_grant(provider: str) -> Grant | None:
    grants = _grants.get()
    if grants is None:
        return None
    grant = grants.get(provider)
    if grant is None:
        raise GrantUnavailable("signed_out", "Connect this ad platform to read reports.")
    return grant


class ReportingAccessDenied(ValueError):
    status = "access_denied"


def check_provider_access(response):
    if _grants.get() is None:
        return
    if response.status_code == 401:
        raise GrantUnavailable("unauthorized", "Reconnect this ad platform to read reports.")
    if response.status_code == 403:
        raise ReportingAccessDenied("The provider denied access to this ad account or report.")
