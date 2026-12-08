"""Synthetic saved topics and search runs for the fictional Fieldnote demo."""

from datetime import datetime
from zoneinfo import ZoneInfo

from .local_research import EASTERN


def sample_research() -> dict:
    return {
        "source": "synthetic",
        "timezone": EASTERN,
        "saved_topics": [
            _topic(
                "AI meeting notes pricing and seat costs",
                "2026-11-22 09:20",
                [
                    ("2026-12-05 16:00", 2, "Team leads compared per-seat pricing with usage-based plans."),
                    ("2026-12-01 11:00", 1, "Small teams asked whether free tiers cover recurring meetings."),
                    ("2026-11-22 11:00", 2, "Switching discussions focused on exporting past notes."),
                ],
            ),
            _topic(
                "Transcription accuracy with accents and crosstalk",
                "2026-11-22 14:35",
                [
                    ("2026-12-04 16:00", 2, "Users compared speaker labels in meetings with crosstalk."),
                    ("2026-11-29 11:00", 1, "Non-native speakers asked which tools handle accents well."),
                    ("2026-11-23 11:00", 0, "No new accuracy comparisons surfaced."),
                ],
            ),
            _topic(
                "Calendar and video call integrations",
                "2026-11-23 08:50",
                [
                    ("2026-12-05 11:00", 1, "Teams asked which note takers join calls without a bot."),
                    ("2026-11-30 16:00", 2, "Users compared calendar sync for shared and recurring events."),
                    ("2026-11-24 11:00", 1, "Admins looked for one-click setup across the whole team."),
                ],
            ),
            _topic(
                "Meeting note privacy and recording consent",
                "2026-11-23 12:15",
                [
                    ("2026-12-03 11:00", 2, "Managers asked how to notify guests before recording."),
                    ("2026-11-28 16:00", 1, "Teams compared retention settings for recordings."),
                    ("2026-11-23 16:00", 1, "Buyers asked whether transcripts train third-party models."),
                ],
            ),
            _topic(
                "Action items and follow-up automation",
                "2026-11-24 10:05",
                [
                    ("2026-12-04 11:00", 1, "Team leads wanted action items sent to their task tracker."),
                    ("2026-12-01 16:00", 2, "Users compared automatic summaries for weekly standups."),
                    ("2026-11-25 11:00", 0, "No new follow-up workflows surfaced."),
                ],
            ),
            _topic(
                "First week onboarding for meeting tools",
                "2026-11-25 09:40",
                [
                    ("2026-12-05 11:00", 2, "New users asked how to import notes from their old tool."),
                    ("2026-12-02 16:00", 1, "Teams discussed getting everyone to connect calendars."),
                    ("2026-11-26 11:00", 2, "Users compared mobile and desktop setup steps."),
                ],
            ),
            _topic(
                "Searchable meeting archives for teams",
                "2026-11-26 13:10",
                [
                    ("2026-12-04 16:00", 1, "Managers asked how to find decisions from past meetings."),
                    ("2026-12-01 11:00", 2, "Teams compared shared folders and permissions for notes."),
                    ("2026-11-27 16:00", 0, "No new archive features surfaced."),
                ],
            ),
            _topic(
                "Async updates replacing recurring meetings",
                "2026-11-28 10:25",
                [
                    ("2026-12-05 16:00", 2, "Remote teams compared recorded updates with live standups."),
                    ("2026-12-02 11:00", 1, "Team leads asked when a summary can replace a meeting."),
                    ("2026-11-28 16:00", 1, "Users shared templates for weekly written updates."),
                ],
            ),
        ],
    }


def _topic(topic: str, saved_at: str, searches: list[tuple[str, int, str]]) -> dict:
    return {
        "topic": topic,
        "saved_at": _timestamp(saved_at),
        "search_history": [
            {
                "searched_at": _timestamp(searched_at),
                "sources_checked": ["x", "reddit", "news"],
                "opportunities_found": count,
                "summary": summary,
            }
            for searched_at, count, summary in searches
        ],
    }


def _timestamp(local_time: str) -> str:
    return datetime.fromisoformat(local_time).replace(tzinfo=ZoneInfo(EASTERN)).isoformat()
