"""Reusable local creative references for campaign agents."""

import hashlib
import sqlite3
import subprocess
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from tempfile import SpooledTemporaryFile, TemporaryDirectory
from zipfile import BadZipFile, ZipFile

import httpx
from pydantic import BaseModel

from .oauth import credential_path
from .storage import database, managed_file, sandbox_file

_IMPECCABLE_RELEASE = "skill-v4.13.2"
_IMPECCABLE_SHA256 = "92cc0f6b8a7798816a739710bb41dc570ff9e711d0975054f4473cf630020385"
_IMPECCABLE_ARCHIVE_PATH = ".agents/skills/impeccable"
_IMPECCABLE_ARTIFACT = f"https://github.com/pbakaus/impeccable/releases/download/{_IMPECCABLE_RELEASE}/universal.zip"
BUILD_DESIGN_TOOL = "get_campaign_build_design"


class DesignSkillError(ValueError):
    """An Impeccable download or verification error safe to show in a client."""


class BuildDesign(BaseModel):
    brand: str | None = None
    design: str | None = None
    example_page: str | None = None
    impeccable_release: str | None = None
    impeccable: dict[str, str] | None = None
    brand_choices: list[str] | None = None


def _verify_archive(download):
    if hashlib.file_digest(download, "sha256").hexdigest() != _IMPECCABLE_SHA256:
        raise DesignSkillError("The Impeccable archive did not match the pinned release checksum.")
    download.seek(0)


@lru_cache(maxsize=1)
def _hosted_skill() -> dict[str, str]:
    prefix = _IMPECCABLE_ARCHIVE_PATH + "/"
    try:
        with SpooledTemporaryFile(max_size=1024 * 1024) as download:
            with httpx.stream("GET", _IMPECCABLE_ARTIFACT, follow_redirects=True, timeout=25) as response:
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    if download.tell() + len(chunk) > 32 * 1024 * 1024:
                        raise DesignSkillError("The Impeccable archive is larger than expected.")
                    download.write(chunk)
            download.seek(0)
            _verify_archive(download)
            with ZipFile(download) as bundle:
                return {
                    item.filename.removeprefix(prefix): bundle.read(item).decode("utf-8")
                    for item in bundle.infolist()
                    if item.filename.startswith(prefix) and item.filename.endswith(".md")
                }
    except (httpx.HTTPError, OSError, BadZipFile, UnicodeError):
        raise DesignSkillError("Could not load the verified Impeccable release.") from None


def load_landing_page_skill(reference: str = "SKILL.md") -> dict:
    """Load the official Impeccable skill before building a campaign landing page.

    Downloads the pinned release on first use and reuses the verified local copy.
    Read SKILL.md first. Hosted clients can read the listed Markdown resources
    by passing their reference names to this tool.
    """
    if managed_file():
        documents = _hosted_skill()
        if reference not in documents:
            raise DesignSkillError("Choose a reference from the returned list of Markdown files.")
        return {"skill_path": f"campaign://skills/impeccable/{reference}", "content": documents[reference],
                "references": sorted(documents)}
    cache = credential_path("drafts").parent / "skills" / _IMPECCABLE_RELEASE
    skill = cache / "impeccable" / "SKILL.md"
    if not skill.is_file():
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        with TemporaryDirectory(dir=cache) as directory:
            staging = Path(directory)
            try:
                subprocess.run(
                    ["gh", "release", "download", _IMPECCABLE_RELEASE, "--repo", "pbakaus/impeccable",
                     "--pattern", "universal.zip", "--dir", directory],
                    check=True, timeout=45, stdin=subprocess.DEVNULL, capture_output=True,
                )
            except FileNotFoundError:
                raise DesignSkillError("The GitHub CLI (gh) is required to download Impeccable.") from None
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                raise DesignSkillError("Could not download Impeccable from GitHub. Check network access and gh setup.") from None

            archive = staging / "universal.zip"
            with archive.open("rb") as download:
                _verify_archive(download)
            with ZipFile(archive) as bundle:
                members = [name for name in bundle.namelist() if name.startswith(_IMPECCABLE_ARCHIVE_PATH + "/")]
                bundle.extractall(staging, members)
            extracted = staging / _IMPECCABLE_ARCHIVE_PATH
            (extracted / "scripts" / "impeccable").chmod(0o700)
            try:
                extracted.rename(skill.parent)
            except OSError:
                # A concurrent first call may have already placed the verified skill.
                if not skill.is_file():
                    raise
    target = (skill.parent / reference).resolve()
    if not target.is_relative_to(skill.parent.resolve()) or target.suffix != ".md" or not target.is_file():
        raise DesignSkillError("Choose a Markdown reference within the Impeccable skill.")
    return {"skill_path": str(target), "content": target.read_text(encoding="utf-8")}


def _design_path(brand: str) -> Path:
    # The brand becomes a path component; keep it inside the local library.
    if not brand or len(brand) > 100 or not all(c.isascii() and (c.isalnum() or c in "-_") for c in brand):
        raise ValueError("Use a brand identifier containing letters, numbers, hyphens or underscores.")
    return credential_path("drafts").parent / "brands" / brand.lower() / "DESIGN.md"


def _read_reference(path: Path) -> str:
    if state := sandbox_file():
        with _reference_database(state) as db:
            row = db.execute(
                "SELECT content FROM brand_references WHERE brand = ? AND name = ?",
                (path.parent.name, path.name),
            ).fetchone()
            if row is None:
                raise FileNotFoundError(path.name)
            return row[0]
    return path.read_text(encoding="utf-8")


@contextmanager
def _reference_database(state: Path):
    with database(state) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS brand_references (
                brand TEXT NOT NULL, name TEXT NOT NULL, content TEXT NOT NULL,
                PRIMARY KEY (brand, name)
            )
        """)
        yield db


def get_brand_design(brand: str) -> dict[str, str | bool]:
    """Check a brand's saved DESIGN.md and example landing page before making ads.

    Use the same brand identifier for all campaigns belonging to that brand.
    The exists flag refers to DESIGN.md. If example_landing_page is present,
    open that reference to confirm the page still renders. Check the project
    and any user-supplied references for missing items. If either is still
    missing, ask the user before creating it from their website.
    """
    path = _design_path(brand)
    result: dict[str, str | bool] = {"brand": brand.lower(), "exists": False}
    page_path = path.with_name("example-landing-page.txt")
    try:
        example = _read_reference(page_path).strip()
    except FileNotFoundError:
        example = ""
    if example:
        result["example_landing_page"] = example
    try:
        content = _read_reference(path)
    except FileNotFoundError:
        return result
    return {**result, "exists": True, "content": content, "path": _reference_location(path)}


def get_campaign_build_design(brand: str | None = None) -> BuildDesign:
    """Return the hosted user's saved design references and pinned skill for a private build."""
    state = managed_file()
    if state is None:
        raise DesignSkillError("Campaign build design requires an authenticated owner.")
    if brand is None:
        with _reference_database(state) as db:
            brands = [row[0] for row in db.execute("SELECT DISTINCT brand FROM brand_references ORDER BY brand")]
        if len(brands) > 1:
            return BuildDesign(brand_choices=brands)
        brand = next(iter(brands), None)
    references = get_brand_design(brand) if brand else {}
    return BuildDesign(brand=references.get("brand"), design=references.get("content"),
                       example_page=references.get("example_landing_page"), impeccable_release=_IMPECCABLE_RELEASE,
                       impeccable=_hosted_skill())


def _reference_location(path: Path) -> str:
    if managed_file():
        return f"campaign://brands/{path.parent.name}/{path.name}"
    state = sandbox_file()
    return f"{state}#{path.parent.name}/{path.name}" if state else str(path)


def _save_reference(path: Path, content: str) -> None:
    if state := sandbox_file():
        try:
            with _reference_database(state) as db:
                db.execute(
                    "INSERT INTO brand_references (brand, name, content) VALUES (?, ?, ?)",
                    (path.parent.name, path.name, content),
                )
        except sqlite3.IntegrityError:
            raise ValueError(f"This brand already has {path.name}. Read it before making changes.") from None
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as file:
            file.write(content)
    except FileExistsError:
        raise ValueError(f"This brand already has {path.name}. Read it before making changes.") from None


def save_brand_design(brand: str, content: str) -> dict[str, str | bool]:
    """Save a new brand DESIGN.md from an inspected reference website.

    For ad preparation, ask for permission before deriving missing guidance
    from the advertiser's website. Include the source URL, observed design
    decisions and uncertainties. Read existing files with get_brand_design.
    """
    if not content.strip():
        raise ValueError("The design document is empty.")
    path = _design_path(brand)
    _save_reference(path, content)
    return {"brand": brand.lower(), "exists": True, "path": _reference_location(path)}


def save_example_landing_page(brand: str, reference: str) -> dict[str, str]:
    """Save a verified example landing page for reuse in future campaigns.

    Provide the URL or absolute local path of a page you have opened and
    verified. For ad preparation, create a missing example from the
    advertiser's website only after they agree. An existing saved reference
    can be edited explicitly if the user requests a change.
    """
    reference = reference.strip()
    if not reference:
        raise ValueError("Provide a landing page URL or absolute local path.")
    path = _design_path(brand).with_name("example-landing-page.txt")
    _save_reference(path, reference + "\n")
    return {"brand": brand.lower(), "example_landing_page": reference, "path": _reference_location(path)}
