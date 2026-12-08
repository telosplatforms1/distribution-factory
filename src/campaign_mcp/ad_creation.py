"""Execute an ad provider action from the approved draft."""

from typing import Literal

from . import drafts, google, linkedin_ads, reddit

AdProvider = Literal["google", "linkedin", "reddit"]


def create_approved_ad(draft_id: str, revision: str, provider: AdProvider) -> dict:
    """Create the exact approved ad on the selected provider, with delivery paused.

    Call only when the advertiser separately requests creation after approving
    the exact revision (locally with campaign-mcp approve-ad, or in the host's review). For LinkedIn, the preview must explicitly include
    extra_creative.submit_for_review=true to submit a creative for review under
    the paused campaign. For Reddit, use the saved preview of an existing ad copy.
    """
    with drafts.change_hosted_draft():
        draft = drafts.get_preview(draft_id)
        if revision != draft["revision"] or provider not in draft["approved_platforms"]:
            raise drafts.DraftError("Approve this exact ad preview before creating it.")
        variant = draft["preview"]["platforms"][provider]
        if provider == "google":
            return google.create_paused_ad(draft_id, revision, validate_only=False)
        if provider == "linkedin":
            submit = variant["extra_creative"].get("submit_for_review") is True
            if not submit:
                raise drafts.DraftError("Review and approve a LinkedIn draft that explicitly authorizes submitting the creative for review.")
            return linkedin_ads.create_paused_ad(draft_id, revision, submit_for_review=submit)
        if "create" not in variant:
            raise drafts.DraftError("Use the approved preview of a paused Reddit ad copy.")
        return reddit.create_paused_copy(
            variant["ad_account_id"], variant["source_ad_id"], variant["create"]["name"], variant["revision"],
        )
