"""FR-REV-04: a decided incident and its outcome are indexed before the next healing run."""

from __future__ import annotations

import pytest
from decided_incidents import NODE, decide, proposed_incident
from detector_graphs import failing
from sqlalchemy import Engine

from lineageheal.agents.learning import Learner, feed_of, write_up
from lineageheal.rag.embeddings import HashingEmbedder
from lineageheal.rag.incidents import IncidentIndexer, ResolvedIncident
from lineageheal.rag.indexer import LIVE_NAMESPACE
from lineageheal.rag.retriever import Retriever
from lineageheal.store.incidents import DEMO_FINGERPRINT_PREFIX
from lineageheal.store.knowledge import IndexOutcome, KnowledgeRepository
from lineageheal.store.reviews import DecidedIncident, ReviewRepository


def decided(**changes: object) -> DecidedIncident:
    values: dict[str, object] = {
        "incident_id": 7,
        "fault_class": "schema_drift",
        "root_node": NODE,
        "root_cause": {
            "node": NODE,
            "explanation": "The column was renamed.",
            "fix_location": "dbt",
            "fix_reason": "Bronze can read the new name.",
            "partial": False,
        },
        "fix_files": ("dbt/models/bronze/brz_amfi__navall.sql",),
        "decision": "approved",
        "reason": None,
        "signals": (failing("slv_amfi__nav", "nav_inr"),),
    }
    values.update(changes)
    return DecidedIncident(**values)  # type: ignore[arg-type]


def learner(engine: Engine) -> Learner:
    return Learner(
        ReviewRepository(engine), IncidentIndexer(KnowledgeRepository(engine), HashingEmbedder())
    )


def test_an_approved_incident_is_written_up_with_its_cause_fix_and_decision() -> None:
    document = write_up(decided())

    assert document is not None
    assert document.slug == "incident-7"
    assert document.feeds == "amfi"
    assert document.text().splitlines() == [
        "Resolved incident (schema drift, feed amfi)",
        "Symptoms:",
        "- not_null on slv_amfi__nav.nav_inr, 1 rows. Got 1 results",
        f"Root cause: {NODE}",
        "Fix location: dbt. Bronze can read the new name. "
        "The patch changed dbt/models/bronze/brz_amfi__navall.sql.",
        "Outcome: an approver accepted this diagnosis and the patch was merged.",
    ]


def test_a_rejection_is_written_up_with_its_reason_and_no_reviewer() -> None:
    document = write_up(decided(decision="rejected", reason="Wrong column, it was the date."))

    assert document is not None
    text = document.text()
    assert text.endswith(
        "Outcome: an approver rejected the fix, so this diagnosis or patch was not accepted. "
        "Reason: Wrong column, it was the date."
    )
    assert "octo" not in text


@pytest.mark.parametrize(
    "root_cause", [None, {"node": None, "partial": True}, {"node": NODE, "partial": True}]
)
def test_an_incident_without_a_concluded_root_cause_is_not_written_up(
    root_cause: dict[str, object] | None,
) -> None:
    assert write_up(decided(root_node=None, root_cause=root_cause)) is None


def test_a_benchmark_write_up_without_an_outcome_keeps_its_text() -> None:
    incident = ResolvedIncident("case", "nulls", "amfi", ("x",), NODE, "dbt", "Fixed.")

    assert "Outcome" not in incident.text()
    assert incident.text().endswith("Fix location: dbt. Fixed.")


@pytest.mark.parametrize(
    ("node", "feed"),
    [
        ("raw.nse.cm_bhavcopy.ClsPric", "nse"),
        ("raw.fbil.reference_rates.*", "fbil"),
        ("slv_amfi__nav.nav_inr", "amfi"),
        ("main_bronze.brz_fbil__reference_rates.rate", "fbil"),
        ("seed_calendar_nse.date", "unknown"),
    ],
)
def test_the_feed_comes_from_the_naming_convention(node: str, feed: str) -> None:
    assert feed_of(node) == feed


def test_decided_incidents_are_indexed_and_undecided_and_demo_ones_are_not(
    engine: Engine,
) -> None:
    approved = proposed_incident(engine, "a")
    rejected = proposed_incident(engine, "b")
    proposed_incident(engine, "c")  # still waiting for a decision
    sample = proposed_incident(engine, "d", fingerprint=f"{DEMO_FINGERPRINT_PREFIX}amfi")
    decide(engine, approved, "approved")
    decide(engine, rejected, "rejected", "The patch hides the problem.")
    decide(engine, sample, "approved")

    report = learner(engine).learn()

    assert report.outcomes == {
        f"incident-{approved}": IndexOutcome.ADDED,
        f"incident-{rejected}": IndexOutcome.ADDED,
    }
    assert report.changed == 2
    assert KnowledgeRepository(engine).counts(LIVE_NAMESPACE) == (2, 2)


def test_learning_again_embeds_nothing(engine: Engine) -> None:
    decide(engine, proposed_incident(engine, "a"), "approved")
    learner(engine).learn()

    again = learner(engine).learn()

    assert set(again.outcomes.values()) == {IndexOutcome.UNCHANGED}
    assert again.changed == 0


def test_a_learned_incident_is_found_by_the_investigators_search(engine: Engine) -> None:
    decide(engine, proposed_incident(engine, "a"), "rejected", "Read the wrong NAV column.")
    learner(engine).learn()

    hits = Retriever(KnowledgeRepository(engine), HashingEmbedder()).search(
        "not_null failed on slv_amfi__nav.nav_inr", source="incident"
    )

    assert [hit.chunk.slug for hit in hits] == ["incident-1"]
    assert "Read the wrong NAV column." in hits[0].chunk.text


def test_an_incident_without_a_root_cause_is_reported_as_skipped(engine: Engine) -> None:
    incident_id = proposed_incident(
        engine, "a", root_cause={"node": None, "explanation": None, "partial": True}
    )
    decide(engine, incident_id, "approved")

    report = learner(engine).learn()

    assert report.outcomes == {}
    assert report.skipped == {f"incident-{incident_id}": "no concluded root cause"}
