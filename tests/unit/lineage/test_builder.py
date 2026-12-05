"""FR-LIN-02, FR-LIN-04, FR-LIN-05: the lineage graph built from a compiled manifest.

The manifests here are small and hand-written so each test shows one rule; the real project is
traced in tests/unit/dbt/test_lineage_project.py.
"""

from __future__ import annotations

from typing import Any

import pytest

from lineageheal.lineage import builder
from lineageheal.lineage.builder import build_lineage, manifest_version
from lineageheal.lineage.graph import EdgeKind, LineageGraph

PARENT = "model.p.parent"
CHILD = "model.p.child"
SOURCE = "source.p.raw_pub.files"

READ_CSV = "read_csv('RAW/raw/source=pub/*.csv', header = true, filename = true)"
READ_JSON = "read_json('RAW/raw/source=pub/*.json', filename = true)"
PLAIN_PARENT = (
    'select cast("Unit Price" as decimal(18, 4)) as price, "Qty" as qty, "Qty" as other '
    "from read_csv('RAW/raw/source=pub/*.csv', header = true)"
)
# The shape of the NSE and FBIL bronze models: every file column passes through a `*` first.
STAR_PARENT = (
    "with raw as (select * exclude (trade_date), trade_date::date as _trade_date from READER) "
    'select cast("Unit Price" as decimal(18, 4)) as price, "Qty" as qty, _trade_date, '
    "filename as _source_file from raw"
)


def star_parent(qty: str = '"Qty" as qty', *, reader: str = READ_CSV) -> str:
    """`STAR_PARENT` reading `reader`, with its quantity column written as `qty`."""
    return STAR_PARENT.replace('"Qty" as qty', qty).replace("READER", reader)


def manifest(
    child_sql: str, *, raw_path: str = "/home/a/raw", parent_sql: str = PLAIN_PARENT
) -> dict[str, Any]:
    """A source read by a table function, a bronze-like parent and one child model."""
    return {
        "sources": {
            SOURCE: {
                "resource_type": "source",
                "source_name": "raw_pub",
                "name": "files",
                "columns": {"Unit Price": {}, "Qty": {}},
            }
        },
        "nodes": {
            PARENT: {
                "resource_type": "model",
                "name": "parent",
                "depends_on": {"nodes": [SOURCE]},
                "compiled_code": parent_sql.replace("RAW", raw_path),
                "columns": {},
            },
            CHILD: {
                "resource_type": "model",
                "name": "child",
                "depends_on": {"nodes": [PARENT]},
                "compiled_code": child_sql,
                "columns": {"a": {}, "b": {}},
            },
        },
    }


def edges(graph: LineageGraph, target: str) -> dict[str, tuple[str, bool]]:
    return {e.source: (e.kind.value, e.inferred) for e in graph.edges if e.target == target}


def test_raw_columns_keep_their_published_names_and_feed_bronze() -> None:
    graph = build_lineage(manifest("select price from parent"))

    # DuckDB lowercases the quoted name; the declared one is "Unit Price".
    assert edges(graph, "parent.price") == {"raw.pub.files.Unit Price": ("transform", False)}
    assert edges(graph, "parent.qty") == {"raw.pub.files.Qty": ("direct", False)}


@pytest.mark.parametrize("reader", [READ_CSV, READ_JSON], ids=["csv", "json"])
def test_columns_that_pass_through_a_star_over_a_file_keep_their_names(reader: str) -> None:
    """A `*` over a file of unknown columns used to stop every column at the file as a whole."""
    graph = build_lineage(
        manifest("select price from parent", parent_sql=star_parent(reader=reader))
    )

    assert edges(graph, "parent.price") == {"raw.pub.files.Unit Price": ("transform", False)}
    assert edges(graph, "parent.qty") == {"raw.pub.files.Qty": ("direct", False)}
    # These two come from where the file is stored, not from inside it.
    assert edges(graph, "parent._trade_date") == {"raw.pub.files.trade_date": ("transform", False)}
    assert edges(graph, "parent._source_file") == {"raw.pub.files.filename": ("direct", False)}


@pytest.mark.parametrize(
    ("qty", "published"),
    [
        ('trim("Quantity") as qty', "Quantity"),
        # The new header differs from the column's own name only in its capitals.
        ('trim("Quantity") as quantity', "Quantity"),
        ('"QTY_NEW" as qty_new', "QTY_NEW"),
    ],
)
def test_a_file_column_that_is_not_declared_yet_is_still_traced(qty: str, published: str) -> None:
    """A fix for a renamed header reads a column the source does not declare."""
    graph = build_lineage(manifest("select price from parent", parent_sql=star_parent(qty)))

    assert not [e for e in graph.edges if e.inferred]
    assert f"raw.pub.files.{published}" in {e.source for e in graph.edges}
    assert edges(graph, f"raw.pub.files.{published}") == {"raw.pub.files.*": ("direct", False)}


def test_a_name_the_sql_defines_is_not_taken_for_a_file_column() -> None:
    sql = (
        "with raw as (select * from READER), "
        'named as (select trim("Unit Price") as label from raw) '
        "select upper(label) as label from named"
    ).replace("READER", READ_CSV)

    graph = build_lineage(manifest("select 1 as a", parent_sql=sql))

    assert edges(graph, "parent.label") == {"raw.pub.files.Unit Price": ("transform", False)}
    assert "raw.pub.files.label" not in {n.id for n in graph.nodes}


def test_every_column_of_a_raw_file_hangs_off_the_node_for_the_whole_file() -> None:
    only_the_price = star_parent('"Unit Price" as qty')  # "Qty" is declared and read by nothing

    graph = build_lineage(manifest("select price from parent", parent_sql=only_the_price))

    for column in ("Unit Price", "Qty", "filename"):
        assert edges(graph, f"raw.pub.files.{column}") == {"raw.pub.files.*": ("direct", False)}
    # Only files get these links: a model's `*` node stands for its rows, not for its columns.
    assert [e for e in graph.edges if e.source in ("parent.*", "child.*")] == []


@pytest.mark.parametrize(
    "child_sql",
    [
        # sqlglot only warns about these two, and links the column to all that the step reads.
        "with s as (select price from parent) select qty as a from s",
        "with s as (select price from parent) select price as a from s where qty > 0",
        # This one it refuses itself.
        "select s.qty as a from (select price from parent) as s",
    ],
)
def test_a_column_no_step_outputs_gives_a_marked_guess_not_wrong_edges(child_sql: str) -> None:
    graph = build_lineage(manifest(child_sql))

    assert [(e.source, e.target) for e in graph.edges if e.inferred] == [("parent.*", "child.*")]
    assert edges(graph, "child.a") == {}


def test_an_alias_used_again_in_the_same_query_is_not_an_unknown_column() -> None:
    graph = build_lineage(
        manifest(
            "with s as (select price from parent) select price as a, a + 1 as b from s order by a"
        )
    )

    assert not [e for e in graph.edges if e.inferred]
    assert set(edges(graph, "child.b")) == {"parent.price"}


def test_a_copy_a_rename_a_computation_and_an_aggregate_are_told_apart() -> None:
    graph = build_lineage(
        manifest(
            "select price as a, sum(price * qty) over () as b, "
            "max(qty) as c, price + 1 as d from parent group by price, qty"
        )
    )

    assert edges(graph, "child.a")["parent.price"] == ("direct", False)
    assert edges(graph, "child.b")["parent.price"] == ("transform", False)
    assert edges(graph, "child.c") == {"parent.qty": ("aggregate", False)}
    assert edges(graph, "child.d") == {"parent.price": ("transform", False)}


def test_the_strongest_relationship_along_a_path_wins() -> None:
    graph = build_lineage(
        manifest(
            "with totals as (select sum(qty) as total from parent) select total as a from totals"
        )
    )

    assert edges(graph, "child.a") == {"parent.qty": ("aggregate", False)}


def test_a_column_used_only_to_filter_points_at_the_row_set() -> None:
    graph = build_lineage(manifest("select price as a from parent where qty is not null"))

    filters = {(e.source, e.target) for e in graph.edges if e.kind is EdgeKind.FILTER}
    assert filters == {("parent.qty", "child.*")}


def test_a_filter_through_a_cte_reaches_the_column_it_reads() -> None:
    graph = build_lineage(
        manifest(
            "with kept as (select price, qty from parent) select price as a from kept where qty > 0"
        )
    )

    filters = {(e.source, e.target) for e in graph.edges if e.kind is EdgeKind.FILTER}
    assert filters == {("parent.qty", "child.*")}


def test_sql_that_will_not_trace_falls_back_to_table_level_edges() -> None:
    graph = build_lineage(manifest("select from where"))

    assert {(e.source, e.target, e.inferred) for e in graph.edges if e.target == "child.*"} == {
        ("parent.*", "child.*", True)
    }
    # Its declared columns still exist as nodes, so later models can build on them.
    assert {"child.a", "child.b"} <= {n.id for n in graph.nodes}


def test_a_model_with_no_compiled_sql_falls_back_too() -> None:
    data = manifest("select 1")
    data["nodes"][CHILD]["compiled_code"] = None

    graph = build_lineage(data)

    assert any(e.inferred and e.source == "parent.*" for e in graph.edges)


def test_the_version_ignores_where_the_project_was_compiled() -> None:
    one = manifest_version(manifest("select price as a from parent", raw_path="/home/a/raw"))
    other = manifest_version(manifest("select price as a from parent", raw_path="/srv/ci/zone"))

    assert one == other


@pytest.mark.parametrize(
    "child_sql", ["select qty as a from parent", "select price as a from parent where qty > 1"]
)
def test_the_version_changes_when_a_models_sql_changes(child_sql: str) -> None:
    base = manifest_version(manifest("select price as a from parent"))

    assert manifest_version(manifest(child_sql)) != base


def test_the_version_changes_when_the_builder_reads_the_same_sql_differently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A graph is stored once per version, so a corrected builder needs a new one."""
    base = manifest_version(manifest("select price as a from parent"))

    monkeypatch.setattr(builder, "_BUILDER_REVISION", -1)

    assert manifest_version(manifest("select price as a from parent")) != base


def test_the_same_manifest_gives_the_same_graph() -> None:
    sql = "select price as a, qty as b from parent where qty > 0"

    assert build_lineage(manifest(sql)) == build_lineage(manifest(sql))


# --- Columns read as alternatives (LH-128) -------------------------------------------------------


def alternatives(graph: LineageGraph, target: str) -> dict[str, str | None]:
    return {e.source: e.alternatives for e in graph.edges if e.target == target}


def test_a_renamed_column_read_under_both_names_is_one_group() -> None:
    """The fix two live runs wrote for AMFI's renamed NAV column, in the star-over-file shape."""
    graph = build_lineage(
        manifest(
            "select price from parent",
            parent_sql=star_parent('cast(coalesce("Qty", "Quantity") as int) as qty'),
        )
    )

    label = "raw.pub.files.Qty | raw.pub.files.Quantity"
    assert alternatives(graph, "parent.qty") == {
        "raw.pub.files.Qty": label,
        "raw.pub.files.Quantity": label,
    }
    assert alternatives(graph, "parent.price") == {"raw.pub.files.Unit Price": None}


@pytest.mark.parametrize(
    "qty",
    [
        'coalesce("Qty", 0) as qty',
        'coalesce("Qty" + "Quantity", "Qty") as qty',
        'coalesce("Qty", "Quantity") + "Qty" as qty',
    ],
    ids=["a constant", "an argument of two columns", "also read outside it"],
)
def test_a_coalesce_whose_columns_are_not_interchangeable_makes_no_group(qty: str) -> None:
    graph = build_lineage(manifest("select price from parent", parent_sql=star_parent(qty)))

    assert set(alternatives(graph, "parent.qty").values()) == {None}


def test_a_coalesce_of_model_columns_is_a_group_too() -> None:
    graph = build_lineage(manifest("select coalesce(price, qty) as a from parent"))

    assert alternatives(graph, "child.a") == {
        "parent.price": "parent.price | parent.qty",
        "parent.qty": "parent.price | parent.qty",
    }
