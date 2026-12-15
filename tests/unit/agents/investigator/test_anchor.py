"""Tests for moving a conclusion from bronze or bookkeeping nodes to the raw file (LH-150)."""

from detector_graphs import market_graph

from lineageheal.agents.investigator.anchor import anchor
from lineageheal.lineage.graph import EdgeKind, LineageEdge, LineageGraph, LineageNode, NodeKind
from lineageheal.lineage.service import LineageService


def _lineage() -> LineageService:
    base = market_graph()
    extra_nodes = [
        LineageNode("raw.zone.files", "*", NodeKind.RAW),
        LineageNode("slv_meta__calendar", "*", NodeKind.MODEL),
        LineageNode("raw.amfi.navall", "filename", NodeKind.RAW),
        LineageNode("brz_amfi__navall", "_source_file", NodeKind.MODEL),
    ]
    extra_edges = [
        LineageEdge("raw.amfi.navall.filename", "brz_amfi__navall._source_file", EdgeKind.DIRECT),
        LineageEdge("raw.zone.files.*", "slv_meta__calendar.*", EdgeKind.DIRECT),
    ]
    graph = LineageGraph(
        base.version,
        tuple(sorted((*base.nodes, *extra_nodes))),
        tuple(sorted((*base.edges, *extra_edges))),
    )
    return LineageService(graph)


def test_a_bronze_column_moves_to_the_raw_column_it_reads() -> None:
    moved = anchor(_lineage(), "brz_amfi__navall.nav_inr", fault_class="unit_change")
    assert moved == "raw.amfi.navall.nav"


def test_a_bronze_row_set_moves_to_the_raw_file() -> None:
    assert anchor(_lineage(), "brz_amfi__navall.*", fault_class="duplicates") == "raw.amfi.navall.*"


def test_a_column_from_the_file_path_moves_to_the_whole_file() -> None:
    moved = anchor(_lineage(), "brz_amfi__navall._source_file", fault_class="duplicates")
    assert moved == "raw.amfi.navall.*"


def test_silver_gold_and_raw_answers_stand() -> None:
    lineage = _lineage()
    for node in ("slv_amfi__nav.nav_inr", "gld_mf_nav_daily.*", "raw.amfi.navall.nav"):
        assert anchor(lineage, node, fault_class="nulls") is None


def test_a_missing_file_moves_to_the_one_feed_the_search_examined() -> None:
    lineage = _lineage()
    for node in ("raw.zone.files.*", "slv_meta__calendar.*", "seed_calendar_nse.day"):
        moved = anchor(
            lineage, node, fault_class="late_data", feeds_examined=[("nse", "cm_bhavcopy")]
        )
        assert moved == "raw.nse.cm_bhavcopy.*"


def test_a_missing_file_stands_when_the_feed_is_unclear() -> None:
    lineage = _lineage()
    assert anchor(lineage, "raw.zone.files.*", fault_class="late_data") is None
    both = [("nse", "cm_bhavcopy"), ("amfi", "navall")]
    assert anchor(lineage, "raw.zone.files.*", fault_class="late_data", feeds_examined=both) is None


def test_bookkeeping_nodes_move_only_for_late_data() -> None:
    feeds = [("nse", "cm_bhavcopy")]
    assert anchor(_lineage(), "raw.zone.files.*", fault_class="nulls", feeds_examined=feeds) is None
