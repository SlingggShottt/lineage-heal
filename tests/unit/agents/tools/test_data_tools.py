"""FR-INV-02: raw schema, profile, sample and corporate action tools."""

import json
from dataclasses import replace
from datetime import date
from pathlib import Path

import duckdb
import pytest

from lineageheal.agents.tools import ToolContext, ToolRegistry, build_registry
from lineageheal.agents.tools.base import ToolResult
from lineageheal.agents.tools.data_access import RawFileReader, Warehouse
from lineageheal.ingestion.object_stores import LocalObjectStore
from lineageheal.ingestion.raw_zone import RawZone
from lineageheal.lineage.graph import EdgeKind, LineageEdge, LineageGraph, LineageNode, NodeKind
from lineageheal.lineage.service import LineageService

DAY = date(2026, 10, 15)
NEXT = date(2026, 10, 16)


@pytest.fixture
def zone(tmp_path: Path) -> RawZone:
    zone = RawZone(LocalObjectStore(tmp_path / "raw"))
    zone.put_if_absent(
        source="amfi", dataset="navall", trade_date=DAY, filename="a.txt",
        content=b"Scheme Code;NAV Name;Net Asset Value\n",
    )  # fmt: skip
    zone.put_if_absent(
        source="amfi", dataset="navall", trade_date=NEXT, filename="a.txt",
        content=b"Scheme Code;Scheme Name;Net Asset Value\n",
    )  # fmt: skip
    return zone


@pytest.fixture
def warehouse(tmp_path: Path) -> Warehouse:
    path = tmp_path / "w.duckdb"
    connection = duckdb.connect(str(path))
    connection.execute("create schema silver")
    connection.execute(
        "create table silver.slv_amfi__nav"
        " (nav_date date, scheme_code bigint, nav_inr decimal(18,4))"
    )
    connection.execute(
        "insert into silver.slv_amfi__nav values (date '2026-10-15', 1, 10.0),"
        " (date '2026-10-15', 2, 20.0), (date '2026-10-15', 3, null),"
        " (date '2026-10-16', 1, 1000.0), (date '2026-10-16', 2, 2000.0)"
    )
    connection.execute(
        "create table silver.slv_nse__corporate_actions (ex_date date, symbol varchar,"
        " series varchar, action_type varchar, subject varchar, cash_amount_inr decimal(18,4),"
        " other varchar)"
    )
    connection.execute(
        "insert into silver.slv_nse__corporate_actions values"
        " (date '2026-10-16', 'ABC', 'EQ', 'split', 'Face Value Split', null, 'x'),"
        " (date '2026-12-01', 'ABC', 'EQ', 'dividend', 'Dividend - Rs 5', 5, 'x'),"
        " (date '2026-10-16', 'OTHER', 'EQ', 'bonus', 'Bonus 1:1', null, 'x')"
    )
    connection.close()
    return Warehouse(path)


@pytest.fixture
def data_registry(context: ToolContext, zone: RawZone, warehouse: Warehouse) -> ToolRegistry:
    return build_registry(replace(context, raw_files=RawFileReader(zone), warehouse=warehouse))


def test_the_raw_schema_lists_the_published_columns(data_registry: ToolRegistry) -> None:
    result = data_registry.call(
        "get_raw_schema", {"source": "amfi", "dataset": "navall", "trade_date": "2026-10-15"}
    )

    assert result.ok
    assert result.payload["columns"] == ["Scheme Code", "NAV Name", "Net Asset Value"]


def reading(*columns: str) -> LineageService:
    """A graph in which a model reads these columns of the AMFI file, and its path."""
    file, read = "raw.amfi.navall", ("filename", "trade_date", *columns)
    nodes = [LineageNode(file, name, NodeKind.RAW) for name in ("*", *read)]
    nodes += [LineageNode("brz_amfi__navall", f"c{i}", NodeKind.MODEL) for i in range(len(read))]
    edges = [
        LineageEdge(f"{file}.{name}", f"brz_amfi__navall.c{i}", EdgeKind.DIRECT)
        for i, name in enumerate(read)
    ]
    return LineageService(LineageGraph("v1", tuple(nodes), tuple(edges)))


def schema_of(
    context: ToolContext, zone: RawZone, lineage: LineageService, day: date
) -> ToolResult:
    registry = build_registry(replace(context, lineage=lineage, raw_files=RawFileReader(zone)))
    return registry.call(
        "get_raw_schema", {"source": "amfi", "dataset": "navall", "trade_date": day.isoformat()}
    )


def test_a_column_the_models_read_that_the_file_lacks_is_named_before_all_else(
    context: ToolContext, zone: RawZone
) -> None:
    """Left to compare the two lists itself, a model missed a renamed column (LH-125)."""
    lineage = reading("Scheme Code", "NAV Name", "Net Asset Value")

    result = schema_of(context, zone, lineage, NEXT)

    assert result.payload["missing_columns"] == ["NAV Name"]
    # Older evidence is shown cut short, so the finding has to lead.
    assert next(iter(result.payload)) == "missing_columns"


@pytest.mark.parametrize(
    "columns",
    [("Scheme Code", "NAV Name", "Net Asset Value"), ("SCHEME CODE", "net asset value")],
    ids=["as published", "capitals differ"],
)
def test_nothing_is_missing_when_the_database_would_find_every_column(
    context: ToolContext, zone: RawZone, columns: tuple[str, ...]
) -> None:
    result = schema_of(context, zone, reading(*columns), DAY)

    # `filename` and `trade_date` are read too, and are in no file.
    assert result.payload["missing_columns"] == []


def reading_either_name() -> LineageService:
    """A bronze model that reads the NAV under its old and new names, as a fix does (LH-128)."""
    file, label = "raw.amfi.navall", "raw.amfi.navall.NAV | raw.amfi.navall.Net Asset Value"
    nodes = [LineageNode(file, name, NodeKind.RAW) for name in ("Scheme Code", "NAV")]
    nodes += [LineageNode(file, "Net Asset Value", NodeKind.RAW)]
    nodes += [LineageNode("brz_amfi__navall", name, NodeKind.MODEL) for name in ("c", "nav")]
    edges = [
        LineageEdge(f"{file}.Scheme Code", "brz_amfi__navall.c", EdgeKind.TRANSFORM),
        LineageEdge(f"{file}.NAV", "brz_amfi__navall.nav", EdgeKind.TRANSFORM, False, label),
        LineageEdge(
            f"{file}.Net Asset Value", "brz_amfi__navall.nav", EdgeKind.TRANSFORM, False, label
        ),
    ]
    return LineageService(LineageGraph("v1", tuple(nodes), tuple(edges)))


@pytest.mark.parametrize(
    ("header", "missing"),
    [
        (b"Scheme Code;Net Asset Value\n", []),
        (b"Scheme Code;NAV\n", []),
        (b"Scheme Code;Price\n", ["NAV or Net Asset Value"]),
    ],
    ids=["old name", "new name", "neither"],
)
def test_a_column_read_under_two_names_is_missing_only_when_both_are(
    context: ToolContext, zone: RawZone, header: bytes, missing: list[str]
) -> None:
    later = date(2026, 10, 19)
    zone.put_if_absent(
        source="amfi", dataset="navall", trade_date=later, filename="a.txt", content=header
    )

    result = schema_of(context, zone, reading_either_name(), later)

    assert result.payload["missing_columns"] == missing


def test_not_knowing_what_is_read_is_not_reported_as_nothing_missing(
    context: ToolContext, zone: RawZone
) -> None:
    result = schema_of(context, zone, reading(), DAY)

    assert result.ok
    assert result.payload["missing_columns"] is None


def test_a_renamed_column_shows_as_removed_and_added(data_registry: ToolRegistry) -> None:
    result = data_registry.call(
        "compare_schemas",
        {"source": "amfi", "dataset": "navall", "date_a": "2026-10-15", "date_b": "2026-10-16"},
    )

    assert result.payload["removed"] == ["NAV Name"]
    assert result.payload["added"] == ["Scheme Name"]
    assert result.payload["identical"] is False
    assert result.payload["reordered"] is False


def test_the_profile_counts_nulls_and_keeps_decimals_exact(data_registry: ToolRegistry) -> None:
    result = data_registry.call(
        "profile_column",
        {"model": "slv_amfi__nav", "column": "nav_inr", "trade_date": "2026-10-15"},
    )

    assert result.payload["rows"] == 3
    assert result.payload["nulls"] == 1
    assert result.payload["null_share"] == pytest.approx(1 / 3, abs=1e-6)
    assert result.payload["min"] == "10.0000"
    assert result.payload["max"] == "20.0000"
    assert result.payload["type"] == "DECIMAL(18,4)"


def test_comparing_profiles_shows_a_hundredfold_unit_change(data_registry: ToolRegistry) -> None:
    result = data_registry.call(
        "compare_profiles",
        {
            "model": "slv_amfi__nav",
            "column": "nav_inr",
            "date_a": "2026-10-15",
            "date_b": "2026-10-16",
        },
    )

    change = result.payload["change"]
    assert change["mean_ratio"] == pytest.approx(100)
    assert change["max_ratio"] == pytest.approx(100)
    assert change["rows_ratio"] == pytest.approx(2 / 3, abs=1e-6)


def test_a_column_that_is_not_numeric_has_no_mean(data_registry: ToolRegistry) -> None:
    result = data_registry.call(
        "profile_column", {"model": "slv_nse__corporate_actions", "column": "symbol"}
    )

    assert result.payload["mean"] is None
    assert result.payload["distinct"] == 2


def test_sampling_is_capped_filtered_and_limited_to_the_columns_asked_for(
    data_registry: ToolRegistry,
) -> None:
    result = data_registry.call(
        "sample_rows",
        {
            "model": "slv_amfi__nav",
            "columns": ["scheme_code"],
            "match_column": "scheme_code",
            "match_value": "1",
        },
    )

    assert result.payload["rows"] == [{"scheme_code": 1}, {"scheme_code": 1}]
    assert result.payload["limit"] == 10


def test_a_match_column_needs_a_value(data_registry: ToolRegistry) -> None:
    result = data_registry.call(
        "sample_rows", {"model": "slv_amfi__nav", "match_column": "scheme_code"}
    )

    assert not result.ok
    assert "go together" in result.payload["error"]


def test_corporate_actions_near_a_date_are_listed_for_that_symbol_only(
    data_registry: ToolRegistry,
) -> None:
    result = data_registry.call(
        "get_corporate_actions", {"symbol": "ABC", "trade_date": "2026-10-15"}
    )

    (action,) = result.payload["actions"]
    assert action["action_type"] == "split"
    assert action["ex_date"] == date(2026, 10, 16)
    assert "other" not in action


def test_a_model_name_with_sql_is_refused_before_it_runs(data_registry: ToolRegistry) -> None:
    result = data_registry.call(
        "profile_column", {"model": "slv_amfi__nav; drop table x", "column": "nav_inr"}
    )

    assert not result.ok
    assert "model" in result.payload["error"]


def test_unknown_models_and_columns_come_back_as_errors(data_registry: ToolRegistry) -> None:
    missing = data_registry.call("profile_column", {"model": "nope", "column": "x"})
    bad_column = data_registry.call("profile_column", {"model": "slv_amfi__nav", "column": "nope"})

    assert not missing.ok
    assert "no table named" in missing.payload["error"]
    assert "Columns: nav_date" in bad_column.payload["error"]


def test_a_day_filter_needs_a_date_column(
    data_registry: ToolRegistry, warehouse: Warehouse, tmp_path: Path
) -> None:
    connection = duckdb.connect(str(tmp_path / "w.duckdb"))
    connection.execute("create table silver.plain (x int)")
    connection.close()

    result = data_registry.call(
        "profile_column", {"model": "plain", "column": "x", "trade_date": "2026-10-15"}
    )

    assert "no date column" in result.payload["error"]


def test_tools_without_data_say_so(context: ToolContext) -> None:
    registry = build_registry(context)

    raw = registry.call(
        "get_raw_schema", {"source": "amfi", "dataset": "navall", "trade_date": "2026-10-15"}
    )
    table = registry.call("profile_column", {"model": "m", "column": "c"})

    assert "No raw zone" in raw.payload["error"]
    assert "No warehouse" in table.payload["error"]


def test_every_data_tool_is_registered_with_a_strict_schema(data_registry: ToolRegistry) -> None:
    names = {
        "get_raw_schema",
        "compare_schemas",
        "profile_column",
        "compare_profiles",
        "sample_rows",
        "get_corporate_actions",
    }

    assert names <= set(data_registry.names)
    for spec in data_registry.specifications():
        if spec["name"] in names:
            assert spec["parameters"]["additionalProperties"] is False
    assert json.dumps(data_registry.specifications())


# --- the dates a model holds (LH-124) ----------------------------------------------------------


def make_table(warehouse: Warehouse, columns: str, rows: str, *, name: str = "extra") -> None:
    connection = duckdb.connect(str(warehouse._path))  # the reader itself opens read-only
    connection.execute(f"create table silver.{name} ({columns})")
    connection.execute(f"insert into silver.{name} values {rows}")  # noqa: S608 - test data
    connection.close()


def test_the_dates_of_a_model_come_newest_first_with_their_row_counts(
    data_registry: ToolRegistry,
) -> None:
    result = data_registry.call("get_data_dates", {"model": "slv_amfi__nav"})

    assert result.ok
    assert result.payload["date_column"] == "nav_date"
    assert result.payload["dates_in_table"] == 2
    assert result.payload["dates"] == [
        {"date": "2026-10-16", "rows": 2},
        {"date": "2026-10-15", "rows": 3},
    ]


def test_dates_with_blanks_in_the_failing_column_come_first(data_registry: ToolRegistry) -> None:
    result = data_registry.call("get_data_dates", {"model": "slv_amfi__nav", "column": "nav_inr"})

    assert result.payload["dates"] == [
        {"date": "2026-10-15", "rows": 3, "blank": 1},
        {"date": "2026-10-16", "rows": 2, "blank": 0},
    ]


def test_the_dates_lead_the_answer_so_they_survive_being_cut_short(
    data_registry: ToolRegistry,
) -> None:
    result = data_registry.call("get_data_dates", {"model": "slv_amfi__nav", "column": "nav_inr"})

    assert next(iter(result.payload)) == "dates"


def test_a_bronze_model_is_dated_by_its_files_and_counts_each_days_versions(
    data_registry: ToolRegistry, warehouse: Warehouse
) -> None:
    """The date inside the file may be what is broken; the file's own trade date cannot be."""
    make_table(
        warehouse,
        "nav_date date, nav_inr decimal(18,4), _trade_date date, _source_file varchar",
        "(null, 1, date '2026-10-16', 'first'), (null, null, date '2026-10-16', 'second'),"
        " (null, 1, date '2026-10-15', 'older')",
    )

    result = data_registry.call("get_data_dates", {"model": "extra", "column": "nav_inr"})

    assert result.payload["date_column"] == "_trade_date"
    assert result.payload["dates"] == [
        {"date": "2026-10-16", "rows": 2, "blank": 1, "files": 2},
        {"date": "2026-10-15", "rows": 1, "blank": 0, "files": 1},
    ]


@pytest.mark.parametrize("column", ["rate_date", "as_of_date", "summary_date"])
def test_the_other_layers_date_columns_are_recognised(
    data_registry: ToolRegistry, warehouse: Warehouse, column: str
) -> None:
    make_table(warehouse, f"{column} date", "(date '2026-10-15')")

    result = data_registry.call("get_data_dates", {"model": "extra"})

    assert result.payload["date_column"] == column


def test_only_the_first_dates_are_listed_and_the_rest_are_counted(
    data_registry: ToolRegistry, warehouse: Warehouse
) -> None:
    rows = ", ".join(f"(date '2026-09-{day:02d}')" for day in range(1, 26))
    make_table(warehouse, "price_date date", rows)

    result = data_registry.call("get_data_dates", {"model": "extra"})

    assert [d["date"] for d in result.payload["dates"]][:2] == ["2026-09-25", "2026-09-24"]
    assert len(result.payload["dates"]) == 10
    assert result.payload["dates_in_table"] == 25


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"model": "nothing_here"}, "no table named"),
        ({"model": "slv_amfi__nav", "column": "nope"}, "has no column 'nope'"),
        ({"model": "extra"}, "has no date column"),
    ],
)
def test_the_dates_lookup_answers_with_an_error_it_can_act_on(
    data_registry: ToolRegistry, warehouse: Warehouse, arguments: dict[str, str], message: str
) -> None:
    make_table(warehouse, "symbol varchar", "('ABC')")

    result = data_registry.call("get_data_dates", arguments)

    assert not result.ok
    assert message in result.content
