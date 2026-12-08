import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from campaign_mcp import drafts, google


class GooglePausedAdTests(unittest.TestCase):
    def test_validate_then_create_only_after_google_preview_approval(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": str(path)}))
        image = path / "creative.png"
        image.write_bytes(b"\x89PNG\r\n\x1a\n")
        image_id = drafts.import_image(image)["image_id"]
        creative = {
            "business_name": "Acme", "long_headline": "17.5% off inference with Acme",
            "landscape_image_id": image_id, "square_image_id": image_id,
        }
        brief = drafts.AdBrief(
            image_id=image_id, headline="17.5% off Inference API",
            description="Save up to 80% on your AI infrastructure with Acme",
            destination_url="https://example.com/products/inference-api",
            countries=["US", "CA"], audience="US and Canada only",
        )
        variant = drafts.AdVariant(
            account_id="1234567890", account_name="Acme", format=google.DISPLAY,
            placement=drafts.AdPlacement(action="new_campaign", campaign_name="Inference API",
                                         group_name="US and Canada", budget="CAD 10/day"),
            audience=google.AUDIENCE, extra_creative=creative,
        )
        draft = drafts.prepare_ad(brief, {"google": variant})
        draft_id, revision = draft["draft_id"], draft["revision"]
        with patch.object(google, "_headers", return_value={}) as headers:
            with self.assertRaisesRegex(google.GoogleAdsError, "Approve"):
                google.create_paused_ad(draft_id, revision, validate_only=False)
            headers.assert_not_called()

            with (
                patch.object(google, "_query", return_value=[{"customer": {"id": "1234567890", "currencyCode": "CAD"}}]),
                patch.object(google, "_locations", return_value={"US": "geoTargetConstants/2840", "CA": "geoTargetConstants/2124"}),
                patch.object(google, "_verify", side_effect=[None, None, {"ad_status": "PAUSED"}]),
                patch.object(google, "_request") as api,
            ):
                self.assertTrue(google.create_paused_ad(draft_id, revision)["validated"])
                api.assert_called_once()
                self.assertEqual(api.call_args.args[1], "customers/1234567890/googleAds:mutate")
                payload = api.call_args.args[2]
                self.assertTrue(payload["validateOnly"])
                self.assertFalse(payload["partialFailure"])
                ops = payload["mutateOperations"]
                self.assertEqual(ops[1]["campaignOperation"]["create"]["status"], "PAUSED")
                self.assertEqual(ops[1]["campaignOperation"]["create"]["geoTargetTypeSetting"]["positiveGeoTargetType"], "PRESENCE")
                self.assertEqual(ops[2]["adGroupOperation"]["create"]["status"], "PAUSED")
                self.assertEqual(ops[-1]["adGroupAdOperation"]["create"]["status"], "PAUSED")
                self.assertEqual(
                    {item["campaignCriterionOperation"]["create"]["location"]["geoTargetConstant"] for item in ops[3:5]},
                    {"geoTargetConstants/2840", "geoTargetConstants/2124"},
                )
                drafts.approve_ad(draft_id, revision, ["google"])
                self.assertEqual(google.create_paused_ad(draft_id, revision, validate_only=False)["ad_status"], "PAUSED")
                self.assertEqual(api.call_args.args[2], {**payload, "validateOnly": False})
