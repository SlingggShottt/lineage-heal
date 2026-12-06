"""FR-WH-01 and FR-WH-04: bronze models read stored files and their tests catch faults.

Each test stores a file in a temporary raw zone, runs `dbt build` for one model and inspects
which models and tests passed (the shared machinery is in conftest.py). Damaged files are
often stored as a second version of the same trade date, the way a bad republication would
arrive.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from lineageheal.benchmark.faults import AMFI_FAULTS

if TYPE_CHECKING:
    from conftest import Workspace

REPO_ROOT = Path(__file__).parents[3]
DBT_DIR = REPO_ROOT / "dbt"
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "amfi" / "navall_history_2026-10-15_sample.txt"
AMFI_MODEL = "brz_amfi__navall"
NSE_MODEL = "brz_nse__cm_bhavcopy"
TRADE_DATE = date(2026, 10, 15)
NAV_TEST = "not_null_brz_amfi__navall_nav_inr"

NSE_DIR = REPO_ROOT / "tests" / "fixtures" / "nse"
NSE_FIXTURE = NSE_DIR / "cm_bhavcopy_udiff_2024-07-05_sample.csv"
NSE_OLD_FORMAT_FIXTURE = NSE_DIR / "cm_bhavcopy_old_2024-07-05_sample.csv"
NSE_TRADE_DATE = date(2024, 7, 5)
NSE_FILENAME = "BhavCopy_NSE_CM_0_0_0_20240705_F_0000.csv"

MASTER_MODEL = "brz_nse__security_master"
ACTIONS_MODEL = "brz_nse__corporate_actions"
REFERENCE_DATE = date(2026, 10, 16)
MASTER_FIXTURE = NSE_DIR / "security_master_sample.csv"
ACTIONS_FIXTURE = NSE_DIR / "corporate_actions_sample.json"


def healthy_report() -> bytes:
    return FIXTURE.read_bytes()


def data_row_count(report: bytes) -> int:
    """Count lines with eight fields that start with a scheme code (not the header)."""
    return sum(
        1
        for line in report.split(b"\r\n")
        if line.count(b";") == 7 and line.split(b";")[0].isdigit()
    )


def test_a_healthy_report_builds_and_every_test_passes(workspace: Workspace) -> None:
    workspace.store_amfi(healthy_report())

    result = workspace.build(AMFI_MODEL)

    assert result.success
    assert result.failed() == set()
    assert result.statuses["brz_amfi__navall"] == "success"


def test_only_data_rows_are_kept_and_they_are_typed(workspace: Workspace) -> None:
    report = healthy_report()
    workspace.store_amfi(report)

    result = workspace.build(AMFI_MODEL)

    (count,) = result.query("select count(*) from bronze.brz_amfi__navall")[0]
    assert count == data_row_count(report)
    row = result.query(
        "select scheme_code, plan_name, isin_div_reinvestment, nav_inr, nav_date "
        "from bronze.brz_amfi__navall where scheme_code = 148921"
    )[0]
    assert row == (148921, "Direct Plan", None, Decimal("21.8600"), date(2026, 10, 15))


# What each injectable fault should trip when it is the only version of the report.
EXPECTED_FAILURES = {
    "blank-nav": {NAV_TEST},
    "negative-nav": {"non_negative_brz_amfi__navall_nav_inr"},
    "duplicate-row": {"unique_combination_brz_amfi__navall_scheme_code__nav_date___source_file"},
    "wrong-date": {"assert_brz_amfi__navall_dates_match_their_report"},
    "rename-column": {"brz_amfi__navall"},  # the model itself fails; its tests are skipped
}


def test_every_injectable_fault_has_an_expected_check() -> None:
    assert set(EXPECTED_FAILURES) == set(AMFI_FAULTS)


@pytest.mark.parametrize("fault", sorted(AMFI_FAULTS))
def test_each_injectable_fault_is_caught_by_the_expected_check(
    workspace: Workspace, fault: str
) -> None:
    workspace.store_amfi(AMFI_FAULTS[fault].apply(healthy_report()))

    result = workspace.build(AMFI_MODEL)

    assert not result.success
    assert result.failed() == EXPECTED_FAILURES[fault]


def test_a_bad_republication_is_caught_while_the_good_version_stays(
    workspace: Workspace,
) -> None:
    report = healthy_report()
    workspace.store_amfi(report)
    workspace.store_amfi(AMFI_FAULTS["blank-nav"].apply(report))

    result = workspace.build(AMFI_MODEL)

    assert result.failed() == {NAV_TEST}
    (rows, missing) = result.query(
        "select count(*), count(*) filter (where nav_inr is null) from bronze.brz_amfi__navall"
    )[0]
    assert rows == 2 * data_row_count(report)
    assert missing == 1


def test_a_renamed_column_in_a_republished_report_shows_up_as_missing_navs(
    workspace: Workspace,
) -> None:
    """Files merge by column name, so the drift appears as null NAVs, not a failed model.

    With a healthy version present the model still builds; the renamed column is just
    empty for the damaged version's rows.
    """
    report = healthy_report()
    workspace.store_amfi(report)
    workspace.store_amfi(AMFI_FAULTS["rename-column"].apply(report))

    result = workspace.build(AMFI_MODEL)

    assert result.statuses["brz_amfi__navall"] == "success"
    assert result.failed() == {NAV_TEST}


def test_a_zero_nav_is_not_a_fault(workspace: Workspace) -> None:
    """AMFI publishes zero NAVs for segregated portfolios on ordinary days."""
    workspace.store_amfi(healthy_report().replace(b";21.86;", b";0;"))

    assert workspace.build(AMFI_MODEL).success


def test_a_nav_published_as_not_available_is_not_a_fault(workspace: Workspace) -> None:
    """AMFI wrote `N.A.` for four SBI fund-of-fund plans on 14 October 2024 (LH-135)."""
    workspace.store_amfi(healthy_report().replace(b";21.86;", b";N.A.;"))

    result = workspace.build(AMFI_MODEL)

    assert result.success
    assert result.query(
        "select scheme_code, nav_inr from bronze.brz_amfi__navall where nav_not_available"
    ) == [(148921, None)]


@pytest.mark.parametrize("text", [b"", b"NA", b"n.a."])
def test_a_blank_or_any_other_text_is_still_a_missing_nav(
    workspace: Workspace, text: bytes
) -> None:
    workspace.store_amfi(healthy_report().replace(b";21.86;", b";" + text + b";"))

    assert NAV_TEST in workspace.build(AMFI_MODEL).failed()


def test_an_unparseable_date_is_caught_as_a_missing_value(workspace: Workspace) -> None:
    workspace.store_amfi(healthy_report().replace(b"15-Oct-2026", b"2026-10-15"))

    result = workspace.build(AMFI_MODEL)

    assert "not_null_brz_amfi__navall_nav_date" in result.failed()


def test_a_renamed_column_breaks_the_model_and_skips_what_depends_on_it(
    workspace: Workspace,
) -> None:
    """Schema drift surfaces in dbt: the model fails, so its tests cannot vouch for the data."""
    workspace.store_amfi(AMFI_FAULTS["rename-column"].apply(healthy_report()))

    result = workspace.build(AMFI_MODEL)

    assert result.statuses["brz_amfi__navall"] == "error"
    assert result.statuses[NAV_TEST] == "skipped"


def test_an_added_column_is_tolerated(workspace: Workspace) -> None:
    workspace.store_amfi(healthy_report().replace(b";Date\r\n", b";Date;Extra\r\n", 1))

    assert workspace.build(AMFI_MODEL).success


# --- NSE bhavcopy -------------------------------------------------------------------------

NSE_RANGE_TEST = "assert_brz_nse__cm_bhavcopy_prices_within_day_range"
NSE_DATE_TEST = "assert_brz_nse__cm_bhavcopy_dates_match_their_file"
NSE_TRADED_PRICE_TEST = "assert_brz_nse__cm_bhavcopy_traded_instruments_have_a_price"
NSE_UNIQUE_TEST = "unique_combination_brz_nse__cm_bhavcopy_trade_date__symbol__series___source_file"
NSE_CLOSE_NULL_TEST = "not_null_brz_nse__cm_bhavcopy_close_price_inr"
NSE_CLOSE_NEGATIVE_TEST = "non_negative_brz_nse__cm_bhavcopy_close_price_inr"
NSE_ISIN_NULL_TEST = "not_null_brz_nse__cm_bhavcopy_isin"


def healthy_bhavcopy() -> bytes:
    return NSE_FIXTURE.read_bytes()


def reliance_row(csv_content: bytes) -> bytes:
    return next(line for line in csv_content.split(b"\n") if b",RELIANCE,EQ," in line)


def test_a_healthy_bhavcopy_builds_and_every_test_passes(workspace: Workspace) -> None:
    workspace.store_nse(healthy_bhavcopy())

    result = workspace.build(NSE_MODEL)

    assert result.success
    assert result.failed() == set()
    assert result.statuses[NSE_MODEL] == "success"


def test_bhavcopy_rows_are_typed_and_renamed(workspace: Workspace) -> None:
    workspace.store_nse(healthy_bhavcopy())

    result = workspace.build(NSE_MODEL)

    (count,) = result.query("select count(*) from bronze.brz_nse__cm_bhavcopy")[0]
    assert count == 7
    row = result.query(
        "select instrument_id, series, isin, instrument_name, open_price_inr, high_price_inr, "
        "low_price_inr, close_price_inr, last_price_inr, prev_close_price_inr, "
        "settlement_price_inr, volume, turnover_inr, trades, trade_date "
        "from bronze.brz_nse__cm_bhavcopy where symbol = 'RELIANCE'"
    )[0]
    assert row == (
        2885,
        "EQ",
        "INE002A01018",
        "RELIANCE INDUSTRIES LTD",
        Decimal("3107.6500"),
        Decimal("3197.0000"),
        Decimal("3096.0000"),
        Decimal("3177.2500"),
        Decimal("3189.9000"),
        Decimal("3108.0500"),
        Decimal("3177.6500"),
        6134855,
        Decimal("19323716027.90"),
        261494,
        date(2024, 7, 5),
    )


@pytest.mark.parametrize(
    ("damage", "expected_failures"),
    [
        pytest.param(
            lambda c: c.replace(b"3197.00,3096.00,3177.25,", b"3197.00,3096.00,,"),
            {NSE_CLOSE_NULL_TEST},
            id="blank close price",
        ),
        pytest.param(
            lambda c: c.replace(b"3096.00,3177.25,", b"3096.00,-3177.25,"),
            {NSE_CLOSE_NEGATIVE_TEST, NSE_RANGE_TEST},
            id="negative close price",
        ),
        pytest.param(
            lambda c: c.replace(b"3197.00,3096.00,", b"3096.00,3197.00,"),
            {NSE_RANGE_TEST},
            id="high below low",
        ),
        pytest.param(
            lambda c: c.replace(b"INE002A01018", b""),
            {NSE_ISIN_NULL_TEST},
            id="blank ISIN",
        ),
        pytest.param(
            lambda c: c.replace(b"3107.65,3197.00,", b"3300.00,3197.00,"),
            {NSE_RANGE_TEST},
            id="open above high",
        ),
        pytest.param(
            lambda c: c.replace(b"3177.25,3189.90,", b"3177.25,3250.00,"),
            {NSE_RANGE_TEST},
            id="last price above high",
        ),
        pytest.param(
            lambda c: c.replace(
                b"3107.65,3197.00,3096.00,3177.25,3189.90,", b"0.00,0.00,0.00,0.00,0.00,"
            ),
            {NSE_TRADED_PRICE_TEST},
            id="prices zeroed but volume kept",
        ),
        pytest.param(
            lambda c: c.replace(reliance_row(c) + b"\n", (reliance_row(c) + b"\n") * 2),
            {NSE_UNIQUE_TEST},
            id="duplicated row",
        ),
        pytest.param(
            lambda c: c.replace(b"\n2024-07-05,", b"\n2024-07-04,"),
            {NSE_DATE_TEST},
            id="file for the wrong day",
        ),
        pytest.param(
            lambda c: c.replace(b"\n2024-07-05,", b"\n05-JUL-2024,"),
            {"not_null_brz_nse__cm_bhavcopy_trade_date"},
            id="old date format",
        ),
    ],
)
def test_each_bhavcopy_fault_is_caught_by_the_expected_check(
    workspace: Workspace, damage: Callable[[bytes], bytes], expected_failures: set[str]
) -> None:
    workspace.store_nse(damage(healthy_bhavcopy()))

    result = workspace.build(NSE_MODEL)

    assert not result.success
    assert result.failed() == expected_failures


def large_bhavcopy(instruments: int, *, close_above_high: int = 0) -> bytes:
    """A bhavcopy of many instruments, each a copy of RELIANCE under its own symbol.

    The first `close_above_high` of them close above their day's high (3300 against 3197).
    """
    header, *_ = healthy_bhavcopy().split(b"\n")
    template = reliance_row(healthy_bhavcopy())
    rows = []
    for index in range(instruments):
        row = template.replace(b",RELIANCE,EQ,", f",SYM{index:04d},EQ,".encode())
        if index < close_above_high:
            row = row.replace(b"3177.25,3189.90,", b"3300.00,3189.90,")
        rows.append(row)
    return b"\n".join([header, *rows]) + b"\n"


def test_one_odd_price_in_a_large_file_is_real_data_and_does_not_fail_the_build(
    workspace: Workspace,
) -> None:
    """Over 13 weeks of real data exactly one row in 224,156 broke the range rule."""
    workspace.store_nse(large_bhavcopy(400, close_above_high=1))

    result = workspace.build(NSE_MODEL)

    assert result.success
    assert result.statuses[NSE_RANGE_TEST] == "pass"


def test_the_range_rule_tolerates_up_to_half_a_percent_of_a_file(workspace: Workspace) -> None:
    workspace.store_nse(large_bhavcopy(200, close_above_high=1))  # exactly 0.5%

    assert workspace.build(NSE_MODEL).statuses[NSE_RANGE_TEST] == "pass"


def test_just_over_half_a_percent_of_a_file_out_of_range_fails_it(workspace: Workspace) -> None:
    workspace.store_nse(large_bhavcopy(199, close_above_high=1))  # 0.503%

    result = workspace.build(NSE_MODEL)

    assert result.failed() == {NSE_RANGE_TEST}


def test_damaged_prices_across_a_large_file_fail_it(workspace: Workspace) -> None:
    workspace.store_nse(large_bhavcopy(400, close_above_high=40))

    assert workspace.build(NSE_MODEL).failed() == {NSE_RANGE_TEST}


def test_a_high_price_scaled_alone_fails_the_range_rule(workspace: Workspace) -> None:
    """A high a thousand times too large stays above every other price (LH-143).

    Only the width of the day's range shows it: no real row had a high above twice its low in
    more than one row of a file from January 2024 to November 2026.
    """
    rows = list(csv.DictReader(io.StringIO(healthy_bhavcopy().decode())))
    for row in rows:
        if row["HghPric"]:
            row["HghPric"] = str(Decimal(row["HghPric"]) * 1000)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    workspace.store_nse(out.getvalue().encode())

    assert workspace.build(NSE_MODEL).failed() == {NSE_RANGE_TEST}


def trailing_comma_layout(csv_content: bytes) -> bytes:
    """The layout NSE served from 1 January to 20 June 2024: a header with one field too many.

    The header ends in a comma and names the reserved columns Rsvd01 to Rsvd04, while every row
    has the usual 34 fields.
    """
    header, rest = csv_content.split(b"\n", 1)
    assert header.endswith(b",Rsvd1,Rsvd2,Rsvd3,Rsvd4")
    return (
        header.replace(b",Rsvd1,Rsvd2,Rsvd3,Rsvd4", b",Rsvd01,Rsvd02,Rsvd03,Rsvd04,") + b"\n" + rest
    )


def test_a_bhavcopy_with_the_early_2024_header_is_read_in_full(workspace: Workspace) -> None:
    """Without null_padding DuckDB cannot even find the columns of such a file."""
    workspace.store_nse(trailing_comma_layout(healthy_bhavcopy()))

    result = workspace.build(NSE_MODEL)

    assert result.success
    assert result.failed() == set()
    assert result.query(
        "select count(*), count(symbol), count(trade_date) from bronze.brz_nse__cm_bhavcopy"
    ) == [(7, 7, 7)]


def test_files_of_both_layouts_read_together_without_losing_a_single_value(
    workspace: Workspace,
) -> None:
    """Mixed, the early file's every column used to come back NULL: 316,322 rows on real data."""
    early = trailing_comma_layout(healthy_bhavcopy())
    later = healthy_bhavcopy().replace(b"2024-07-05", b"2024-07-06")
    workspace.store_nse(early)
    workspace.store_nse(later, trade_date=date(2024, 7, 6))

    result = workspace.build(NSE_MODEL)

    assert result.success
    assert result.failed() == set()
    assert result.query(
        "select _trade_date, count(*), count(symbol) from bronze.brz_nse__cm_bhavcopy "
        "group by 1 order by 1"
    ) == [(date(2024, 7, 5), 7, 7), (date(2024, 7, 6), 7, 7)]


def test_a_renamed_price_column_breaks_the_model(workspace: Workspace) -> None:
    """The schema-drift case from the benchmark spec: ClsPric renamed to ClosePrice."""
    workspace.store_nse(healthy_bhavcopy().replace(b",ClsPric,", b",ClosePrice,"))

    result = workspace.build(NSE_MODEL)

    assert result.statuses[NSE_MODEL] == "error"
    assert NSE_CLOSE_NULL_TEST not in result.failed()
    assert result.statuses[NSE_CLOSE_NULL_TEST] == "skipped"


def test_the_pre_july_2024_format_is_rejected(workspace: Workspace) -> None:
    """NSE's real old-format file, stored where UDiFF is expected, breaks the model."""
    workspace.store_nse(NSE_OLD_FORMAT_FIXTURE.read_bytes())

    result = workspace.build(NSE_MODEL)

    assert not result.success
    assert result.statuses[NSE_MODEL] == "error"


def test_the_old_format_next_to_a_healthy_file_shows_up_as_missing_values(
    workspace: Workspace,
) -> None:
    workspace.store_nse(healthy_bhavcopy())
    workspace.store_nse(NSE_OLD_FORMAT_FIXTURE.read_bytes())

    result = workspace.build(NSE_MODEL)

    assert not result.success
    assert "not_null_brz_nse__cm_bhavcopy_symbol" in result.failed()


def test_an_added_bhavcopy_column_is_tolerated(workspace: Workspace) -> None:
    header, *rows = healthy_bhavcopy().rstrip(b"\n").split(b"\n")
    widened = b"\n".join([header + b",Extra", *(row + b",x" for row in rows)]) + b"\n"
    workspace.store_nse(widened)

    assert workspace.build(NSE_MODEL).success


# --- NSE security master -----------------------------------------------------------------

MASTER_UNIQUE_ID_TEST = "unique_combination_brz_nse__security_master_instrument_id___source_file"
MASTER_UNIQUE_SYMBOL_TEST = (
    "unique_combination_brz_nse__security_master_symbol__series___source_file"
)


def healthy_master() -> bytes:
    return MASTER_FIXTURE.read_bytes()


def edit_master(content: bytes, symbol: str, edit: Callable[[dict[str, str]], None]) -> bytes:
    """Change one instrument's row (by symbol, series EQ) and write the CSV back."""
    reader = csv.DictReader(content.decode("utf-8").splitlines())
    fieldnames = list(reader.fieldnames or [])
    rows = list(reader)
    for row in rows:
        if row["TckrSymb"] == symbol and row["SctySrs"] == "EQ":
            edit(row)
    out = _StringLines()
    writer = csv.DictWriter(out, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.text().encode("utf-8")


class _StringLines:
    """A write target for csv that collects the text."""

    def __init__(self) -> None:
        self._parts: list[str] = []

    def write(self, text: str) -> int:
        self._parts.append(text)
        return len(text)

    def text(self) -> str:
        return "".join(self._parts)


def sets(**values: str) -> Callable[[dict[str, str]], None]:
    def edit(row: dict[str, str]) -> None:
        row.update(values)

    return edit


def test_untouched_master_survives_the_edit_helper() -> None:
    """Guards the helper: with no change it must reproduce the published bytes."""
    original = healthy_master()

    assert edit_master(original, "RELIANCE", sets()) == original


def test_a_healthy_security_master_builds_and_every_test_passes(workspace: Workspace) -> None:
    workspace.store_security_master(healthy_master())

    result = workspace.build(MASTER_MODEL)

    assert result.success
    assert result.failed() == set()


def test_security_master_rows_are_typed_and_dates_are_decoded(workspace: Workspace) -> None:
    workspace.store_security_master(healthy_master())

    result = workspace.build(MASTER_MODEL)

    (count,) = result.query("select count(*) from bronze.brz_nse__security_master")[0]
    assert count == 7
    row = result.query(
        "select instrument_id, series, instrument_name, isin, board_lot_qty, par_value_paise, "
        "issued_capital_shares, issue_date, listing_date "
        "from bronze.brz_nse__security_master where symbol = 'RELIANCE'"
    )[0]
    assert row == (
        2885,
        "EQ",
        "RELIANCE INDUSTRIES LTD",
        "INE002A01018",
        1,
        Decimal("1000.00"),
        Decimal("13532538722"),
        date(1980, 1, 1) + timedelta(days=467424000 // 86400),
        date(1995, 11, 29),
    )


def test_an_unset_listing_date_is_null_not_the_1980_epoch(workspace: Workspace) -> None:
    workspace.store_security_master(edit_master(healthy_master(), "TCS", sets(ListgDt="0")))

    result = workspace.build(MASTER_MODEL)

    assert result.success
    assert result.query(
        "select listing_date from bronze.brz_nse__security_master where symbol = 'TCS'"
    ) == [(None,)]


@pytest.mark.parametrize(
    ("symbol", "edit", "expected_failures"),
    [
        pytest.param(
            "RELIANCE",
            sets(TckrSymb=""),
            {"not_null_brz_nse__security_master_symbol"},
            id="blank symbol",
        ),
        pytest.param(
            "RELIANCE",
            sets(FinInstrmId="not-a-number"),
            {"not_null_brz_nse__security_master_instrument_id"},
            id="unreadable instrument id",
        ),
        pytest.param(
            "RELIANCE",
            sets(NewBrdLotQty="-1"),
            {"non_negative_brz_nse__security_master_board_lot_qty"},
            id="negative lot size",
        ),
        pytest.param(
            "RELIANCE",
            sets(ParVal=""),
            {"not_null_brz_nse__security_master_par_value_paise"},
            id="missing par value",
        ),
    ],
)
def test_each_security_master_fault_is_caught_by_the_expected_check(
    workspace: Workspace,
    symbol: str,
    edit: Callable[[dict[str, str]], None],
    expected_failures: set[str],
) -> None:
    workspace.store_security_master(edit_master(healthy_master(), symbol, edit))

    result = workspace.build(MASTER_MODEL)

    assert not result.success
    assert result.failed() == expected_failures


def test_a_duplicated_instrument_is_caught_by_both_uniqueness_checks(
    workspace: Workspace,
) -> None:
    lines = healthy_master().decode("utf-8").splitlines()
    reliance = next(line for line in lines if ",RELIANCE,EQ," in line)
    workspace.store_security_master(("\n".join([*lines, reliance]) + "\n").encode("utf-8"))

    result = workspace.build(MASTER_MODEL)

    assert result.failed() == {MASTER_UNIQUE_ID_TEST, MASTER_UNIQUE_SYMBOL_TEST}


def test_a_renamed_security_master_column_breaks_the_model(workspace: Workspace) -> None:
    workspace.store_security_master(healthy_master().replace(b",TckrSymb,", b",Ticker,", 1))

    result = workspace.build(MASTER_MODEL)

    assert result.statuses[MASTER_MODEL] == "error"
    assert result.statuses["not_null_brz_nse__security_master_symbol"] == "skipped"


def test_an_added_security_master_column_is_tolerated(workspace: Workspace) -> None:
    header, *rows = healthy_master().rstrip(b"\n").split(b"\n")
    widened = b"\n".join([header + b",Extra", *(row + b",x" for row in rows)]) + b"\n"
    workspace.store_security_master(widened)

    assert workspace.build(MASTER_MODEL).success


def test_par_value_switching_from_paise_to_rupees_is_invisible_to_bronze(
    workspace: Workspace,
) -> None:
    """A known limit of bronze, written down on purpose: the values stay valid numbers.

    NSE publishes par value in paise (1000 means Rs 10). A silent switch to rupees would shrink
    every value by 100 and still pass every bronze check. Silver catches it by comparing the
    master with corporate actions' face value, which is in rupees
    (assert_par_value_matches_corporate_action_face_value, tested in test_silver.py).
    """
    workspace.store_security_master(edit_master(healthy_master(), "RELIANCE", sets(ParVal="10")))

    result = workspace.build(MASTER_MODEL)

    assert result.success


# --- NSE corporate actions -----------------------------------------------------------------


def healthy_actions() -> list[dict[str, object]]:
    return json.loads(ACTIONS_FIXTURE.read_bytes())  # type: ignore[no-any-return]


def as_json(records: list[dict[str, object]]) -> bytes:
    return json.dumps(records).encode("utf-8")


def with_first(**changes: object) -> list[dict[str, object]]:
    records = healthy_actions()
    records[0].update(changes)
    return records


def test_healthy_corporate_actions_build_and_every_test_passes(workspace: Workspace) -> None:
    workspace.store_corporate_actions(as_json(healthy_actions()))

    result = workspace.build(ACTIONS_MODEL)

    assert result.success
    assert result.failed() == set()


def test_corporate_actions_are_typed_and_placeholders_become_null(workspace: Workspace) -> None:
    workspace.store_corporate_actions(as_json(healthy_actions()))

    result = workspace.build(ACTIONS_MODEL)

    (count,) = result.query("select count(*) from bronze.brz_nse__corporate_actions")[0]
    assert count == 4
    row = result.query(
        "select series, company_name, ex_date, record_date, book_closure_start_date, "
        "no_delivery_end_date, face_value_inr, indicator, subject like 'Face Value Split%' "
        "from bronze.brz_nse__corporate_actions where symbol = 'BANSALWIRE'"
    )[0]
    assert row == (
        "EQ",
        "Bansal Wire Industries Limited",
        date(2026, 10, 16),
        date(2026, 10, 16),
        None,
        None,
        Decimal("1.0000"),
        None,
        True,
    )


@pytest.mark.parametrize(
    ("records", "expected_failures"),
    [
        pytest.param(
            with_first(symbol=None),
            {"not_null_brz_nse__corporate_actions_symbol"},
            id="missing symbol",
        ),
        pytest.param(
            with_first(subject=None),
            {"not_null_brz_nse__corporate_actions_subject"},
            id="missing description",
        ),
        pytest.param(
            with_first(exDate="15-Oct-2026"),
            {"assert_brz_nse__corporate_actions_ex_dates_match_their_file"},
            id="ex-date for another day",
        ),
        pytest.param(
            with_first(exDate="2026-10-16"),
            {"not_null_brz_nse__corporate_actions_ex_date"},
            id="unreadable ex-date",
        ),
        pytest.param(
            with_first(faceVal="-1"),
            {"non_negative_brz_nse__corporate_actions_face_value_inr"},
            id="negative face value",
        ),
        pytest.param(
            [*healthy_actions(), healthy_actions()[0]],
            {"brz_nse__corporate_actions_one_row_per_action"},
            id="duplicated record",
        ),
    ],
)
def test_each_corporate_actions_fault_is_caught_by_the_expected_check(
    workspace: Workspace,
    records: list[dict[str, object]],
    expected_failures: set[str],
) -> None:
    workspace.store_corporate_actions(as_json(records))

    result = workspace.build(ACTIONS_MODEL)

    assert not result.success
    assert result.failed() == expected_failures


def rename_key(records: list[dict[str, object]], old: str, new: str) -> list[dict[str, object]]:
    return [{(new if key == old else key): value for key, value in r.items()} for r in records]


def test_a_renamed_corporate_actions_key_breaks_the_model(workspace: Workspace) -> None:
    workspace.store_corporate_actions(as_json(rename_key(healthy_actions(), "exDate", "exDt")))

    result = workspace.build(ACTIONS_MODEL)

    assert result.statuses[ACTIONS_MODEL] == "error"
    assert result.statuses["not_null_brz_nse__corporate_actions_ex_date"] == "skipped"


def test_a_change_of_letter_case_in_a_key_is_not_schema_drift(workspace: Workspace) -> None:
    """DuckDB matches column names without regard to case, so exDate and exdate are the same."""
    workspace.store_corporate_actions(as_json(rename_key(healthy_actions(), "exDate", "exdate")))

    assert workspace.build(ACTIONS_MODEL).success


def test_an_added_corporate_actions_key_is_tolerated(workspace: Workspace) -> None:
    records = [{**record, "extra": "x"} for record in healthy_actions()]
    workspace.store_corporate_actions(as_json(records))

    assert workspace.build(ACTIONS_MODEL).success


# --- FBIL reference rates -----------------------------------------------------------------

FBIL_MODEL = "brz_fbil__reference_rates"
FBIL_DAY = date(2026, 10, 15)
FBIL_DATE_TEST = "assert_brz_fbil__reference_rates_dates_match_their_file"
FBIL_UNIQUE_TEST = "unique_brz_fbil__reference_rates__source_file"
FBIL_USD_NULL_TEST = "not_null_brz_fbil__reference_rates_usd_inr"
FBIL_USD_POSITIVE_TEST = "positive_brz_fbil__reference_rates_usd_inr"
FBIL_DATE_NULL_TEST = "not_null_brz_fbil__reference_rates_rate_date"

# One day's row in the real markup, for tests that add rows to a file.
FBIL_ROW = (
    b"<tr>\r\n\t\t<td>15/10/2026</td><td>92.9699</td><td>121.9337</td>"
    b"<td>102.1504</td><td>58.4300</td>\r\n\t</tr>"
)


def add_fbil_row(table: bytes, row: bytes) -> bytes:
    return table.replace(b"\r\n</table>", row + b"\r\n</table>")


def test_a_healthy_fbil_file_builds_and_every_test_passes(workspace: Workspace) -> None:
    workspace.store_fbil()

    result = workspace.build(FBIL_MODEL)

    assert result.success
    assert result.failed() == set()
    assert result.statuses[FBIL_MODEL] == "success"


def test_fbil_rates_are_typed_and_renamed_and_come_from_the_staged_copy(
    workspace: Workspace,
) -> None:
    workspace.store_fbil()

    result = workspace.build(FBIL_MODEL)

    row = result.query(
        "select rate_date, usd_inr, gbp_inr, eur_inr, jpy_inr_per_100, _trade_date, _source_file "
        "from bronze.brz_fbil__reference_rates"
    )[0]
    assert row[:6] == (
        FBIL_DAY,
        Decimal("92.9699"),
        Decimal("121.9337"),
        Decimal("102.1504"),
        Decimal("58.4300"),
        FBIL_DAY,
    )
    source_file = str(row[6])
    assert "/staged/source=fbil/dataset=reference_rates/" in source_file
    assert source_file.endswith("__reference_rates_2026-10-15.csv")


def test_each_day_is_one_row_from_its_own_file(workspace: Workspace) -> None:
    days = [FBIL_DAY - timedelta(days=offset) for offset in range(3)]
    for day in days:
        workspace.store_fbil(trade_date=day)

    result = workspace.build(FBIL_MODEL)

    assert result.failed() == set()
    assert result.query(
        "select rate_date, _trade_date from bronze.brz_fbil__reference_rates order by 1"
    ) == [(day, day) for day in sorted(days)]


# What each kind of damage should trip, when it is the only version of the day's file.
FBIL_FAULTS: dict[str, tuple[Callable[[bytes], bytes], set[str]]] = {
    "blank rate": (lambda t: t.replace(b"<td>92.9699</td>", b"<td></td>"), {FBIL_USD_NULL_TEST}),
    "text for a rate": (
        lambda t: t.replace(b"<td>92.9699</td>", b"<td>n/a</td>"),
        {FBIL_USD_NULL_TEST},
    ),
    "negative rate": (
        lambda t: t.replace(b"<td>92.9699</td>", b"<td>-92.9699</td>"),
        {FBIL_USD_POSITIVE_TEST},
    ),
    "zero rate": (
        lambda t: t.replace(b"<td>92.9699</td>", b"<td>0</td>"),
        {FBIL_USD_POSITIVE_TEST},
    ),
    "a date format that changed": (
        lambda t: t.replace(b"15/10/2026", b"2026-10-15"),
        {FBIL_DATE_NULL_TEST},
    ),
    "another day's rates": (lambda t: t.replace(b"15/10/2026", b"14/10/2026"), {FBIL_DATE_TEST}),
    "the same day twice": (lambda t: add_fbil_row(t, FBIL_ROW), {FBIL_UNIQUE_TEST}),
    "a second day (a range came back)": (
        lambda t: add_fbil_row(t, FBIL_ROW.replace(b"15/10/2026", b"14/10/2026")),
        {FBIL_UNIQUE_TEST, FBIL_DATE_TEST},
    ),
}


@pytest.mark.parametrize("fault", sorted(FBIL_FAULTS))
def test_each_fbil_fault_is_caught_by_exactly_the_expected_checks(
    workspace: Workspace, fault: str
) -> None:
    damage, expected = FBIL_FAULTS[fault]
    workspace.store_fbil(damage(workspace.fbil_table(FBIL_DAY)))

    result = workspace.build(FBIL_MODEL)

    assert not result.success
    assert result.failed() == expected


def test_a_rate_in_the_wrong_unit_is_not_a_bronze_fault(workspace: Workspace) -> None:
    """The yen per unit instead of per 100 is positive and well formed, so bronze lets it by.

    Catching a value that is plausible in form but wrong in scale needs the rate's history, which
    the move check on the silver table reads (`implausible_fx_move`, test_domain_checks.py).
    """
    workspace.store_fbil(
        workspace.fbil_table(FBIL_DAY).replace(b"<td>58.4300</td>", b"<td>0.5843</td>")
    )

    assert workspace.build(FBIL_MODEL).success


def test_a_corrected_republication_adds_a_row_and_leaves_the_first_version(
    workspace: Workspace,
) -> None:
    workspace.store_fbil()
    workspace.store_fbil(
        workspace.fbil_table(FBIL_DAY, ("92.9700", "121.9337", "102.1504", "58.43"))
    )

    result = workspace.build(FBIL_MODEL)

    assert result.failed() == set()  # one row per file, so uniqueness still holds
    assert result.query(
        "select usd_inr from bronze.brz_fbil__reference_rates order by usd_inr"
    ) == [(Decimal("92.9699"),), (Decimal("92.9700"),)]


def test_a_renamed_fbil_column_breaks_the_model_and_skips_what_depends_on_it(
    workspace: Workspace,
) -> None:
    """Schema drift surfaces in dbt: the model fails, so its tests cannot vouch for the data."""
    workspace.store_fbil(workspace.fbil_table(FBIL_DAY).replace(b"USD (INR / 1 USD)", b"USD"))

    result = workspace.build(FBIL_MODEL)

    assert result.statuses[FBIL_MODEL] == "error"
    assert result.statuses[FBIL_USD_NULL_TEST] == "skipped"


def test_a_renamed_column_in_a_republished_file_shows_up_as_missing_rates(
    workspace: Workspace,
) -> None:
    """Files merge by column name, so next to a healthy version the drift appears as nulls."""
    workspace.store_fbil()
    workspace.store_fbil(workspace.fbil_table(FBIL_DAY).replace(b"USD (INR / 1 USD)", b"USD"))

    result = workspace.build(FBIL_MODEL)

    assert result.statuses[FBIL_MODEL] == "success"
    assert result.failed() == {FBIL_USD_NULL_TEST}


def test_an_added_fbil_column_is_tolerated(workspace: Workspace) -> None:
    table = workspace.fbil_table(FBIL_DAY)
    table = table.replace(
        b"<td>JPY (INR / 100 JPY)</td>", b"<td>JPY (INR / 100 JPY)</td><td>AED</td>"
    )
    table = table.replace(b"<td>58.4300</td>", b"<td>58.4300</td><td>25.3100</td>")
    workspace.store_fbil(table)

    assert workspace.build(FBIL_MODEL).success
