"""Run the shared research pipeline with the executing service's provider keys."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

from .research_sources import analyze, collect, provider_key

TOOL = "run_campaign_research_batch"
Source = Literal["x", "reddit", "news"]
Title = Annotated[str, StringConstraints(max_length=250)]


class PriorFinding(BaseModel):
    id: Annotated[str, StringConstraints(max_length=64)]
    kind: Literal["recurring_question", "confirmed_event"]
    title: Title


class ResearchBatch(BaseModel):
    topic: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    checkpoints: dict[Source, AwareDatetime] = Field(default_factory=dict, max_length=3)
    now: AwareDatetime
    existing: list[PriorFinding] = Field(default_factory=list, max_length=100)


class ResearchResult(BaseModel):
    evidence: list[dict]
    candidates: list[dict]
    successful_sources: list[Source]
    source_errors: list[str]


def collect_and_analyze(topic: str, checkpoints: dict, now: datetime, existing: list) -> dict:
    evidence, successful, errors = collect(topic, checkpoints, now)
    return {
        "evidence": evidence,
        "candidates": analyze(topic, evidence, existing),
        "successful_sources": successful,
        "source_errors": errors,
    }


def run_campaign_research_batch(batch: ResearchBatch) -> dict:
    """Collect and analyze evidence for a single scheduled search without persisting it."""
    for name in ("XAI_API_KEY", "PERPLEXITY_API_KEY"):
        provider_key(name)
    return collect_and_analyze(
        batch.topic, {name: value.isoformat() for name, value in batch.checkpoints.items()}, batch.now,
        [item.model_dump() for item in batch.existing],
    )
