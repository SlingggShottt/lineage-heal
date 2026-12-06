"""FR-WH-04: domain checks catch price, NAV and exchange rate moves that value checks accept."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from lineageheal.benchmark.injection import apply_fault
from lineageheal.benchmark.loader import load_cases

if TYPE_CHECKING:
    from conftest import BuildResult, FbilRates, Workspace

PRICES_CHAIN = (
    "seed_nse_price_splits",
    "brz_meta__raw_file_versions",
    "brz_nse__cm_bhavcopy",
    "brz_nse__corporate_actions",
    "slv_nse__equity_eod",
    "slv_nse__corporate_actions",
    "gld_equity_daily_prices",
)
NAV_CHAIN = (
    "brz_meta__raw_file_versions",
    "brz_amfi__navall",
    "slv_amfi__nav",
    "gld_mf_nav_daily",
    "seed_amfi_nav_splits",
)
SUMMARY_CHAIN = (*PRICES_CHAIN, *NAV_CHAIN[1:], "gld_market_daily_summary")

PRICE_SCALE = "gld_equity_daily_prices_no_change_of_scale"
PRICE_BAND = "gld_equity_daily_prices_no_unexplained_large_move"
NAV_SCALE = "gld_mf_nav_daily_no_change_of_scale"
NAV_BAND = "gld_mf_nav_daily_no_large_move"

SPLIT_5_TO_1 = "Face Value Split (Sub-Division) - From Rs 5/- Per Share To Re 1/- Per Share"
DIVIDEND = "Dividend - Rs 2 Per Share"


def days(count: int) -> list[date]:
    return [date(2026, 10, 12) + timedelta(days=offset) for offset in range(count)]


def store_closes(
    workspace: Workspace,
    closes: list[tuple[str, str, str]],
    *,
    ex_date: date | None = None,
    action: tuple[str, str] | None = None,
) -> list[date]:
    """Store a bhavcopy per day for one instrument, from (series, close, previous close) per day.

    A corporate action file is always stored, since the gold model cannot be built without
    one; `action` is (subject, symbol) announced on `ex_date`, otherwise an unrelated dividend.
    """
    stored = days(len(closes))
    for day, (series, close, previous) in zip(stored, closes, strict=True):
        workspace.store_prices({day: [("ABC", series, close, previous)]})
    if action is not None and ex_date is not None:
        workspace.store_actions(ex_date, (action[1], "EQ", action[0]))
    else:
        workspace.store_actions(stored[-1], ("ZZZ", "EQ", DIVIDEND))
    return stored


def steady(count: int, close: str = "100.00") -> list[tuple[str, str, str]]:
    return [("EQ", close, close)] * count


# --- price moves -------------------------------------------------------------------------


def test_an_ordinary_stretch_of_prices_passes_both_tiers(workspace: Workspace) -> None:
    store_closes(workspace, [("EQ", "100.00", "100.00"), ("EQ", "101.00", "100.00")] * 2)

    result = workspace.build(*PRICES_CHAIN)

    assert result.success
    assert result.statuses[PRICE_SCALE] == "pass"
    assert result.statuses[PRICE_BAND] == "pass"


def test_a_split_is_explained_by_its_adjustment_and_is_not_a_jump(workspace: Workspace) -> None:
    closes = [*steady(2, "500.00"), ("EQ", "100.00", "500.00"), *steady(1, "100.00")]
    store_closes(workspace, closes, ex_date=days(3)[2], action=(SPLIT_5_TO_1, "ABC"))

    result = workspace.build(*PRICES_CHAIN)

    assert result.success
    assert result.statuses[PRICE_SCALE] == "pass"
    assert result.statuses[PRICE_BAND] == "pass"


def test_prices_a_hundred_times_too_large_fail_the_build_and_stop_the_summary(
    workspace: Workspace,
) -> None:
    """Every value check accepts the day; only the move from the day before gives it away."""
    store_closes(workspace, [*steady(3), ("EQ", "10000.00", "100.00")])
    workspace.store_navs({date(2026, 10, 12): {1: "10.0000"}})

    result = workspace.build(*SUMMARY_CHAIN)

    assert result.failed() == {PRICE_SCALE}
    assert result.statuses[PRICE_BAND] == "warn"
    assert result.statuses["gld_market_daily_summary"] == "skipped"


def test_prices_a_hundred_times_too_small_fail_too(workspace: Workspace) -> None:
    store_closes(workspace, [*steady(3), ("EQ", "1.00", "100.00")])

    result = workspace.build(*PRICES_CHAIN)

    assert result.failed() == {PRICE_SCALE}


def test_a_whole_file_scaled_is_caught_against_the_instruments_own_close(
    workspace: Workspace,
) -> None:
    """NSE's previous close agrees with the scaled close; yesterday's stored close does not."""
    store_closes(workspace, [*steady(3), ("EQ", "10000.00", "10000.00")])

    assert workspace.build(*PRICES_CHAIN).failed() == {PRICE_SCALE}


def test_a_stale_previous_close_with_no_trade_the_day_before_is_not_judged(
    workspace: Workspace,
) -> None:
    """A block deal's previous close is the last block deal's, years old (STEELXIND, LH-138)."""
    store_closes(workspace, [*steady(3, "9.80"), ("BL", "9.52", "89.30")])

    result = workspace.build(*PRICES_CHAIN)

    assert result.success
    assert result.statuses[PRICE_SCALE] == "pass"


def etf_result(workspace: Workspace, symbol: str, close: str) -> BuildResult:
    """An ETF steady at 790.01 until 2 February 2024, the date of HDFCSENSEX's real split."""
    series = {date(2024, 1, 30) + timedelta(days=offset): "790.01" for offset in range(3)}
    series[date(2024, 2, 2)] = close
    workspace.store_prices({day: [(symbol, "EQ", value, value)] for day, value in series.items()})
    workspace.store_actions(date(2024, 2, 2), ("ZZZ", "EQ", DIVIDEND))
    return workspace.build(*PRICES_CHAIN)


def test_a_split_listed_in_the_price_seed_is_not_a_change_of_scale(workspace: Workspace) -> None:
    result = etf_result(workspace, "HDFCSENSEX", "78.90")

    assert result.success
    assert result.statuses[PRICE_SCALE] == "pass"
    assert result.statuses[PRICE_BAND] == "pass"


def test_the_same_fall_on_an_unlisted_etf_still_fails(workspace: Workspace) -> None:
    assert etf_result(workspace, "HDFCNIFTY", "78.90").failed() == {PRICE_SCALE}


def test_a_listed_etf_moving_by_another_ratio_still_fails(workspace: Workspace) -> None:
    assert etf_result(workspace, "HDFCSENSEX", "7.89").failed() == {PRICE_SCALE}


def test_a_move_beyond_the_price_band_only_warns(workspace: Workspace) -> None:
    store_closes(workspace, [*steady(3), ("EQ", "130.00", "100.00")])

    result = workspace.build(*PRICES_CHAIN)

    assert result.success  # a warning does not stop the build
    assert result.statuses[PRICE_BAND] == "warn"
    assert result.statuses[PRICE_SCALE] == "pass"


def test_the_warning_looks_at_the_main_series_only(workspace: Workspace) -> None:
    store_closes(workspace, [*steady(3), ("BE", "130.00", "100.00")])

    result = workspace.build(*PRICES_CHAIN)

    assert result.statuses[PRICE_BAND] == "pass"
    assert result.statuses[PRICE_SCALE] == "pass"  # a 30% move is no change of scale


def test_a_corporate_action_on_the_date_explains_a_large_move(workspace: Workspace) -> None:
    """Rights issues, demergers and buy-backs move prices and are not adjusted for."""
    closes = [*steady(3), ("EQ", "60.00", "100.00")]
    store_closes(workspace, closes, ex_date=days(4)[3], action=("Demerger - Scheme", "ABC"))

    result = workspace.build(*PRICES_CHAIN)

    assert result.success
    assert result.statuses[PRICE_BAND] == "pass"


def test_old_dates_are_not_judged(workspace: Workspace) -> None:
    """Only the latest three dates count, so an old odd day cannot block the build for ever."""
    closes = [("EQ", "100.00", "100.00"), ("EQ", "10000.00", "100.00"), *steady(3, "10000.00")]
    store_closes(workspace, closes)

    result = workspace.build(*PRICES_CHAIN)

    assert result.success
    assert result.statuses[PRICE_SCALE] == "pass"


def test_a_missing_previous_close_is_not_a_jump(workspace: Workspace) -> None:
    store_closes(workspace, [*steady(3), ("EQ", "100.00", "0.00")])

    result = workspace.build(*PRICES_CHAIN)

    assert result.success
    assert result.statuses[PRICE_SCALE] == "pass"


# --- NAV moves ---------------------------------------------------------------------------


def nav_history(*last_navs: str) -> dict[date, dict[int, str]]:
    """A steady scheme of 10.0 for three days and then the given NAVs, one per day."""
    series = ["10.0000"] * 3 + list(last_navs)
    return {day: {1: nav, 2: "50.0000"} for day, nav in zip(days(len(series)), series, strict=True)}


def nav_result(workspace: Workspace, *last_navs: str) -> BuildResult:
    workspace.store_navs(nav_history(*last_navs))
    return workspace.build(*NAV_CHAIN)


def test_ordinary_nav_movements_pass_both_tiers(workspace: Workspace) -> None:
    result = nav_result(workspace, "10.1000", "10.0500")

    assert result.success
    assert result.statuses[NAV_SCALE] == "pass"
    assert result.statuses[NAV_BAND] == "pass"


def test_a_nav_a_hundred_times_too_large_fails_the_build(workspace: Workspace) -> None:
    result = nav_result(workspace, "1000.0000")

    assert result.failed() == {NAV_SCALE}
    assert result.statuses["gld_mf_nav_daily"] == "success"  # built, then found wanting


def test_a_nav_a_hundred_times_too_large_stops_the_summary(workspace: Workspace) -> None:
    """The splits seed is a parent of the check, so it must be one of gold's too (LH-138)."""
    workspace.store_navs(nav_history("1000.0000"))
    store_closes(workspace, steady(4))

    result = workspace.build(*SUMMARY_CHAIN)

    assert result.failed() == {NAV_SCALE}
    assert result.statuses["gld_market_daily_summary"] == "skipped"


def test_a_nav_that_collapses_to_a_small_positive_value_fails_the_build(
    workspace: Workspace,
) -> None:
    result = nav_result(workspace, "1.0000")

    assert result.failed() == {NAV_SCALE}


def test_a_nav_falling_to_zero_is_not_judged(workspace: Workspace) -> None:
    """Segregated portfolios and matured schemes publish zero; that says nothing about scale."""
    result = nav_result(workspace, "0.0000")

    assert result.success
    assert result.statuses[NAV_SCALE] == "pass"
    assert result.statuses[NAV_BAND] == "pass"


def test_a_large_but_possible_nav_fall_only_warns(workspace: Workspace) -> None:
    result = nav_result(workspace, "7.0000")

    assert result.success
    assert result.statuses[NAV_BAND] == "warn"
    assert result.statuses[NAV_SCALE] == "pass"


def test_old_nav_dates_are_not_judged(workspace: Workspace) -> None:
    """The jump to 1000 is four dates back, so it can no longer block the build."""
    result = nav_result(workspace, "1000.0000", "1000.0000", "1000.0000", "1000.0000")

    assert result.success
    assert result.statuses[NAV_SCALE] == "pass"


def split_result(workspace: Workspace, scheme: int, nav: str) -> BuildResult:
    """A scheme steady at 251.7080 until 13 May 2024, the date of a real tenfold split."""
    series = {date(2024, 5, 10) + timedelta(days=offset): "251.7080" for offset in range(3)}
    series[date(2024, 5, 13)] = nav
    workspace.store_navs({day: {scheme: value, 2: "50.0000"} for day, value in series.items()})
    return workspace.build(*NAV_CHAIN)


def test_a_split_listed_in_the_seed_is_not_a_change_of_scale(workspace: Workspace) -> None:
    """Scheme 123004 really fell from 251.7080 to 25.2216 on 13 May 2024 (LH-134)."""
    result = split_result(workspace, 123004, "25.2216")

    assert result.success
    assert result.statuses[NAV_SCALE] == "pass"
    assert result.statuses[NAV_BAND] == "pass"


def test_the_same_fall_on_a_scheme_without_a_split_still_fails(workspace: Workspace) -> None:
    result = split_result(workspace, 123005, "25.2216")

    assert result.failed() == {NAV_SCALE}


def test_a_listed_scheme_that_moves_by_another_ratio_still_fails(workspace: Workspace) -> None:
    """A hundredfold fall on the day of a tenfold split is a unit fault on top of the split."""
    result = split_result(workspace, 123004, "2.5222")

    assert result.failed() == {NAV_SCALE}


# --- exchange rate moves -----------------------------------------------------------------

FX_CHAIN = (
    "brz_meta__raw_file_versions",
    "brz_fbil__reference_rates",
    "slv_fbil__reference_rates",
    "gld_fx_reference_rates",
)
FX_SCALE = "slv_fbil__reference_rates_no_change_of_scale"
FX_BAND = "slv_fbil__reference_rates_no_large_move"


def rates(
    usd: str = "93.0000",
    gbp: str = "122.0000",
    eur: str = "102.0000",
    jpy: str = "58.0000",
) -> FbilRates:
    """A day's published rates, near those of late 2026 unless given. The yen is per 100."""
    return (usd, gbp, eur, jpy)


def store_rates(workspace: Workspace, *history: FbilRates) -> list[date]:
    """Store one FBIL file per day, in order."""
    stored = days(len(history))
    for day, published in zip(stored, history, strict=True):
        workspace.store_fbil(workspace.fbil_table(day, published), trade_date=day)
    return stored


def fx_result(workspace: Workspace, *later: FbilRates) -> BuildResult:
    """Build after three days at the usual rates and then the given ones, one per day."""
    store_rates(workspace, rates(), rates(), rates(), *later)
    return workspace.build(*FX_CHAIN)


def test_ordinary_rate_movements_pass_both_tiers(workspace: Workspace) -> None:
    """Rates 2.9% up or down are just inside the warning.

    The currencies' levels are far apart, so this also fails if one currency is ever compared
    with another.
    """
    result = fx_result(workspace, rates(usd="95.6970", gbp="118.4620", eur="102.9000"))

    assert result.success
    assert result.statuses[FX_SCALE] == "pass"
    assert result.statuses[FX_BAND] == "pass"


@pytest.mark.parametrize(
    "published",
    [
        pytest.param(rates(jpy="0.5800"), id="the yen quoted per 1 instead of per 100"),
        pytest.param(rates(usd="9300.0000"), id="a rate a hundred times too large"),
        pytest.param(rates(usd="122.0000", gbp="93.0000"), id="dollar and pound swapped"),
        pytest.param(rates(eur="80.5800"), id="a fall of 21 percent"),
    ],
)
def test_a_move_beyond_twenty_percent_fails_and_keeps_it_out_of_gold(
    workspace: Workspace, published: FbilRates
) -> None:
    result = fx_result(workspace, published)

    assert result.failed() == {FX_SCALE}
    assert result.statuses[FX_BAND] == "warn"
    assert result.statuses["gld_fx_reference_rates"] == "skipped"


@pytest.mark.parametrize(
    "published",
    [
        pytest.param(rates(jpy="60.7840"), id="as large as the yen's largest real day, 4.8%"),
        pytest.param(rates(gbp="118.2180"), id="a fall of 3.1 percent"),
        pytest.param(rates(usd="110.6700"), id="a rise of 19 percent"),
        # Why this fault is not caught for certain: these two rates are close to each other.
        pytest.param(rates(usd="102.0000", eur="93.0000"), id="dollar and euro swapped"),
    ],
)
def test_a_large_but_possible_rate_move_only_warns(
    workspace: Workspace, published: FbilRates
) -> None:
    result = fx_result(workspace, published)

    assert result.success  # a warning does not stop the build
    assert result.statuses[FX_BAND] == "warn"
    assert result.statuses[FX_SCALE] == "pass"
    assert result.statuses["gld_fx_reference_rates"] == "success"


@pytest.mark.parametrize("number", range(1, 8))
def test_each_fbil_unit_change_case_of_the_benchmark_fails_the_build(
    workspace: Workspace, number: int
) -> None:
    """A fault the pipeline cannot see is one no benchmarked system could get right (D-76)."""
    corpus = Path(__file__).parents[3] / "benchmark" / "cases"
    (case,) = [c for c in load_cases(corpus) if c.id == f"fbil-unit-change-{number:03d}"]
    *usual, bad = days(4)
    for day in usual:
        workspace.store_fbil(workspace.fbil_table(day, rates()), trade_date=day)
    damaged = apply_fault(case, workspace.fbil_table(bad, rates()))
    assert damaged is not None
    workspace.store_fbil(damaged, trade_date=bad)

    result = workspace.build(*FX_CHAIN)

    assert result.failed() == {FX_SCALE}
    assert result.statuses["gld_fx_reference_rates"] == "skipped"


def test_a_move_across_a_weekend_is_judged_against_the_friday(workspace: Workspace) -> None:
    friday, monday = date(2026, 10, 16), date(2026, 10, 19)
    workspace.store_fbil(workspace.fbil_table(friday, rates()), trade_date=friday)
    workspace.store_fbil(workspace.fbil_table(monday, rates(jpy="0.5800")), trade_date=monday)

    result = workspace.build(*FX_CHAIN)

    assert result.failed() == {FX_SCALE}


def test_a_currencys_first_date_has_nothing_to_be_compared_with(workspace: Workspace) -> None:
    """A known gap: a wrong unit on the very first stored day passes."""
    store_rates(workspace, rates(jpy="0.5800"))

    result = workspace.build(*FX_CHAIN)

    assert result.success
    assert result.statuses[FX_SCALE] == "pass"


@pytest.mark.parametrize(("days_wrong", "caught"), [(3, True), (4, False)])
def test_a_wrong_unit_that_stays_is_caught_only_while_its_first_day_is_recent(
    workspace: Workspace, days_wrong: int, caught: bool
) -> None:
    """A known gap, shared with the price and NAV checks.

    Only the step into the wrong unit is a move, and only the latest three dates are judged.
    """
    result = fx_result(workspace, *[rates(jpy="0.5800")] * days_wrong)

    assert result.statuses[FX_SCALE] == ("fail" if caught else "pass")


def test_publishing_the_bad_day_correctly_again_clears_the_failure(workspace: Workspace) -> None:
    """Only a corrected file for the bad day clears it, not a good next day.

    The step back from one bad day is a move too.
    """
    early, late = 1_700_000_000.0, 1_700_003_600.0  # only the order of arrival matters
    stored = days(5)
    for day in stored:
        published = rates(jpy="0.5800") if day == stored[1] else rates()
        workspace.store_fbil(workspace.fbil_table(day, published), trade_date=day, arrived_at=early)

    # The bad day is four dates back; the step back up, three back, still fails.
    assert workspace.build(*FX_CHAIN).failed() == {FX_SCALE}

    workspace.store_fbil(
        workspace.fbil_table(stored[1], rates()), trade_date=stored[1], arrived_at=late
    )
    result = workspace.build(*FX_CHAIN)

    assert result.success
    assert result.statuses[FX_SCALE] == "pass"
