import secrets
from dataclasses import replace

import httpx

from . import oauth

AUTHORIZE_URL = "https://www.linkedin.com/oauth/native-pkce/authorization"
TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
API = "https://api.linkedin.com/rest"
ACCOUNT_USERS_URL = f"{API}/adAccountUsers"
API_VERSION = "202611"
REPORTING_SCOPE = "r_ads_reporting"
PAGE_WRITE_SCOPE = "w_organization_social"
LOGIN = "campaign-mcp login --provider linkedin"


def requested_scopes(*, write: bool = False, reporting: bool = False, page_write: bool = False) -> tuple[str, ...]:
    scopes = ["rw_ads" if write or page_write else "r_ads"]
    if reporting:
        scopes.append(REPORTING_SCOPE)
    if page_write:
        scopes.append(PAGE_WRITE_SCOPE)
    return tuple(scopes)


def connection_status() -> dict[str, str]:
    return oauth.connection_status("linkedin", LOGIN, check_access)


def check_access(grant: oauth.Grant) -> dict[str, str]:
    try:
        response = httpx.get(
            ACCOUNT_USERS_URL,
            params={"q": "authenticatedUser", "count": 1},
            headers={
                "Authorization": f"Bearer {grant.access_token}",
                "LinkedIn-Version": API_VERSION,
                "X-Restli-Protocol-Version": "2.0.0",
            },
            timeout=10,
        )
    except httpx.RequestError:
        return {"status": "unavailable", "message": "Could not reach LinkedIn."}

    if response.status_code == 401:
        return {"status": "unauthorized", "message": "LinkedIn rejected the token. Sign in again."}
    if response.status_code == 403:
        return {"status": "access_denied", "message": "LinkedIn denied Advertising API access. Check the app's r_ads permission or rw_ads permission and your ad account role."}
    if not response.is_success:
        return {"status": "api_error", "message": f"LinkedIn returned HTTP {response.status_code}."}

    try:
        accounts = response.json()["elements"]
        if not isinstance(accounts, list):
            raise TypeError
    except (KeyError, TypeError, ValueError):
        return {"status": "api_error", "message": "LinkedIn returned an unexpected response."}
    if not accounts:
        return {"status": "no_ad_accounts", "message": "LinkedIn accepted the connection. This member has no accessible ad accounts."}
    return {"status": "connected", "message": "LinkedIn Advertising API access verified."}


def await_authorization(client_id: str, verifier: str, *, scopes: tuple[str, ...] = ("r_ads",)) -> tuple[str, str]:
    challenge = oauth.pkce_challenge(verifier)
    return oauth.await_authorization(
        AUTHORIZE_URL,
        {
            "client_id": client_id,
            "scope": " ".join(scopes),
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
    )


def login(
    client_id: str, *, write: bool = False, reporting: bool = False, page_write: bool = False,
) -> dict[str, str]:
    scopes = requested_scopes(write=write, reporting=reporting, page_write=page_write)
    verifier = secrets.token_urlsafe(64)
    code, redirect_uri = await_authorization(client_id, verifier, scopes=scopes)
    grant = oauth.exchange_code(
        TOKEN_URL,
        {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
        platform="LinkedIn",
    )
    if grant.scopes and not set(scopes).issubset(grant.scopes):
        missing = ", ".join(scope for scope in scopes if scope not in grant.scopes)
        raise oauth.SignInError(f"LinkedIn did not grant {missing}.")
    # An omitted scope means the OAuth grant matches the requested scope.
    grant = replace(grant, scopes=grant.scopes or scopes)
    status = check_access(grant)
    if status["status"] not in {"connected", "no_ad_accounts"}:
        raise oauth.SignInError(status["message"])
    oauth.save_grant("linkedin", grant)
    return status
