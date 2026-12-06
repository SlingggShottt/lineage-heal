"""Incidents taken through investigation, a published fix and an approver's decision."""

from __future__ import annotations

from datetime import UTC, datetime

from detector_graphs import failing
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from lineageheal.agents.fixer import Patch
from lineageheal.core.signals import RunSummary
from lineageheal.store.fixes import FixRepository, SandboxedPatch
from lineageheal.store.incidents import IncidentDraft, IncidentRepository
from lineageheal.store.models import Incident
from lineageheal.store.reviews import ReviewRepository
from lineageheal.store.runs import RunRepository

NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
NODE = "raw.amfi.navall.Net Asset Value"
PATCH = Patch(
    "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n", ("dbt/models/bronze/brz_amfi__navall.sql",), 2
)


def proposed_incident(
    engine: Engine,
    key: str,
    *,
    fingerprint: str | None = None,
    root_cause: dict[str, object] | None = None,
) -> int:
    """An incident with one signal, a concluded root cause and a published pull request."""
    signal = failing("slv_amfi__nav", "nav_inr", name=f"not_null_{key}", run_id=f"run-{key}")
    RunRepository(engine).record(
        RunSummary(run_id=f"run-{key}", generated_at=NOW, counts={}, signals=(signal,))
    )
    incidents = IncidentRepository(engine)
    incident = incidents.create(
        IncidentDraft(
            "not_null on slv_amfi__nav.nav_inr",
            "error",
            fingerprint or f"fp-{key}",
            NODE,
            {},
            None,
            "nulls",
            0.5,
            "rules",
            NOW,
        )
    )
    incidents.attach(incident.id, f"run-{key}", [signal], at=NOW)
    with Session(engine) as session, session.begin():
        row = session.get(Incident, incident.id)
        assert row is not None
        row.status = "fix_proposed"
        row.root_cause = root_cause or {
            "node": NODE,
            "explanation": "The NAV column was renamed upstream.",
            "fix_location": "dbt",
            "fix_reason": "Bronze can read the new column name.",
            "partial": False,
        }
    fixes = FixRepository(engine)
    [fix_id] = fixes.save_attempts(
        incident.id, [SandboxedPatch(PATCH, {"passed": True}, True)], NOW
    )
    fixes.mark_published(
        fix_id,
        f"heal/{incident.id}",
        incident.id,
        f"https://github.com/o/r/pull/{incident.id}",
        NOW,
    )
    return incident.id


def decide(engine: Engine, incident_id: int, decision: str, reason: str | None = None) -> None:
    """Record an approver's decision on the incident's pull request."""
    reviews = ReviewRepository(engine)
    reviews.record_decision(
        reviews.pending_patch(incident_id),
        decision=decision,
        reviewer_login="octo-approver",
        reason=reason,
        at=NOW,
    )
