import base64
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from campaign_mcp import drafts

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/rq0AAAAASUVORK5CYII="
)


class AdPreviewTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": str(directory)}))
        source = directory / "source.png"
        source.write_bytes(PNG)
        self.image_id = drafts.import_image(source)["image_id"]
        source.unlink()
        self.brief = drafts.AdBrief(
            image_id=self.image_id,
            headline="17.5% off Inference API",
            description="Save up to 80% on your AI infrastructure with Acme",
            destination_url="https://example.com/products/inference-api",
            countries=["US", "CA"],
            audience="AI developers",
        )
        self.variant = drafts.AdVariant(
            account_id="test-account",
            account_name="Test account",
            format="Image ad",
            placement=drafts.AdPlacement(action="new_campaign", campaign_name="Test campaign"),
            audience={"expand_targeting": False},
        )

    def test_approval_follows_the_exact_proposal(self):
        variants = {"reddit": self.variant, "meta": self.variant}
        original = drafts.prepare_ad(self.brief, variants)
        draft_id, original_revision = original["draft_id"], original["revision"]
        self.assertEqual(drafts.preview_image(draft_id, self.image_id), ("png", PNG))
        drafts.approve_ad(draft_id, original_revision, ["reddit", "meta"])
        self.assertEqual(drafts.prepare_ad(self.brief, variants, draft_id, original_revision)["revision"], original_revision)

        variants["meta"] = self.variant.model_copy(update={"headline": "Alternative headline"})
        changed = drafts.prepare_ad(self.brief, variants, draft_id, original_revision)
        self.assertEqual(changed["approved_platforms"], ["reddit"])
        with self.assertRaises(drafts.DraftError):
            drafts.approve_ad(draft_id, original_revision, ["meta"])
        with self.assertRaises(drafts.DraftError):
            drafts.prepare_ad(self.brief, variants, draft_id, original_revision)

        self.brief.destination_url = drafts.HttpUrl("https://example.com/products/inference-api?utm_source=ads")
        changed = drafts.prepare_ad(self.brief, variants, draft_id, changed["revision"])
        self.assertEqual(changed["approved_platforms"], [])
        for variant in changed["preview"]["platforms"].values():
            self.assertEqual(variant["destination_url"], str(self.brief.destination_url))
            self.assertEqual(variant["countries"], ["CA", "US"])
            self.assertEqual(variant["delivery_state"], "paused")

    def test_image_must_be_imported_and_approval_must_name_a_proposed_platform(self):
        with self.assertRaises(drafts.DraftError):
            drafts.prepare_ad(self.brief, {"reddit": self.variant.model_copy(update={"image_ids": ["missing"]})})
        draft = drafts.prepare_ad(self.brief, {"reddit": self.variant})
        with self.assertRaises(drafts.DraftError):
            drafts.approve_ad(draft["draft_id"], draft["revision"], ["meta"])
        self.assertEqual(drafts.get_preview(draft["draft_id"])["approved_platforms"], [])
