"""FR-DET-01, D-102: silver's choice of a republished file is checked against the ingestion log."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

from lineageheal.agents.detector.versions import FileVersion, check_versions
from lineageheal.core.signals import Severity, SignalKind
from lineageheal.store.ingestion_log import StoredVersion

RUN_AT = datetime(2026, 12, 5, 6, 0, tzinfo=UTC)
DAY = date(2026, 12, 4)
OLD = "a" * 16
NEW = "b" * 16


def at(hour: int) -> datetime:
    return datetime(2026, 12, 4, hour, 0, tzinfo=UTC)


def file(version: str, hour: int, *, day: date = DAY) -> FileVersion:
    return FileVersion("nse", "corporate_actions", day, version, at(hour))


def stored(version: str, hour: int) -> StoredVersion:
    sha = version + "0" * 48
    return StoredVersion(f"raw/{version}", sha, 10, at(hour))


def log_of(*versions: StoredVersion, day: date = DAY):  # type: ignore[no-untyped-def]
    def logged(source: str, dataset: str, trade_date: date) -> Sequence[StoredVersion]:
        return list(versions) if trade_date == day else []

    return logged


def check(files: list[FileVersion], logged):  # type: ignore[no-untyped-def]
    return check_versions(files, logged, run_id="run-1", detected_at=RUN_AT)


def test_a_day_whose_file_times_agree_with_the_log_raises_nothing() -> None:
    result = check([file(OLD, 9), file(NEW, 18)], log_of(stored(OLD, 9), stored(NEW, 18)))

    assert result.signals == ()
    assert (result.judged, result.skipped) == (1, 0)


def test_a_restored_raw_zone_that_made_the_old_file_look_newer_is_a_conflict() -> None:
    # A restore rewrote both file times, the original last: silver now keeps the superseded one.
    result = check([file(OLD, 23), file(NEW, 22)], log_of(stored(OLD, 9), stored(NEW, 18)))

    (signal,) = result.signals
    assert signal.kind is SignalKind.VERSION_CONFLICT
    assert signal.severity is Severity.ERROR
    assert signal.name == "nse/corporate_actions/2026-12-04"
    assert signal.check_type == "version_order"
    assert signal.detected_at == RUN_AT
    assert f"silver kept version {OLD}" in signal.message
    assert f"the ingestion log says {NEW} arrived last" in signal.message


def test_a_day_the_log_does_not_fully_know_is_skipped_not_reported() -> None:
    """A copied raw zone (a benchmark scenario, a demo) has no log entries for its files."""
    unlogged = check([file(OLD, 23), file(NEW, 22)], log_of())
    half_logged = check([file(OLD, 23), file(NEW, 22)], log_of(stored(NEW, 18)))

    for result in (unlogged, half_logged):
        assert result.signals == ()
        assert (result.judged, result.skipped) == (0, 1)


def test_a_day_with_one_version_has_nothing_to_choose() -> None:
    result = check([file(OLD, 23)], log_of(stored(OLD, 9)))

    assert (result.signals, result.judged, result.skipped) == ((), 0, 0)


def test_two_versions_logged_at_the_same_moment_cannot_be_judged() -> None:
    result = check([file(OLD, 23), file(NEW, 22)], log_of(stored(OLD, 9), stored(NEW, 9)))

    assert (result.signals, result.skipped) == ((), 1)


def test_equal_file_times_are_broken_by_version_as_silver_breaks_them() -> None:
    # Copying a zone can give every file the same time; silver then keeps the higher version.
    agrees = check([file(OLD, 23), file(NEW, 23)], log_of(stored(OLD, 9), stored(NEW, 18)))
    conflicts = check([file(OLD, 23), file(NEW, 23)], log_of(stored(OLD, 18), stored(NEW, 9)))

    assert agrees.signals == ()
    assert len(conflicts.signals) == 1


def test_a_version_stored_after_the_run_is_not_held_against_it() -> None:
    # The warehouse holds the versions the run saw; a third that arrived later is not compared.
    later = StoredVersion("raw/c", "c" * 64, 10, at(20))

    result = check([file(OLD, 9), file(NEW, 18)], log_of(stored(OLD, 9), stored(NEW, 18), later))

    assert (result.signals, result.judged) == ((), 1)


def test_a_version_logged_twice_counts_from_its_first_arrival() -> None:
    again = StoredVersion("raw/a-copy", OLD + "0" * 48, 10, at(20))

    result = check([file(OLD, 9), file(NEW, 18)], log_of(stored(OLD, 9), again, stored(NEW, 18)))

    assert result.signals == ()


def test_each_day_is_judged_on_its_own_in_a_stable_order() -> None:
    other = DAY - timedelta(days=1)
    files = [file(OLD, 23, day=other), file(NEW, 22, day=other), file(OLD, 23), file(NEW, 22)]

    def logged(source: str, dataset: str, trade_date: date) -> Sequence[StoredVersion]:
        return [stored(OLD, 9), stored(NEW, 18)]

    result = check(list(reversed(files)), logged)

    assert [s.name for s in result.signals] == [
        "nse/corporate_actions/2026-12-03",
        "nse/corporate_actions/2026-12-04",
    ]
