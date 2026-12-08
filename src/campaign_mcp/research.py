"""Campaign research tools backed by the local SQLite profile."""

from datetime import datetime

from . import local_research
from .research_sources import CampaignResearchError
from .storage import managed_file


def validate_topic(topic: str) -> str:
    topic = topic.strip()
    if not 1 <= len(topic) <= 500:
        raise CampaignResearchError("Enter a topic of 1 to 500 characters.")
    return topic


def set_campaign_research_topic(topic: str) -> dict:
    """Add a Campaign research topic for daily searches at 11 AM and 4 PM Eastern. Call once per topic. Saving the same topic again keeps its search progress."""
    return local_research.save_topic(validate_topic(topic))


def get_campaign_research_topic() -> dict:
    """List your saved Campaign research topics with each topic's next search, source progress and managed run status."""
    return local_research.get_topic()


def list_campaign_opportunities(
    since: datetime | None = None, until: datetime | None = None, limit: int = 30, topic: str | None = None,
) -> dict:
    """Read saved opportunities across all Campaign research topics, newest first. Supply a saved topic to filter and timezone-aware bounds for a requested period."""
    if not 1 <= limit <= 100:
        raise CampaignResearchError("Choose a limit between 1 and 100.")
    if any(item is not None and item.utcoffset() is None for item in (since, until)):
        raise CampaignResearchError("Supply a timezone offset for each date.")
    if since is not None and until is not None and since >= until:
        raise CampaignResearchError("The start time must be before the end time.")
    if topic is not None:
        topic = validate_topic(topic)
    return local_research.get_opportunities(since, until, limit, topic)


def setup_campaign() -> dict:
    """Open private Campaign storage. Safe to repeat and keeps saved research topics and findings."""
    state = local_research.get_topic()
    return {
        "status": "ready",
        "storage": state["storage"],
        "topic": state["topic"],
        "topics": state["topics"],
        "timezone": state["timezone"],
        "local_times": state["local_times"],
        "next_run_at": state["next_run_at"],
    }


def run_campaign_research_now(topic: str | None = None) -> dict:
    """Search all saved Campaign research topics now, or supply one saved topic. Hosted searches run in the background. Use get_campaign_research_topic for status and list_campaign_opportunities for findings."""
    if topic is not None:
        topic = validate_topic(topic)
    if managed_file():
        return local_research.request_research_now(topic)
    result = local_research.run_search(topic=topic)
    if result is None:
        return {"status": "running"}
    return {"status": "completed" if result["successful_sources"] else "failed", **result}
