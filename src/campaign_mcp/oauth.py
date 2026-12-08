import base64
import hashlib
import json
import math
import os
import secrets
import sqlite3
import tempfile
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx


class SignInError(Exception):
    """An error that can be shown without exposing credentials."""


@dataclass(frozen=True)
class Grant:
    access_token: str = field(repr=False)
    expires_at: float
    scopes: tuple[str, ...] = ()
    refresh_token: str | None = field(default=None, repr=False)
    issuer: str | None = None
    client_id: str | None = None


@dataclass(frozen=True)
class SignInBroker:
    """A hosted sign-in service that issues grants on behalf of its own provider apps.

    The public core never configures one. An installed plugin can register a
    broker so grants it issued (marked with an issuer) can be refreshed.
    """

    refresh: Callable[[str, "Grant"], "Grant"]
    signed_out_message: str
    # Lets an installed broker stay inactive until its own configuration is present.
    enabled: Callable[[], bool] = lambda: True
    # The name used with `campaign-mcp login --via NAME`.
    name: str = ""
    # Platforms the broker can sign in to. Empty means every platform.
    providers: tuple[str, ...] = ()
    # Terminal sign-in: login(platforms, write) opens the browser, waits for consent,
    # saves each grant and returns {"connections": {platform: {"status", "message"}}}.
    login: Callable[[tuple[str, ...], bool], dict] | None = None
    # Base URL that relays a platform's API calls for grants this broker issued, adding
    # the broker's own app credentials (such as a developer token) on its server.
    api_relay: Callable[[str], str | None] | None = None

    def covers(self, provider: str) -> bool:
        return not self.providers or provider in self.providers


_broker: SignInBroker | None = None


def set_sign_in_broker(broker: SignInBroker | None) -> None:
    global _broker
    _broker = broker


def sign_in_broker() -> SignInBroker | None:
    return _broker if _broker is not None and _broker.enabled() else None


def installed_broker(name: str) -> SignInBroker | None:
    """Return the installed broker with this name, even if its configuration is not active yet."""
    return _broker if _broker is not None and _broker.name == name else None


def credential_path(provider: str) -> Path:
    config_home = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(config_home) / "campaign-mcp" / f"{provider}.json"


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    return verifier, pkce_challenge(verifier)


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def save_private_json(path: Path, values: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(values, file)
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def save_grant(provider: str, grant: Grant) -> None:
    save_private_json(credential_path(provider), {
        "access_token": grant.access_token, "expires_at": grant.expires_at, "scopes": grant.scopes,
        "refresh_token": grant.refresh_token, "issuer": grant.issuer, "client_id": grant.client_id,
    })


class GrantUnavailable(SignInError):
    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


def _read_grant(provider: str, login_command: str) -> Grant:
    try:
        stored = json.loads(credential_path(provider).read_text(encoding="utf-8"))
        scopes = stored.get("scopes", [])
        if not isinstance(scopes, list) or not all(isinstance(scope, str) for scope in scopes):
            raise ValueError
        grant = Grant(
            stored["access_token"], float(stored["expires_at"]), tuple(scopes),
            stored.get("refresh_token"), stored.get("issuer"), stored.get("client_id"),
        )
        if not isinstance(grant.access_token, str) or not grant.access_token or not math.isfinite(grant.expires_at):
            raise ValueError
    except FileNotFoundError:
        broker = sign_in_broker()
        message = (broker.signed_out_message if broker and broker.covers(provider)
                   else f"Run {login_command} in your terminal.")
        raise GrantUnavailable("signed_out", message) from None
    except (OSError, KeyError, TypeError, ValueError, OverflowError):
        raise GrantUnavailable("credentials_unreadable", f"Run {login_command} again.") from None

    return grant


# Providers whose own apps issue refresh tokens. Each module exposes refresh(grant) -> Grant.
REFRESHING_PROVIDERS = {"x": "x_ads", "microsoft": "microsoft_ads"}


def load_grant(provider: str, login_command: str) -> Grant:
    from .credential_context import request_grant

    provided = request_grant(provider)
    if provided is not None:
        return provided
    grant = _read_grant(provider, login_command)
    if provider in REFRESHING_PROVIDERS and grant.refresh_token and grant.expires_at <= time.time() + 30:
        # Processes using the same profile must consume each rotating refresh token once.
        with sqlite3.connect(credential_path(provider).with_suffix(".lock"), timeout=30) as lock:
            lock.execute("BEGIN IMMEDIATE")
            grant = _read_grant(provider, login_command)
            if grant.expires_at > time.time() + 30:
                return grant
            if grant.issuer:
                return _broker_refresh(provider, grant)
            from importlib import import_module
            refresh = import_module(f".{REFRESHING_PROVIDERS[provider]}", __package__).refresh
            try:
                updated = refresh(grant)
            except SignInError as error:
                raise GrantUnavailable("refresh_failed", str(error)) from None
            save_grant(provider, updated)
            return updated
    if grant.expires_at <= time.time():
        if grant.issuer and grant.refresh_token:
            return _broker_refresh(provider, grant)
        message = "Request a new sign-in link in your chat." if grant.issuer else f"Run {login_command} again."
        raise GrantUnavailable("expired", message)
    return grant


def api_relay(provider: str, grant: Grant) -> str | None:
    """Return the broker's API relay for a grant it issued, or None to call the platform directly."""
    broker = sign_in_broker()
    if not grant.issuer or broker is None or broker.api_relay is None:
        return None
    return broker.api_relay(provider)


def _broker_refresh(provider: str, grant: Grant) -> Grant:
    if (broker := sign_in_broker()) is None:
        raise GrantUnavailable("expired", "The sign-in service that issued this grant is not installed. Sign in again.")
    return broker.refresh(provider, grant)


def connection_status(
    provider: str,
    login_command: str,
    check_access: Callable[[Grant], dict[str, str]],
) -> dict[str, str]:
    try:
        grant = load_grant(provider, login_command)
    except GrantUnavailable as error:
        return {"status": error.status, "message": str(error)}
    return check_access(grant)


def await_authorization(
    authorize_url: str,
    params: dict[str, str],
    *,
    port: int = 0,
    path: str = "/callback",
    code_param: str = "code",
) -> tuple[str, str]:
    state = secrets.token_urlsafe(32)
    authorization_code = None
    denied = False

    class Callback(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, format, *args):
            # The request URL includes an authorization code. Keep it out of logs.
            pass

        def do_GET(self):
            nonlocal authorization_code, denied
            request = urlsplit(self.path)
            if request.path != path:
                self.send_error(404)
                return

            params = parse_qs(request.query)
            received = params.get("state", [""])[0]
            if not secrets.compare_digest(received.encode(), state.encode()):
                self.send_error(400, "Invalid OAuth state")
                return

            authorization_code = params.get(code_param, [""])[0]
            denied = "error" in params or not authorization_code
            self.send_response(400 if denied else 200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b"Sign-in declined. Return to the terminal." if denied else b"Authorization received. Return to the terminal.")

    with HTTPServer(("127.0.0.1", port), Callback) as server:
        redirect_uri = f"http://127.0.0.1:{server.server_port}{path}"
        query = urlencode({**params, "response_type": "code", "state": state, "redirect_uri": redirect_uri})
        url = f"{authorize_url}?{query}"
        if not webbrowser.open(url):
            print(f"Open this URL in your browser:\n{url}", flush=True)

        deadline = time.monotonic() + 180
        server.timeout = 1
        while not authorization_code and not denied and time.monotonic() < deadline:
            server.handle_request()

    if denied:
        raise SignInError("The platform did not authorize the app.")
    if not authorization_code:
        raise SignInError("Sign-in timed out.")
    return authorization_code, redirect_uri


def save_app_settings(provider: str, values: dict) -> None:
    """Save non-token settings of the user's own provider app, such as a developer token, in a user-only file."""
    save_private_json(credential_path(f"{provider}-app"), values)


def load_app_settings(provider: str) -> dict:
    try:
        values = json.loads(credential_path(f"{provider}-app").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return values if isinstance(values, dict) else {}


def exchange_code(
    token_url: str,
    fields: dict[str, str],
    *,
    platform: str,
    auth: tuple[str, str] | None = None,
    headers: dict[str, str] | None = None,
    requested_scopes: tuple[str, ...] = (),
) -> Grant:
    try:
        response = httpx.post(token_url, data=fields, auth=auth, headers=headers, timeout=10)
    except httpx.RequestError:
        raise SignInError(f"Could not reach {platform}'s token endpoint.") from None

    if not response.is_success:
        raise SignInError(f"{platform} rejected the token exchange (HTTP {response.status_code}).")
    try:
        payload = response.json()
        access_token = payload["access_token"]
        expires_in = int(payload["expires_in"])
        if not isinstance(access_token, str) or not access_token or expires_in <= 0:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise SignInError(f"{platform} returned an invalid token response.") from None

    scope = payload.get("scope", " ".join(requested_scopes))
    if not isinstance(scope, str):
        raise SignInError(f"{platform} returned an invalid token scope.")
    refresh_token = payload.get("refresh_token")
    if refresh_token is not None and (not isinstance(refresh_token, str) or not refresh_token):
        raise SignInError(f"{platform} returned an invalid refresh token.")
    scopes = tuple(scope.replace(",", " ").split())
    if not set(requested_scopes).issubset(scopes):
        raise SignInError(f"{platform} did not grant all requested permissions.")
    return Grant(access_token, time.time() + expires_in, scopes, refresh_token)
