"""What flows through the healing graph (design section 8.2).

The state is deliberately small: the run being healed, the incidents still waiting to be
investigated and what happened to those already done. Evidence and conclusions live in the
database, not in the state, which is also why a run need not be checkpointed across a review:
everything a decision changes is already stored (D-106).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TypedDict

from lineageheal.agents.learning import LearningReport


class OutcomeKind(StrEnum):
    """How one incident's investigation ended."""

    CONCLUDED = "concluded"
    BUDGET_EXHAUSTED = "budget_exhausted"
    FAILED = "failed"  # the investigation crashed; the incident is back to `detected`
    SKIPPED = "skipped"  # already past investigation, so left alone


@dataclass(frozen=True, slots=True)
class IncidentOutcome:
    """What the graph did for one incident."""

    incident_id: int
    kind: OutcomeKind
    detail: str = ""
    root_cause_node: str | None = None
    fault_class: str | None = None
    confidence: float | None = None
    fix_location: str | None = None
    evidence_count: int = 0
    llm_calls: int = 0


class FixKind(StrEnum):
    """How fixing one incident ended."""

    PATCH_PUBLISHED = "patch_published"  # verified, and a pull request is open
    PATCH_VERIFIED = "patch_verified"  # verified and stored; nothing opened (no --publish)
    UNVERIFIED = "unverified"  # patches were tried and none passed the sandbox
    NO_PATCH = "no_patch"  # the Fixer produced nothing to verify
    SUGGESTION_FILED = "suggestion_filed"  # a root cause outside dbt, filed as an issue
    SUGGESTION_DRAFTED = "suggestion_drafted"  # drafted and stored; nothing opened (no --publish)
    NO_SUGGESTION = "no_suggestion"
    FAILED = "failed"  # something crashed; the other incidents carry on
    SKIPPED = "skipped"  # already fixed, decided or not investigated to a conclusion


@dataclass(frozen=True, slots=True)
class FixOutcome:
    """What the graph did to fix one incident."""

    incident_id: int
    kind: FixKind
    detail: str = ""
    attempts: int = 0
    pull_request_url: str | None = None
    issue_url: str | None = None
    llm_calls: int = 0


class HealState(TypedDict):
    """The graph state."""

    run_id: str
    only_incident: int | None  # investigate just this incident, if the run has it
    pending: list[int]
    outcomes: list[IncidentOutcome]
    to_fix: list[int]  # concluded incidents still waiting for the Fixer
    fixes: list[FixOutcome]
    learned: LearningReport | None  # None when the run was not given a learner
