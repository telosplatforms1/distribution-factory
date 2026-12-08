"""Check a local Campaign MCP install: profile, ad platform sign-ins and optional features.

The default run reads only local files and the environment. Pass ``online=True`` to
also call each connected platform and confirm that it accepts the saved credential.
"""

import os
import shutil
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Literal

from . import oauth, storage

Status = Literal["ok", "warn", "fail", "info"]
Check = dict[str, Any]
PLATFORMS = ("linkedin", "reddit", "x", "google", "meta", "tiktok", "microsoft", "apple")

_LOGIN = {
    "linkedin": "campaign-mcp login --provider linkedin --client-id YOUR_LINKEDIN_CLIENT_ID",
    "reddit": "campaign-mcp login --provider reddit --client-id YOUR_REDDIT_ADS_CLIENT_ID",
    "x": "campaign-mcp login --provider x --client-id YOUR_X_CLIENT_ID",
    "meta": "campaign-mcp login --provider meta --client-id YOUR_META_APP_ID",
    "tiktok": "campaign-mcp login --provider tiktok --client-id YOUR_TIKTOK_APP_ID",
    "microsoft": "campaign-mcp login --provider microsoft --client-id YOUR_ENTRA_APP_CLIENT_ID",
    "apple": ("campaign-mcp login --provider apple --client-id SEARCHADS.CLIENT_ID --team-id SEARCHADS.TEAM_ID "
              "--key-id KEY_ID --private-key private-key.pem"),
}
_NAMES = {"linkedin": "LinkedIn Ads", "reddit": "Reddit Ads", "x": "X Ads", "google": "Google Ads",
          "meta": "Meta Ads", "tiktok": "TikTok Ads", "microsoft": "Microsoft Advertising", "apple": "Apple Ads"}
_GOOGLE_ADC = (
    "gcloud auth application-default login --client-id-file=CLIENT_SECRET.json "
    "--scopes=https://www.googleapis.com/auth/adwords,https://www.googleapis.com/auth/cloud-platform"
)


def _check(name: str, status: Status, detail: str, fix: str | None = None) -> Check:
    result = {"check": name, "status": status, "detail": detail}
    if fix:
        result["fix"] = fix
    return result


def _hosted_sign_in() -> bool:
    # Only an installed plugin can register a hosted sign-in broker.
    return oauth.sign_in_broker() is not None


def profile_checks() -> list[Check]:
    checks = []
    version = ".".join(map(str, sys.version_info[:3]))
    checks.append(
        _check("Python", "ok", version) if sys.version_info >= (3, 11)
        else _check("Python", "fail", f"{version} is too old.", "Install Python 3.11 or later.")
    )

    profile = oauth.credential_path("profile").parent
    existing = next((path for path in (profile, *profile.parents) if path.exists()), None)
    if existing is None or not os.access(existing, os.W_OK | os.X_OK):
        checks.append(_check("Profile folder", "fail", f"{profile} is not writable.",
                             "Set XDG_CONFIG_HOME to a writable folder."))
    else:
        state = "exists" if profile.exists() else "will be created on first sign-in"
        checks.append(_check("Profile folder", "ok", f"{profile} ({state})"))

    try:
        sandbox = storage.sandbox_file()
    except ValueError as error:
        checks.append(_check("Sandbox storage", "fail", str(error), "Use an absolute path or unset it."))
    else:
        if sandbox:
            checks.append(_check("Sandbox storage", "info", f"State is kept in {sandbox}."))

    if _hosted_sign_in():
        broker = oauth.sign_in_broker()
        covered = ", ".join(_NAMES.get(p, p) for p in broker.providers) or "all platforms"
        label = f"the {broker.name} gateway" if broker.name else "an installed plugin"
        checks.append(_check("Sign-in mode", "info",
                             f"Quick start through {label} for {covered}. Other platforms use your own apps."))
    else:
        checks.append(_check("Sign-in mode", "info", "Standalone. Each platform uses your own developer app."))
    return checks


def _describe_expiry(expires_at: float) -> str:
    when = datetime.fromtimestamp(expires_at, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"expires {when}"


def _fix_for(platform: str) -> str:
    if _hosted_sign_in() and oauth.sign_in_broker().covers(platform):
        return oauth.sign_in_broker().signed_out_message
    return f"Run: {_LOGIN[platform]}"


def saved_grant_check(platform: str) -> Check:
    """Inspect a saved OAuth grant without calling the platform."""
    name = _NAMES[platform]
    path = oauth.credential_path(platform)
    try:
        grant = oauth._read_grant(platform, _LOGIN.get(platform, "connect_ad_accounts"))
    except oauth.GrantUnavailable as error:
        if error.status == "signed_out":
            return _check(name, "warn", "Not connected.", _fix_for(platform))
        return _check(name, "fail", f"{path} could not be read.", _fix_for(platform))

    scopes = ", ".join(grant.scopes) or "default scopes"
    if grant.expires_at <= time.time():
        if grant.refresh_token:
            return _check(name, "ok", f"Connected ({scopes}). The access token renews on next use.")
        return _check(name, "warn", f"Sign-in expired ({scopes}).", _fix_for(platform))
    mode = path.stat().st_mode & 0o077
    detail = f"Connected ({scopes}), {_describe_expiry(grant.expires_at)}."
    if mode:
        return _check(name, "warn", f"{detail} The file is readable by other users.", f"Run: chmod 600 {path}")
    return _check(name, "ok", detail)


def apple_local_check() -> Check:
    """Apple Ads keeps a signed client secret (up to 180 days) that mints hourly tokens."""
    import json

    name = _NAMES["apple"]
    path = oauth.credential_path("apple")
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
        secret_expires = float(settings["client_secret_expires_at"])
    except FileNotFoundError:
        return _check(name, "warn", "Not connected.", _fix_for("apple"))
    except (OSError, ValueError, KeyError, TypeError):
        return _check(name, "fail", f"{path} could not be read.", _fix_for("apple"))
    if secret_expires <= time.time():
        return _check(name, "warn", "The client secret expired.", _fix_for("apple"))
    detail = f"Connected. The client secret {_describe_expiry(secret_expires)}; access tokens renew on use."
    if secret_expires - time.time() < 14 * 24 * 3600:
        return _check(name, "warn", detail, f"Renew it soon: {_fix_for('apple')}")
    if path.stat().st_mode & 0o077:
        return _check(name, "warn", f"{detail} The file is readable by other users.", f"Run: chmod 600 {path}")
    return _check(name, "ok", detail)


def microsoft_local_check() -> Check:
    check = saved_grant_check("microsoft")
    if check["status"] == "ok" and not (
        os.environ.get("MICROSOFT_ADS_DEVELOPER_TOKEN") or oauth.load_app_settings("microsoft").get("developer_token")
    ):
        return _check(check["check"], "warn", "Signed in, but no developer token is saved.", _fix_for("microsoft"))
    return check


def _local_check(platform: str) -> Check:
    if platform == "google":
        return google_local_check()
    if platform == "apple":
        return apple_local_check()
    if platform == "microsoft":
        return microsoft_local_check()
    return saved_grant_check(platform)


def google_local_check() -> Check:
    """Find Google Application Default Credentials without refreshing them."""
    name = _NAMES["google"]
    if _hosted_sign_in():
        return saved_grant_check("google")
    try:
        import google.auth
        from google.auth.exceptions import GoogleAuthError
    except ImportError:
        return _check(name, "warn", "The optional Google dependency is not installed.",
                      "Run: uv sync --extra google")
    try:
        _, project = google.auth.default(scopes=["https://www.googleapis.com/auth/adwords"])
    except GoogleAuthError:
        return _check(name, "warn", "No Application Default Credentials found.", f"Run: {_GOOGLE_ADC}")
    project = project or os.environ.get("GOOGLE_CLOUD_PROJECT")
    if not project:
        return _check(name, "warn", "Credentials found, but no Google Cloud project is set for quota.",
                      "Run: gcloud auth application-default set-quota-project YOUR_PROJECT_ID")
    return _check(name, "ok", f"Application Default Credentials found for project {project}.")


def _online_check(platform: str) -> Check:
    from . import apple_ads, google, linkedin, meta_ads, microsoft_ads, reddit, tiktok_ads, x_ads

    status: Callable[[], dict[str, Any]] = {
        "linkedin": linkedin.connection_status, "reddit": reddit.connection_status,
        "x": x_ads.connection_status, "google": google.connection_status,
        "meta": meta_ads.connection_status, "tiktok": tiktok_ads.connection_status,
        "microsoft": microsoft_ads.connection_status, "apple": apple_ads.connection_status,
    }[platform]
    name = f"{_NAMES[platform]} API"
    try:
        result = status()
    except Exception as error:  # A doctor run reports every platform even if one fails.
        return _check(name, "fail", f"The check stopped: {type(error).__name__}.")
    message = result.get("message", result.get("status", ""))
    if result.get("status") in {"connected", "no_ad_accounts"}:
        if result.get("status") == "no_ad_accounts":
            return _check(name, "warn", message, "Ask an account admin to give you access to an ad account.")
        return _check(name, "ok", message)
    if result.get("status") in {"signed_out", "expired"}:
        return _check(name, "warn", message, _fix_for(platform) if platform in _LOGIN else None)
    return _check(name, "fail", message)


def platform_checks(platforms: tuple[str, ...] = PLATFORMS, *, online: bool = False) -> list[Check]:
    checks = []
    for platform in platforms:
        local = _local_check(platform)
        checks.append(local)
        if online and local["status"] == "ok":
            checks.append(_online_check(platform))
    checks.append(_check(
        "Meta ad creation", "info", "Creating and editing Meta ads uses Meta's official MCP server, with its own sign-in.",
        "Add it to your client: https://mcp.facebook.com/ads",
    ))
    return checks


def feature_checks() -> list[Check]:
    checks = []
    missing = [key for key in ("XAI_API_KEY", "PERPLEXITY_API_KEY") if not os.getenv(key, "").strip()]
    if missing:
        checks.append(_check(
            "Research", "warn",
            f"Topics save locally, but searches need {' and '.join(missing)}.",
            "Set the keys in the environment of the research worker. This is optional.",
        ))
    else:
        checks.append(_check("Research", "ok", "xAI and Perplexity keys are set."))

    from .designs import _IMPECCABLE_RELEASE

    cached = oauth.credential_path("drafts").parent / "skills" / _IMPECCABLE_RELEASE / "impeccable" / "SKILL.md"
    if cached.is_file():
        checks.append(_check("Landing pages", "ok", "The Impeccable skill is downloaded."))
    elif shutil.which("gh"):
        checks.append(_check("Landing pages", "ok", "GitHub CLI found. Impeccable downloads on first use."))
    else:
        checks.append(_check("Landing pages", "warn", "The GitHub CLI (gh) is needed to download Impeccable.",
                             "Install gh from https://cli.github.com/ and run: gh auth login"))
    return checks


def run(platforms: tuple[str, ...] = PLATFORMS, *, online: bool = False) -> dict[str, Any]:
    checks = [*profile_checks(), *platform_checks(platforms, online=online), *feature_checks()]
    by_name = {check["check"]: check["status"] for check in checks}
    connected = [
        platform for platform in platforms
        if by_name.get(_NAMES[platform]) == "ok" and by_name.get(f"{_NAMES[platform]} API", "ok") == "ok"
    ]
    return {
        "checks": checks,
        "connected_platforms": connected,
        "online": online,
        "healthy": not any(check["status"] == "fail" for check in checks),
    }


_SYMBOLS = {"ok": "✓", "warn": "!", "fail": "✗", "info": "·"}


def render(report: dict[str, Any]) -> str:
    lines = []
    for check in report["checks"]:
        lines.append(f"{_SYMBOLS[check['status']]} {check['check']}: {check['detail']}")
        if check.get("fix") and check["status"] != "ok":
            lines.append(f"    {check['fix']}")
    lines.append("")
    if report["connected_platforms"]:
        names = ", ".join(_NAMES[platform] for platform in report["connected_platforms"])
        lines.append(f"Ready: {names}.")
    else:
        lines.append("No ad platform is connected yet. Try `campaign-mcp demo` while you set one up.")
    if not report["online"] and report["connected_platforms"]:
        lines.append("Run `campaign-mcp doctor --online` to confirm each platform accepts the sign-in.")
    if not report["healthy"]:
        lines.append("Fix the items marked ✗ above.")
    return "\n".join(lines)
