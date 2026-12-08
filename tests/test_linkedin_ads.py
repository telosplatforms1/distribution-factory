import unittest
from unittest.mock import Mock, patch

from campaign_mcp import linkedin_ads


class LinkedinSponsoredImageTests(unittest.TestCase):
    def test_creative_for_review_has_no_organic_distribution(self):
        campaign = "urn:li:sponsoredCampaign:123"
        owner = "urn:li:organization:456"
        account = "urn:li:sponsoredAccount:789"
        variant = {"description": "Example copy", "headline": "Example headline",
                   "destination_url": "https://example.com/offer"}
        fields = linkedin_ads._creative_fields("Example", campaign, variant, owner, account, "urn:li:image:test")
        creative = fields["creative"]
        post = creative["inlineContent"]["post"]
        self.assertEqual(creative["intendedStatus"], "ACTIVE")
        self.assertEqual(post["distribution"]["feedDistribution"], "NONE")
        self.assertEqual(post["adContext"]["dscAdAccount"], account)
        self.assertEqual(post["author"], owner)
        self.assertEqual(post["contentLandingPage"], variant["destination_url"])

    def test_reuses_the_page_owned_asset_and_ignores_ad_account_owned_assets(self):
        owner = "urn:li:organization:456"
        account = "urn:li:sponsoredAccount:789"
        library = {"associatedAccount": account, "assetName": "Campaign image", "mediaLibraryStatus": "ACTIVE"}
        response = Mock()
        response.json.return_value = {"elements": [
            {"id": "urn:li:image:account", "owner": account, "mediaLibraryMetadata": library},
            {"id": "urn:li:image:page", "owner": owner, "mediaLibraryMetadata": library},
        ]}
        with patch.object(linkedin_ads, "_request", return_value=response):
            self.assertEqual(
                linkedin_ads._library_image(Mock(), "Campaign image", account, owner)["id"], "urn:li:image:page"
            )
