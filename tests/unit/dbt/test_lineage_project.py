"""FR-LIN-02, FR-DET-02: the lineage of the real dbt project is complete and exact.

A model that cannot be traced would silently become a table-level guess, so this test fails if
any edge of the real project is inferred.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from lineageheal.agents.detector.grouping import group_signals
from lineageheal.agents.investigator.search import frontier
from lineageheal.agents.tools import ToolContext, build_registry
from lineageheal.agents.tools.data_access import RawFileReader
from lineageheal.agents.wiring import REPO_ROOT
from lineageheal.benchmark.loader import load_cases
from lineageheal.core.signals import RunSummary, Severity, Signal, SignalKind
from lineageheal.ingestion.object_stores import LocalObjectStore
from lineageheal.ingestion.raw_zone import RawZone
from lineageheal.lineage.builder import build_lineage
from lineageheal.lineage.graph import LineageGraph
from lineageheal.lineage.service import LineageService


@pytest.fixture(scope="module")
def graph(compiled_manifest: dict[str, Any]) -> LineageGraph:
    return build_lineage(compiled_manifest)


def sources_of(graph: LineageGraph, target: str) -> dict[str, str]:
    return {e.source: e.kind.value for e in graph.edges if e.target == target}


def failed(model: str, column: str, check: str = "not_null") -> Signal:
    return Signal(
        kind=SignalKind.TEST_FAILED,
        severity=Severity.ERROR,
        run_id="r",
        detected_at=datetime(2026, 10, 16, tzinfo=UTC),
        name=f"{check}_{model}_{column}",
        check_type=check,
        models=(model,),
        model=model,
        column=column,
    )


def download_failed(source: str, dataset: str) -> Signal:
    return Signal(
        kind=SignalKind.INGESTION_ERROR,
        severity=Severity.ERROR,
        run_id="r",
        detected_at=datetime(2026, 10, 16, tzinfo=UTC),
        name=f"{source}/{dataset}/2026-10-15",
        check_type="ingestion",
    )


def test_no_model_falls_back_to_a_guess(graph: LineageGraph) -> None:
    assert [e for e in graph.edges if e.inferred] == []


def test_every_edge_joins_two_known_nodes(graph: LineageGraph) -> None:
    ids = {n.id for n in graph.nodes}
    assert [e for e in graph.edges if e.source not in ids or e.target not in ids] == []


def test_a_whole_file_node_feeds_only_the_columns_of_its_own_file(graph: LineageGraph) -> None:
    """A model reading from it directly would mean its columns were not traced into the file."""
    files = [e for e in graph.edges if e.source.startswith("raw.") and e.source.endswith(".*")]

    assert files
    assert [e for e in files if not e.target.startswith(e.source.removesuffix("*"))] == []


@pytest.mark.parametrize(
    ("column", "published"),
    [
        ("brz_amfi__navall.nav_inr", "raw.amfi.navall.Net Asset Value"),
        ("brz_nse__cm_bhavcopy.close_price_inr", "raw.nse.cm_bhavcopy.ClsPric"),
        ("brz_nse__security_master.isin", "raw.nse.security_master.ISIN"),
        ("brz_nse__corporate_actions.ex_date", "raw.nse.corporate_actions.exDate"),
        ("brz_fbil__reference_rates.usd_inr", "raw.fbil.reference_rates.USD (INR / 1 USD)"),
    ],
)
def test_a_bronze_column_traces_to_the_published_column_it_reads(
    graph: LineageGraph, column: str, published: str
) -> None:
    assert sources_of(graph, column) == {published: "transform"}


def test_every_root_cause_the_benchmark_expects_leads_somewhere_in_the_graph(
    graph: LineageGraph,
) -> None:
    """A system that walks the graph can only name a column or file the walk can reach."""
    answers = {case.expected.root_cause for case in load_cases(REPO_ROOT / "benchmark" / "cases")}
    feeding = {e.source for e in graph.edges}

    assert answers
    assert sorted(answers - feeding) == []


def test_the_investigator_is_offered_the_bad_column_and_its_whole_file(
    graph: LineageGraph,
) -> None:
    offered = frontier(LineageService(graph), "brz_nse__cm_bhavcopy.close_price_inr", set())

    assert {"raw.nse.cm_bhavcopy.ClsPric", "raw.nse.cm_bhavcopy.*"} <= {n for n, _ in offered}


def test_a_nav_traces_from_the_published_report_column_to_gold(graph: LineageGraph) -> None:
    assert sources_of(graph, "brz_amfi__navall.nav_inr") == {
        "raw.amfi.navall.Net Asset Value": "transform"
    }
    assert sources_of(graph, "slv_amfi__nav.nav_inr") == {"brz_amfi__navall.nav_inr": "direct"}
    assert sources_of(graph, "gld_mf_nav_daily.nav_inr") == {"slv_amfi__nav.nav_inr": "direct"}


def test_gold_counts_are_aggregates_of_the_price_columns(graph: LineageGraph) -> None:
    upstream = sources_of(graph, "gld_market_daily_summary.eq_advancers")

    assert upstream["gld_equity_daily_prices.daily_return_pct"] == "aggregate"


def test_a_split_adjusted_price_depends_on_corporate_actions(graph: LineageGraph) -> None:
    upstream = sources_of(graph, "gld_equity_daily_prices.adj_close_price_inr")

    assert upstream["slv_nse__equity_eod.close_price_inr"] == "transform"
    assert "slv_nse__corporate_actions.split_old_face_value_inr" in upstream


def test_the_version_is_stable_across_builds(graph: LineageGraph) -> None:
    assert len(graph.version) == 16


def test_the_raw_columns_behind_a_gold_nav_are_found_by_traversal(graph: LineageGraph) -> None:
    service = LineageService(graph)

    upstream = service.upstream("gld_mf_nav_daily.nav_inr", include_filters=False)

    assert {r.node for r in upstream.reached if r.node.startswith("raw.")} == {
        "raw.amfi.navall.Net Asset Value",
        "raw.amfi.navall.*",
    }
    assert not upstream.inferred


def test_the_summary_figures_share_a_cause_in_the_price_table(graph: LineageGraph) -> None:
    service = LineageService(graph)

    shared = service.common_ancestors(
        ["gld_market_daily_summary.eq_advancers", "gld_market_daily_summary.eq_decliners"]
    )

    assert "gld_equity_daily_prices.daily_return_pct" in shared


def test_a_bronze_nav_failure_is_grouped_with_the_silver_failure_it_causes(
    graph: LineageGraph,
) -> None:
    """The Detector on the real project: one cause, and the gold tables a reader would see."""
    signals = [
        failed("brz_amfi__navall", "nav_inr", "not_null"),
        failed("slv_amfi__nav", "nav_inr", "positive"),
        failed("slv_nse__equity_eod", "close_price_inr", "not_null"),
    ]

    amfi, nse = group_signals(signals, graph)

    assert amfi.root_node == "brz_amfi__navall.nav_inr"
    assert len(amfi.signals) == 2
    assert "gld_mf_nav_daily" in amfi.gold_tables
    assert nse.root_node == "slv_nse__equity_eod.close_price_inr"
    assert "gld_equity_daily_prices" in nse.gold_tables


@pytest.mark.parametrize(
    ("model", "columns", "file"),
    [
        (
            "brz_nse__cm_bhavcopy",
            ("open_price_inr", "high_price_inr", "low_price_inr", "close_price_inr"),
            "raw.nse.cm_bhavcopy.*",
        ),
        # Even if their causes differ: columns of one file share the file.
        ("brz_amfi__navall", ("nav_inr", "scheme_name"), "raw.amfi.navall.*"),
    ],
)
def test_failures_in_several_columns_of_a_file_are_one_incident_at_the_file(
    graph: LineageGraph, model: str, columns: tuple[str, ...], file: str
) -> None:
    (group,) = group_signals([failed(model, column) for column in columns], graph)

    assert group.root_node == file
    assert len(group.signals) == len(columns)


@pytest.mark.parametrize(
    ("source", "dataset", "model", "column"),
    [
        ("amfi", "navall", "brz_amfi__navall", "nav_inr"),
        ("nse", "cm_bhavcopy", "brz_nse__cm_bhavcopy", "close_price_inr"),
    ],
)
def test_a_failed_download_joins_the_failed_check_on_the_same_file(
    graph: LineageGraph, source: str, dataset: str, model: str, column: str
) -> None:
    (group,) = group_signals([download_failed(source, dataset), failed(model, column)], graph)

    assert group.root_node == f"raw.{source}.{dataset}.*"


def test_failures_fed_by_different_files_stay_separate_incidents(graph: LineageGraph) -> None:
    signals = [
        failed("slv_amfi__nav", "nav_inr"),
        failed("slv_nse__equity_eod", "close_price_inr"),
        failed("slv_nse__securities", "isin"),
        failed("slv_fbil__reference_rates", "inr_per_unit"),
    ]

    assert len(group_signals(signals, graph)) == len(signals)


@pytest.mark.parametrize(
    ("source", "dataset", "sample", "column", "renamed"),
    [
        ("amfi", "navall", "amfi/navall_history_2026-10-15_sample.txt", "Net Asset Value", "NAV"),
        ("nse", "cm_bhavcopy", "nse/cm_bhavcopy_udiff_2024-07-05_sample.csv", "ClsPric", "Close"),
        ("nse", "security_master", "nse/security_master_sample.csv", "ISIN", "IsinCode"),
        ("nse", "corporate_actions", "nse/corporate_actions_sample.json", "exDate", "exDt"),
    ],
)
def test_the_raw_schema_lookup_finds_nothing_missing_until_a_column_is_renamed(
    graph: LineageGraph,
    compiled_manifest: dict[str, Any],
    tmp_path: Path,
    source: str,
    dataset: str,
    sample: str,
    column: str,
    renamed: str,
) -> None:
    """A false alarm on a sound file would send the Investigator after a rename that never was."""
    published = (REPO_ROOT / "tests" / "fixtures" / sample).read_bytes()
    quote = b'"' if sample.endswith(".json") else b""
    damaged = published.replace(quote + column.encode() + quote, quote + renamed.encode() + quote)
    zone = RawZone(LocalObjectStore(tmp_path / "raw"))
    days = {date(2026, 10, 15): published, date(2026, 10, 16): damaged}
    for day, content in days.items():
        zone.put_if_absent(
            source=source,
            dataset=dataset,
            trade_date=day,
            filename=Path(sample).name,
            content=content,
        )
    registry = build_registry(
        ToolContext(
            lineage=LineageService(graph),
            manifest=compiled_manifest,
            summary=RunSummary(
                run_id="r", generated_at=datetime(2026, 10, 17, tzinfo=UTC), counts={}, signals=()
            ),
            raw_files=RawFileReader(zone),
        )
    )

    found = [
        registry.call(
            "get_raw_schema", {"source": source, "dataset": dataset, "trade_date": str(day)}
        ).payload["missing_columns"]
        for day in days
    ]

    assert found == [[], [column]]
