"""FR-BEN-01 and FR-BEN-07: the committed corpus is about 100 valid, balanced, split cases."""

import importlib.util
from datetime import date, timedelta
from pathlib import Path
from types import ModuleType

import pytest

from lineageheal.benchmark.corpus import FAULT_CLASSES, validate_corpus
from lineageheal.benchmark.loader import load_cases
from lineageheal.benchmark.scenario import MIN_HISTORY
from lineageheal.benchmark.spec import FaultCase
from lineageheal.core.errors import BenchmarkError
from lineageheal.ingestion.calendar import DEFAULT_SEED, read_seed

CORPUS = Path(__file__).parents[3] / "benchmark" / "cases"
CALENDAR = read_seed(DEFAULT_SEED)
JULY_2024 = (date(2024, 7, 1), date(2024, 7, 15))


@pytest.fixture(scope="module")
def cases() -> list[FaultCase]:
    return load_cases(CORPUS)


@pytest.fixture(scope="module")
def generator() -> ModuleType:
    """The corpus generator, loaded from `scripts/`, which is not a package."""
    path = Path(__file__).parents[3] / "scripts" / "make_corpus.py"
    spec = importlib.util.spec_from_file_location("make_corpus", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_committed_corpus_is_valid(cases: list[FaultCase]) -> None:
    summary = validate_corpus(cases, CALENDAR)

    assert summary.total == 105
    assert summary.by_split == {"seed": 30, "test": 75}
    assert summary.by_source == {"amfi": 35, "nse": 35, "fbil": 35}


def test_every_feed_covers_every_class_with_two_seed_cases_each(
    cases: list[FaultCase],
) -> None:
    by_feed = {
        feed: {c.fault_class for c in cases if c.source == feed} for feed in ("amfi", "nse", "fbil")
    }

    assert by_feed["amfi"] == by_feed["nse"] == by_feed["fbil"] == set(FAULT_CLASSES)
    for feed, classes in by_feed.items():
        for fault_class in classes:
            of = [c for c in cases if c.source == feed and c.fault_class == fault_class]
            assert [c.split for c in of].count("seed") == 2, (feed, fault_class)
            assert [c.split for c in of].count("test") == 5, (feed, fault_class)


def test_every_date_is_from_2024_and_clear_of_the_held_out_july_window(
    cases: list[FaultCase],
) -> None:
    assert all(c.trade_date >= date(2024, 1, 1) for c in cases)
    assert not [c.id for c in cases if JULY_2024[0] <= c.trade_date <= JULY_2024[1]]


def test_every_feed_has_withheld_files_and_stale_dates_among_its_late_data(
    cases: list[FaultCase],
) -> None:
    late = [c for c in cases if c.fault_class == "late_data"]

    for feed in ("amfi", "nse", "fbil"):
        kinds = [c.injection.type for c in late if c.source == feed]
        assert kinds.count("withhold_file") == 4, feed
        assert kinds.count("stale_date") == 3, feed


def test_the_same_corpus_is_what_the_generator_writes(
    cases: list[FaultCase], generator: ModuleType
) -> None:
    """Every field, so a case edited by hand is noticed as well as a stale one."""
    generated = {k: FaultCase.model_validate(v) for k, v in generator.build().items()}

    assert {c.id: c for c in cases} == generated


# --- FBIL's dates ------------------------------------------------------------------------------


def test_every_fbil_case_is_on_a_day_with_a_rate_and_has_the_history_the_runner_needs(
    cases: list[FaultCase], generator: ModuleType
) -> None:
    """A case with no file to damage, or too little before it, would never be scored."""
    first = generator.FBIL_FIRST_STORED
    for case in (c for c in cases if c.source == "fbil"):
        before = [first + timedelta(days=n) for n in range((case.trade_date - first).days)]
        earlier = [d for d in before if d.weekday() < 5 and d not in generator.FBIL_NO_RATE_DAYS]

        assert case.trade_date.weekday() < 5, case.id
        assert case.trade_date not in generator.FBIL_NO_RATE_DAYS, case.id
        assert len(earlier) >= MIN_HISTORY, case.id


def test_the_corpus_range_holds_the_57_weekdays_without_an_fbil_rate(
    generator: ModuleType,
) -> None:
    listed = generator.FBIL_NO_RATE_DAYS
    in_range = {d for d in listed if generator.FIRST_DATE <= d <= generator.LAST_DATE}

    # Holidays observed after the corpus range (10 and 24 November 2026) move no case.
    assert len(in_range) == 57
    assert all(d.weekday() < 5 for d in listed)
    assert all(d >= generator.FIRST_DATE for d in listed)


@pytest.mark.parametrize(
    "day",
    [date(2024, 3, 8), date(2024, 4, 17), date(2026, 1, 26), date(2026, 9, 14)],
    ids=str,
)
def test_no_case_can_land_on_the_holidays_that_cases_once_did(
    generator: ModuleType, day: date
) -> None:
    """Until LH-121 any weekday would do, and four committed cases fell on these."""
    assert not generator._publishes("fbil", "fbil", day, [])


def test_a_corpus_that_is_too_small_or_missing_a_class_is_refused(cases: list[FaultCase]) -> None:
    few = [c for c in cases if c.fault_class != "nulls"][:50]

    with pytest.raises(BenchmarkError, match=r"50 cases.*no nulls case in the seed split"):
        validate_corpus(few, CALENDAR)


def test_a_case_on_a_holiday_or_a_repeated_fault_is_refused(cases: list[FaultCase]) -> None:
    nse = next(c for c in cases if c.source == "nse")
    holiday = nse.model_copy(update={"id": "nse-holiday-001", "trade_date": date(2024, 1, 26)})
    clone = cases[0].model_copy(update={"id": "amfi-clone-001"})

    with pytest.raises(BenchmarkError, match="nse-holiday-001: nse publishes no file"):
        validate_corpus([*cases, holiday], CALENDAR)
    with pytest.raises(BenchmarkError, match="amfi-clone-001: same fault on the same file as"):
        validate_corpus([*cases, clone], CALENDAR)
