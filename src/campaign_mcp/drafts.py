"""Local ad previews and approvals shared by all platforms."""

import base64
import binascii
import fcntl
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, HttpUrl, JsonValue

from .oauth import credential_path
from .storage import database, managed_file, sandbox_file

Platform = Literal["reddit", "meta", "google", "linkedin", "x"]
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_CHUNK = 180 * 1024


class DraftError(ValueError):
    """An ad preview error safe to show in a client."""


@contextmanager
def change_hosted_draft():
    """Serialize draft changes and provider writes in the same hosted profile."""
    if not (profile := managed_file()):
        yield
        return
    profile.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with profile.with_suffix(".ads.lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DraftError("Another ad draft or creation request is still running. Check its result before retrying.") from None
        yield


class AdBrief(BaseModel):
    image_id: str = Field(description="ID from upload_ad_image or campaign-mcp import-ad-image.")
    headline: str
    description: str
    destination_url: HttpUrl
    countries: list[str] = Field(min_length=1, description="Required ISO alpha-2 country codes, such as US and CA.")
    audience: str = Field(description="Who the advertiser wants to reach, in their own words.")


class AdPlacement(BaseModel):
    action: Literal["reuse", "new_group", "new_campaign"]
    campaign_id: str | None = None
    campaign_name: str
    group_id: str | None = None
    group_name: str | None = None
    budget: str | None = Field(default=None, description="Approved budget proposal with amount, currency, and cadence if required.")


class AdVariant(BaseModel):
    account_id: str
    account_name: str
    format: str
    placement: AdPlacement
    audience: dict[str, JsonValue] = Field(description="Exact platform targeting proposed for review, including expansion settings.")
    image_ids: list[str] | None = Field(default=None, description="Proposed image variations. Omit to reuse the brief image.")
    headline: str | None = None
    description: str | None = None
    extra_creative: dict[str, JsonValue] = Field(default_factory=dict, description="Other fields for the chosen ad format, such as a long headline.")


@contextmanager
def _database():
    path = sandbox_file() or credential_path("drafts").with_name("ad-drafts.sqlite3")
    with database(path) as connection:
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS images (
                id TEXT PRIMARY KEY, format TEXT NOT NULL, data BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS drafts (
                id TEXT PRIMARY KEY, revision TEXT NOT NULL, preview TEXT NOT NULL,
                approvals TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS image_uploads (
                id TEXT PRIMARY KEY, data BLOB NOT NULL, image_id TEXT,
                updated_at INTEGER NOT NULL
            );
        """)
        yield connection


def import_image(path: Path) -> dict[str, str]:
    """Copy an advertiser-selected image into the private local store."""
    try:
        with path.open("rb") as file:
            data = file.read(MAX_IMAGE_BYTES + 1)
    except OSError:
        raise DraftError("Could not open the selected image.") from None
    with _database() as connection:
        return _save_image(connection, data)


def _save_image(connection: sqlite3.Connection, data: bytes) -> dict[str, str]:
    if len(data) > MAX_IMAGE_BYTES:
        raise DraftError("Use an image of 8 MiB or smaller.")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        image_format = "png"
    elif data.startswith(b"\xff\xd8\xff"):
        image_format = "jpeg"
    else:
        raise DraftError("Use a PNG or JPEG image.")

    image_id = hashlib.sha256(data).hexdigest()
    connection.execute(
        "INSERT OR IGNORE INTO images VALUES (?, ?, ?)", (image_id, image_format, data),
    )
    return {"image_id": image_id, "format": image_format}


def upload_ad_image(
    upload_id: str,
    content_base64: Annotated[str, Field(min_length=4, max_length=4 * MAX_IMAGE_CHUNK // 3)],
    offset: Annotated[int, Field(ge=0, le=MAX_IMAGE_BYTES)] = 0,
    final: bool = True,
) -> dict:
    """Upload a PNG or JPEG to the user's private draft store. Supply a unique ID per image and reuse it on retries. For larger images send independently base64-encoded chunks of at most 180 KiB each, using the returned next_offset and final=false until the last chunk. The image limit is 8 MiB. Use the returned image_id in prepare_ad."""
    if not 1 <= len(upload_id) <= 64 or not all(char.isascii() and (char.isalnum() or char in "-_") for char in upload_id):
        raise DraftError("Use an upload ID with letters, digits, hyphens, or underscores.")
    try:
        chunk = base64.b64decode(content_base64, validate=True)
    except (ValueError, binascii.Error):
        raise DraftError("Send a base64-encoded image chunk.") from None
    if not chunk or len(chunk) > MAX_IMAGE_CHUNK:
        raise DraftError("Send image chunks of at most 180 KiB.")

    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DELETE FROM image_uploads WHERE updated_at < unixepoch() - 86400")
        upload = connection.execute("SELECT data, image_id FROM image_uploads WHERE id = ?", (upload_id,)).fetchone()
        data = upload[0] if upload else b""
        if upload and upload[1]:
            image_format, saved = _image(connection, upload[1])
            if offset + len(chunk) > len(saved) or saved[offset:offset + len(chunk)] != chunk:
                raise DraftError("Use a new upload ID for changed image data.")
            return {"image_id": upload[1], "format": image_format, "next_offset": len(saved)}
        if offset == len(data):
            data += chunk
        elif offset + len(chunk) > len(data) or data[offset:offset + len(chunk)] != chunk:
            raise DraftError(f"Resume the upload at byte {len(data)}.")
        if len(data) > MAX_IMAGE_BYTES:
            raise DraftError("Use an image of 8 MiB or smaller.")
        if final and offset + len(chunk) != len(data):
            raise DraftError("Finish the upload with its last chunk.")

        result = _save_image(connection, data) if final else {}
        connection.execute("""
            INSERT INTO image_uploads VALUES (?, ?, ?, unixepoch())
            ON CONFLICT(id) DO UPDATE SET
                data = excluded.data, image_id = excluded.image_id, updated_at = excluded.updated_at
        """, (upload_id, b"" if final else data, result.get("image_id")))
        return {**result, "next_offset": len(data)}


def _image_ids(preview: dict) -> set[str]:
    images = {preview["brief"]["image_id"]} if "brief" in preview else set()
    for variant in preview["platforms"].values():
        images.update(variant.get("image_ids", ()))
    return images


def preview_image(draft_id: str, image_id: str) -> tuple[str, bytes]:
    with _database() as connection:
        preview = _read(connection, draft_id)["preview"]
        if image_id not in _image_ids(preview):
            raise DraftError("This image is not part of that ad preview.")
        return _image(connection, image_id)


def _image(connection: sqlite3.Connection, image_id: str) -> tuple[str, bytes]:
    row = connection.execute("SELECT format, data FROM images WHERE id = ?", (image_id,)).fetchone()
    if row is None:
        raise DraftError("Upload each image before preparing the preview.")
    return row


def _encode(data: dict) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _read(connection: sqlite3.Connection, draft_id: str) -> dict:
    row = connection.execute(
        "SELECT revision, preview, approvals FROM drafts WHERE id = ?", (draft_id,),
    ).fetchone()
    if row is None:
        raise DraftError("Ad preview not found.")
    revision, preview, approvals = row
    return {"draft_id": draft_id, "revision": revision, "preview": json.loads(preview), "approved_platforms": json.loads(approvals)}


def get_preview(draft_id: str) -> dict[str, Any]:
    """Read a stored ad preview and its current per-platform approvals."""
    with _database() as connection:
        return _read(connection, draft_id)


def list_ad_drafts(limit: Annotated[int, Field(ge=1, le=50)] = 20) -> dict:
    """Find the latest ad drafts in the current Campaign profile."""
    drafts = []
    with _database() as connection:
        rows = connection.execute("SELECT id, revision, preview, approvals FROM drafts ORDER BY rowid DESC LIMIT ?", (limit,))
        for draft_id, revision, preview, approvals in rows:
            view = json.loads(preview)
            headline = (view["brief"]["headline"] if "brief" in view else
                        view["platforms"]["reddit"]["create"]["name"])
            drafts.append({
                "draft_id": draft_id, "revision": revision, "headline": headline,
                "platforms": sorted(view["platforms"]), "approved_platforms": json.loads(approvals),
            })
    return {"drafts": drafts}


def save_reddit_copy(proposal: dict) -> dict:
    """Save the full provider preview so a hosted advertiser can review it."""
    draft_id = uuid4().hex
    revision = uuid4().hex
    preview = {"platforms": {"reddit": proposal}}
    with _database() as connection:
        connection.execute("INSERT INTO drafts VALUES (?, ?, ?, '[]')", (draft_id, revision, _encode(preview)))
        return _read(connection, draft_id)


def prepare_ad(
    brief: AdBrief,
    platforms: dict[Platform, AdVariant],
    draft_id: str | None = None,
    expected_revision: str | None = None,
) -> dict[str, Any]:
    """Save a preview of proposed paused ads. Upload or import each image first.

    Supply suggestions based on the platform's current capabilities and account data.
    Review the shared restrictions, the exact platform audience, creative and placement
    with the advertiser. Use ad_preview_image to show images. For edits supply both
    the existing draft ID and its revision. This tool saves a private preview.
    """
    if not platforms:
        raise DraftError("Select at least one platform.")
    if (draft_id is None) != (expected_revision is None):
        raise DraftError("Supply both the draft ID and expected revision when editing a preview.")
    countries = sorted({country.strip().upper() for country in brief.countries})
    if not all((len(country) == 2 and country.isascii() and country.isalpha()) for country in countries):
        raise DraftError("Use two-letter country codes for the shared audience restriction.")
    brief_data = brief.model_dump(mode="json")
    brief_data["countries"] = countries
    variants = {}
    for platform, variant in platforms.items():
        variants[platform] = {
            **variant.model_dump(mode="json"),
            "countries": countries,
            "image_ids": variant.image_ids or [brief.image_id],
            "headline": brief.headline if variant.headline is None else variant.headline,
            "description": brief.description if variant.description is None else variant.description,
            "destination_url": str(brief.destination_url),
            "delivery_state": "paused",
        }
    preview = {"brief": brief_data, "platforms": variants}
    encoded_preview = _encode(preview)

    with change_hosted_draft(), _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for image_id in _image_ids(preview):
            if not connection.execute("SELECT 1 FROM images WHERE id = ?", (image_id,)).fetchone():
                raise DraftError("Upload each image before preparing the preview.")
        approved = []
        if draft_id is None:
            draft_id = uuid4().hex
        else:
            previous = _read(connection, draft_id)
            if expected_revision != previous["revision"]:
                raise DraftError("The preview changed. Read its current revision before editing.")
            if preview == previous["preview"]:
                return previous
            if not managed_file():
                approved = [
                    platform for platform in previous["approved_platforms"]
                    if variants.get(platform) == previous["preview"]["platforms"][platform]
                ]
        revision = uuid4().hex
        connection.execute(
            """INSERT INTO drafts VALUES (?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET revision = excluded.revision,
                   preview = excluded.preview, approvals = excluded.approvals""",
            (draft_id, revision, encoded_preview, json.dumps(approved)),
        )
        return _read(connection, draft_id)


def approve_ad(draft_id: str, revision: str, platforms: list[Platform]) -> dict:
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        draft = _read(connection, draft_id)
        if revision != draft["revision"]:
            raise DraftError("The preview changed. Review its latest revision before approving.")
        if not platforms or any(platform not in draft["preview"]["platforms"] for platform in platforms):
            raise DraftError("Approve only platforms in this preview.")
        approvals = sorted(set(platforms) | set(draft["approved_platforms"]))
        connection.execute("UPDATE drafts SET approvals = ? WHERE id = ?", (json.dumps(approvals), draft_id))
        return _read(connection, draft_id)
