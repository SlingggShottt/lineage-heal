"""Checking silver's choice of a republished file against the ingestion log (FR-DET-01, D-102).

When a day is published twice, silver keeps the version with the newest file time (D-26), read
from the storage layer without a database. File times are only arrival times while nobody copies
or restores the raw zone; the ingestion log records arrival and cannot be reset. So after a run
the Detector reads the times silver used, from the warehouse that run built, and compares its
pick with the version the log says arrived last.

A day is judged only when the log knows every version of it. A raw zone copied from elsewhere (a
benchmark scenario, a demo) has no log entries, and reporting each such day would bury real
signals, so those days are counted as skipped instead.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from lineageheal.core.signals import Severity, Signal, SignalKind
from lineageheal.store.ingestion_log import StoredVersion

# A raw object's version is the first 16 hex characters of its SHA-256, as in its key.
VERSION_CHARS = 16

CHECK_TYPE = "version_order"

type Day = tuple[str, str, date]


@dataclass(frozen=True, slots=True)
class FileVersion:
    """One stored version of a raw file, with the arrival time silver took from its file."""

    source: str
    dataset: str
    trade_date: date
    version: str
    arrived_at: datetime


@dataclass(frozen=True, slots=True)
class VersionCheck:
    """What one check found: a signal per day in conflict, and how many days it could not judge."""

    signals: tuple[Signal, ...]
    judged: int
    skipped: int


def _silver_pick(versions: Sequence[FileVersion]) -> FileVersion:
    # The same order as the `latest_version_rows` macro: newest file time, then highest version.
    return max(versions, key=lambda v: (v.arrived_at, v.version))


def _log_pick(arrived: dict[str, datetime]) -> str | None:
    """The version the log says arrived last, or None when two share the latest time."""
    latest = max(arrived.values())
    newest = [version for version, when in arrived.items() if when == latest]
    return newest[0] if len(newest) == 1 else None


def check_versions(
    files: Iterable[FileVersion],
    logged: Callable[[str, str, date], Sequence[StoredVersion]],
    *,
    run_id: str,
    detected_at: datetime,
) -> VersionCheck:
    """Compare silver's pick for every republished day with the ingestion log's.

    Only the versions the warehouse holds are compared, so a version stored after the run is
    not held against it.

    Args:
        files: Versions of days stored more than once, as the warehouse's versions table has them.
        logged: Returns a day's stored versions from the ingestion log.
        run_id: The run the signals are collected for.
        detected_at: Stamped on every signal; the run's own time, so a replay gives the same.
    """
    by_day: dict[Day, list[FileVersion]] = defaultdict(list)
    for file in files:
        by_day[(file.source, file.dataset, file.trade_date)].append(file)

    signals: list[Signal] = []
    judged = skipped = 0
    for (source, dataset, trade_date), versions in sorted(by_day.items()):
        if len(versions) < 2:
            continue
        first_logged: dict[str, datetime] = {}
        for entry in logged(source, dataset, trade_date):
            version = entry.sha256[:VERSION_CHARS]
            first_logged[version] = min(
                entry.ingested_at, first_logged.get(version, entry.ingested_at)
            )
        arrived = {
            v.version: first_logged[v.version] for v in versions if v.version in first_logged
        }
        expected = _log_pick(arrived) if len(arrived) == len(versions) else None
        if expected is None:
            skipped += 1
            continue
        judged += 1
        chosen = _silver_pick(versions)
        if chosen.version == expected:
            continue
        signals.append(
            Signal(
                kind=SignalKind.VERSION_CONFLICT,
                severity=Severity.ERROR,
                run_id=run_id,
                detected_at=detected_at,
                name=f"{source}/{dataset}/{trade_date.isoformat()}",
                check_type=CHECK_TYPE,
                message=(
                    f"silver kept version {chosen.version} (file time "
                    f"{chosen.arrived_at.isoformat()}), but the ingestion log says {expected} "
                    f"arrived last ({arrived[expected].isoformat()}); the file times no longer "
                    "match arrival, as after copying or restoring the raw zone"
                ),
            )
        )
    return VersionCheck(tuple(signals), judged, skipped)
