"""Approver decisions in the application database (FR-REV-01, FR-REV-02).

The API talks to GitHub first and records the decision here only once GitHub has done what was
asked, so a recorded decision always matches what happened. Recording is one transaction that
checks the states again, writes the review and moves the fix and the incident together; the
database allows one review per fix, so two approvers racing cannot both record one. Decided
incidents are read back for the knowledge index (FR-REV-04).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from lineageheal.core.errors import LineageHealError, StorageError
from lineageheal.core.signals import Signal
from lineageheal.store.database import explain_database_error
from lineageheal.store.incidents import DEMO_FINGERPRINT_PREFIX
from lineageheal.store.models import Fix, Incident, Review
from lineageheal.store.models import Signal as SignalRow
from lineageheal.store.runs import to_signal


class NotDecidableError(LineageHealError):
    """The incident cannot take a decision now. `code` says why, for the API to answer with.

    Codes: `not_found`, `wrong_state`, `no_pull_request`, `already_decided`.
    """

    def __init__(self, code: str, message: str) -> None:
        """Create the conflict."""
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PendingPatch:
    """The pull request an approver is being asked to decide on."""

    incident_id: int
    fix_id: int
    number: int
    branch: str
    url: str


@dataclass(frozen=True)
class StoredReview:
    """A decision as stored."""

    id: int
    fix_id: int
    reviewer_login: str
    decision: str
    reason: str | None
    decided_at: datetime


@dataclass(frozen=True)
class DecidedIncident:
    """An incident with an approver's decision on its fix, as the knowledge index needs it."""

    incident_id: int
    fault_class: str | None
    root_node: str | None
    root_cause: dict[str, Any] | None
    fix_files: tuple[str, ...]
    decision: str
    reason: str | None
    signals: tuple[Signal, ...]


class ReviewRepository:
    """Finds what can be decided and records decisions."""

    def __init__(self, engine: Engine) -> None:
        """Create a repository over a database engine."""
        self._engine = engine

    def pending_patch(self, incident_id: int) -> PendingPatch:
        """The published pull request of an incident that is waiting for a decision.

        Raises:
            NotDecidableError: There is no such incident, it is not `fix_proposed`, or it has no
                published pull request.
            StorageError: The database could not be read.
        """
        try:
            with Session(self._engine) as session:
                incident = session.get(Incident, incident_id)
                if incident is None:
                    raise NotDecidableError("not_found", f"There is no incident {incident_id}.")
                if incident.status != "fix_proposed":
                    raise NotDecidableError(
                        "wrong_state",
                        f"Incident {incident_id} is {incident.status.replace('_', ' ')}, "
                        "so there is no fix waiting for a decision.",
                    )
                fix = session.scalars(
                    select(Fix)
                    .where(
                        Fix.incident_id == incident_id,
                        Fix.kind == "dbt_patch",
                        Fix.status == "published",
                    )
                    .order_by(Fix.id.desc())
                    .limit(1)
                ).first()
                if fix is None or fix.github_number is None or fix.branch is None:
                    raise NotDecidableError(
                        "no_pull_request",
                        f"Incident {incident_id} has no pull request open for a decision.",
                    )
                return PendingPatch(
                    incident_id=incident_id,
                    fix_id=fix.id,
                    number=fix.github_number,
                    branch=fix.branch,
                    url=fix.github_url or "",
                )
        except SQLAlchemyError as exc:
            raise StorageError(f"Could not read the fix: {explain_database_error(exc)}") from exc

    def record_decision(
        self,
        pending: PendingPatch,
        *,
        decision: str,
        reviewer_login: str,
        reason: str | None,
        at: datetime,
    ) -> StoredReview:
        """Record a decision GitHub has already carried out, in one transaction.

        An approval marks the fix `merged` and the incident `approved`; a rejection marks the fix
        `closed` and the incident `rejected`.

        Raises:
            NotDecidableError: The states changed since `pending_patch`, or the fix already has a
                decision.
            StorageError: The database could not be written.
        """
        merged = decision == "approved"
        try:
            with Session(self._engine) as session, session.begin():
                incident = session.get(Incident, pending.incident_id)
                fix = session.get(Fix, pending.fix_id)
                if (
                    incident is None
                    or fix is None
                    or incident.status != "fix_proposed"
                    or fix.status != "published"
                ):
                    raise NotDecidableError(
                        "already_decided", "This fix was decided while the request was running."
                    )
                review = Review(
                    fix_id=fix.id,
                    reviewer_login=reviewer_login,
                    decision=decision,
                    reason=reason,
                    decided_at=at,
                )
                session.add(review)
                session.flush()
                fix.status = "merged" if merged else "closed"
                fix.updated_at = at
                incident.status = "approved" if merged else "rejected"
                incident.updated_at = at
                return StoredReview(review.id, fix.id, reviewer_login, decision, reason, at)
        except IntegrityError as exc:
            # The unique constraint on the fix: another decision got there first.
            raise NotDecidableError("already_decided", "This fix already has a decision.") from exc
        except SQLAlchemyError as exc:
            raise StorageError(
                f"Could not record the decision: {explain_database_error(exc)}"
            ) from exc

    def latest_for_incident(self, incident_id: int) -> StoredReview | None:
        """The newest decision on any of an incident's fixes, or None.

        Raises:
            StorageError: The database could not be read.
        """
        try:
            with Session(self._engine) as session:
                row = session.scalars(
                    select(Review)
                    .join(Fix, Fix.id == Review.fix_id)
                    .where(Fix.incident_id == incident_id)
                    .order_by(Review.id.desc())
                    .limit(1)
                ).first()
                if row is None:
                    return None
                return StoredReview(
                    row.id, row.fix_id, row.reviewer_login, row.decision, row.reason, row.decided_at
                )
        except SQLAlchemyError as exc:
            raise StorageError(
                f"Could not read the decision: {explain_database_error(exc)}"
            ) from exc

    def decided_incidents(self) -> list[DecidedIncident]:
        """Every incident whose fix has a decision, oldest decision first.

        The demo's sample incidents are left out: they are not history to learn from (D-63).
        Who decided is not returned, since nothing here needs a person's login.

        Raises:
            StorageError: The database could not be read.
        """
        try:
            with Session(self._engine) as session:
                rows = session.execute(
                    select(Incident, Fix, Review)
                    .join(Fix, Fix.incident_id == Incident.id)
                    .join(Review, Review.fix_id == Fix.id)
                    .where(~Incident.fingerprint.startswith(DEMO_FINGERPRINT_PREFIX))
                    .order_by(Review.id)
                ).all()
                # One review per fix, but an incident could in principle have decided fixes
                # from two attempts; the latest decision is the one that stands.
                latest = {incident.id: (incident, fix, review) for incident, fix, review in rows}
                signals: dict[int, list[Signal]] = {}
                for row in session.scalars(
                    select(SignalRow)
                    .where(SignalRow.incident_id.in_(latest))
                    .order_by(SignalRow.id)
                ):
                    assert row.incident_id is not None  # noqa: S101  # selected by it
                    signals.setdefault(row.incident_id, []).append(to_signal(row))
                return [
                    DecidedIncident(
                        incident_id=incident.id,
                        fault_class=incident.fault_class,
                        root_node=incident.root_node,
                        root_cause=None
                        if incident.root_cause is None
                        else dict(incident.root_cause),
                        fix_files=tuple(fix.files),
                        decision=review.decision,
                        reason=review.reason,
                        signals=tuple(signals.get(incident.id, ())),
                    )
                    for incident, fix, review in sorted(
                        latest.values(), key=lambda entry: entry[2].id
                    )
                ]
        except SQLAlchemyError as exc:
            raise StorageError(
                f"Could not read decided incidents: {explain_database_error(exc)}"
            ) from exc
