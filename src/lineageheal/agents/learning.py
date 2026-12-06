"""Learning from decisions: decided incidents join the knowledge index (FR-REV-04, FR-KB-01).

Every healing run starts here, so an incident an approver has decided is searchable before the
next investigation, which is what FR-REV-04 asks, without a run having to pause and resume
around a review (D-106). Indexing repeats safely: a write-up whose text and embedding model are
unchanged is skipped before anything is embedded, so a run with nothing new costs one read per
decided incident.

A rejection is indexed too, with its reason. It says a diagnosis or patch was not accepted,
which is as useful to the next investigation as one that was.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import structlog

from lineageheal.rag.incidents import IncidentIndexer, ResolvedIncident, symptom_lines
from lineageheal.rag.indexer import LIVE_NAMESPACE
from lineageheal.store.knowledge import IndexOutcome
from lineageheal.store.reviews import DecidedIncident, ReviewRepository

log = structlog.get_logger(__name__)

# `raw.<feed>.<dataset>.<column>`, or a model named `<layer>_<feed>__<name>` (style guide).
_RAW_FEED = re.compile(r"^raw\.([a-z0-9]+)\.")
_MODEL_FEED = re.compile(r"(?:^|[./])[a-z]+_([a-z0-9]+)__")


@dataclass(frozen=True)
class LearningReport:
    """What one learning pass did, by document slug."""

    outcomes: dict[str, IndexOutcome] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)  # slug -> why nothing was written

    @property
    def changed(self) -> int:
        """Documents added or updated."""
        return sum(outcome is not IndexOutcome.UNCHANGED for outcome in self.outcomes.values())


def slug_of(incident_id: int) -> str:
    """The knowledge document of an incident."""
    return f"incident-{incident_id}"


def feed_of(node: str) -> str:
    """The feed a lineage node belongs to, by the naming convention, or `unknown`."""
    match = _RAW_FEED.match(node) or _MODEL_FEED.search(node)
    return match.group(1) if match else "unknown"


def outcome_text(decision: str, reason: str | None) -> str:
    """The decision in words. Who decided is left out: the index is not a record of people."""
    if decision == "approved":
        return "an approver accepted this diagnosis and the patch was merged."
    return (
        "an approver rejected the fix, so this diagnosis or patch was not accepted. "
        f"Reason: {(reason or 'none given').strip()}"
    )


def write_up(decided: DecidedIncident) -> ResolvedIncident | None:
    """A decided incident as a knowledge document, or None when it has no root cause to teach."""
    cause = decided.root_cause or {}
    node = cause.get("node") or decided.root_node
    if not node or cause.get("partial"):
        return None
    files = ", ".join(decided.fix_files)
    summary = " ".join(
        part
        for part in (
            str(cause.get("fix_reason") or cause.get("explanation") or "").strip(),
            f"The patch changed {files}." if files else "",
        )
        if part
    )
    return ResolvedIncident(
        slug=slug_of(decided.incident_id),
        fault_class=decided.fault_class or "unknown",
        feeds=feed_of(node),
        symptoms=symptom_lines(decided.signals),
        root_cause=node,
        fix_location=str(cause.get("fix_location") or "dbt"),
        fix_summary=summary or "A dbt patch was proposed.",
        outcome=outcome_text(decided.decision, decided.reason),
    )


class Learner:
    """Indexes every decided incident that is not yet in the knowledge index as it stands."""

    def __init__(
        self,
        reviews: ReviewRepository,
        indexer: IncidentIndexer,
        *,
        namespace: str = LIVE_NAMESPACE,
    ) -> None:
        """Create a learner that reads decisions from `reviews` and writes through `indexer`."""
        self._reviews = reviews
        self._indexer = indexer
        self._namespace = namespace

    def learn(self) -> LearningReport:
        """Index the decided incidents.

        Raises:
            StorageError: The database could not be read or written.
        """
        report = LearningReport()
        for decided in self._reviews.decided_incidents():
            slug = slug_of(decided.incident_id)
            document = write_up(decided)
            if document is None:
                report.skipped[slug] = "no concluded root cause"
                continue
            report.outcomes[slug] = self._indexer.index(document, namespace=self._namespace)
        log.info(
            "learned_from_decisions",
            decided=len(report.outcomes) + len(report.skipped),
            changed=report.changed,
            skipped=len(report.skipped),
        )
        return report
