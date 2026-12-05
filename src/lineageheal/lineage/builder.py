"""Building the column-level lineage graph from a compiled dbt manifest (FR-LIN-02, FR-LIN-05).

dbt's own lineage stops at tables. Each model's compiled SQL is traced with sqlglot, column by
column, down to the upstream model, seed or raw file column it reads, and every edge is labelled
with how the value is produced. Nothing here runs SQL or touches the warehouse or the clock, so
one manifest always gives the same graph.

Raw files are read by DuckDB table functions (`read_csv(...)`), so the compiled SQL names no
table and lists no columns for them. Before a model is traced, each such call is replaced by a
stand-in table that lists the file's columns, so a `*` over it can be expanded and every column
traced to a published raw column. The columns come from the source declarations, and the one
source a bronze model depends on says which file it is. Each file also has one node for the file
as a whole, linked to every one of its columns.

A model that cannot be traced is not skipped: it gets table-level edges marked `inferred`, so a
walk upstream still reaches its parents, only without column precision.

A column computed with `coalesce` over several upstream columns, one in each argument, needs only
one of them: a fix for a renamed raw column reads both names this way (LH-128). Those edges carry a
shared `alternatives` label, unless a member is also read some other way for the same column.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.lineage import Node, lineage
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

from lineageheal.core.errors import LineageHealError
from lineageheal.lineage.graph import (
    PATH_COLUMNS,
    ROW_SET,
    EdgeKind,
    LineageEdge,
    LineageGraph,
    LineageNode,
    NodeKind,
)

DIALECT = "duckdb"

# What the tracer calls the file a model reads, in place of its `read_*(...)` call.
_FILE_TABLE = "__raw_file__"
# Raise this when the builder starts reading the same manifest differently. It is part of the
# version, so a graph stored by an older builder is replaced instead of reused.
_BUILDER_REVISION = 3

# When a column reaches a target several ways, the strongest relationship is kept.
_STRENGTH = {EdgeKind.DIRECT: 0, EdgeKind.TRANSFORM: 1, EdgeKind.AGGREGATE: 2}

# A compiled raw-file path starts with RAW_ZONE_DIR, which differs per machine and run.
_RAW_ZONE_PATH = re.compile(r"'[^']*?/((?:raw|staged)/source=)")


class LineageBuildError(LineageHealError):
    """The manifest cannot be turned into a graph at all."""


class _UntraceableError(Exception):
    """One model's SQL could not be traced to known upstream columns."""


def manifest_version(manifest: Mapping[str, Any]) -> str:
    """Identify what a graph was built from, independent of where the project was compiled.

    The hash covers every model's compiled SQL, every declared column and the builder's revision,
    with the machine's raw-zone path removed. The same project has the same version on any laptop,
    and any change that can alter lineage changes it (FR-LIN-04).
    """
    parts: list[Any] = [_BUILDER_REVISION]
    for section in ("nodes", "sources"):
        for unique_id, node in sorted(manifest.get(section, {}).items()):
            if node.get("resource_type") not in ("model", "seed", "source"):
                continue
            sql = _RAW_ZONE_PATH.sub(r"'<raw_zone>/\1", node.get("compiled_code") or "")
            parts.append([unique_id, sql, sorted(node.get("columns", {}))])
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


def build_lineage(manifest: Mapping[str, Any]) -> LineageGraph:
    """Build the lineage graph of a dbt project from its compiled manifest."""
    return _Builder(manifest).build()


class _Builder:
    def __init__(self, manifest: Mapping[str, Any]) -> None:
        nodes: Mapping[str, Any] = manifest.get("nodes", {})
        self._manifest = manifest
        self._tables = {
            uid: n for uid, n in nodes.items() if n.get("resource_type") in ("model", "seed")
        }
        self._sources: Mapping[str, Any] = manifest.get("sources", {})
        self._nodes: dict[str, LineageNode] = {}
        self._data_edges: dict[tuple[str, str], tuple[EdgeKind, bool]] = {}
        self._filter_edges: set[LineageEdge] = set()
        # The alternatives label of a (source, target) data edge, when it has one.
        self._alternatives: dict[tuple[str, str], str] = {}
        # Column names per model, in the shape sqlglot wants, filled in dependency order.
        self._schema: dict[str, object] = {}

    def build(self) -> LineageGraph:
        for uid, source in self._sources.items():
            self._add_source(uid, source)
        for uid in self._in_dependency_order():
            table = self._tables[uid]
            if table["resource_type"] == "seed":
                self._add_seed(table)
            else:
                self._add_model(uid, table)
        edges = {
            LineageEdge(src, tgt, kind, inferred, self._alternatives.get((src, tgt)))
            for (src, tgt), (kind, inferred) in self._data_edges.items()
        }
        edges |= self._filter_edges | set(self._file_edges())
        return LineageGraph(
            version=manifest_version(self._manifest),
            nodes=tuple(sorted(self._nodes.values())),
            edges=tuple(sorted(edges)),
        )

    # -- nodes ---------------------------------------------------------------------------

    def _node(self, table: str, column: str, kind: NodeKind) -> str:
        node = LineageNode(table, column, kind)
        self._nodes.setdefault(node.id, node)
        return node.id

    def _add_source(self, uid: str, source: Mapping[str, Any]) -> None:
        table = _source_table(source)
        self._node(table, ROW_SET, NodeKind.RAW)
        for column in source.get("columns", {}):
            self._node(table, column, NodeKind.RAW)

    def _add_seed(self, seed: Mapping[str, Any]) -> None:
        name = seed["name"]
        columns = list(seed.get("columns", {}))
        self._schema[name] = dict.fromkeys(columns, "text")
        self._node(name, ROW_SET, NodeKind.SEED)
        for column in columns:
            self._node(name, column, NodeKind.SEED)

    def _file_edges(self) -> Iterator[LineageEdge]:
        """Link each raw file's row-set node, which stands for the whole file, to its columns.

        A fault can hit the whole file: it is missing, or published in another layout or unit.
        Through these edges a walk upstream from a column reaches the file, so the Investigator can
        name it as the root cause, and the Detector sees one cause behind failures in several
        columns of one file (a failed download included).
        """
        for node in self._nodes.values():
            if node.kind is NodeKind.RAW and node.column != ROW_SET:
                yield LineageEdge(
                    f"{node.table}.{ROW_SET}", node.id, EdgeKind.DIRECT, inferred=False
                )

    def _in_dependency_order(self) -> list[str]:
        order: list[str] = []
        seen: set[str] = set()

        def visit(uid: str) -> None:
            if uid in seen:
                return
            seen.add(uid)
            for parent in self._tables[uid].get("depends_on", {}).get("nodes", []):
                if parent in self._tables:
                    visit(parent)
            order.append(uid)

        for uid in sorted(self._tables):
            visit(uid)
        return order

    # -- models --------------------------------------------------------------------------

    def _add_model(self, uid: str, model: Mapping[str, Any]) -> None:
        name = model["name"]
        self._node(name, ROW_SET, NodeKind.MODEL)
        try:
            columns, data, filters, alternatives = self._trace(model)
        except (_UntraceableError, sqlglot.errors.SqlglotError, KeyError, ValueError):
            declared = list(model.get("columns", {}))
            self._schema[name] = dict.fromkeys(declared, "text")
            for column in declared:
                self._node(name, column, NodeKind.MODEL)
            self._infer(uid, model)
            return
        self._schema[name] = dict.fromkeys(columns, "text")
        for column in columns:
            self._node(name, column, NodeKind.MODEL)
        for source, target, kind in data:
            self._link(source, target, kind)
        for source, target, label in alternatives:
            self._alternatives[(source, target)] = label
        for source in filters:
            self._filter_edges.add(
                LineageEdge(source, f"{name}.{ROW_SET}", EdgeKind.FILTER, inferred=False)
            )

    def _link(self, source: str, target: str, kind: EdgeKind) -> None:
        current = self._data_edges.get((source, target))
        if current is None or _STRENGTH[kind] > _STRENGTH[current[0]]:
            self._data_edges[(source, target)] = (kind, False)

    def _infer(self, uid: str, model: Mapping[str, Any]) -> None:
        """Table-level edges from the parents dbt recorded, for a model that will not trace."""
        target = f"{model['name']}.{ROW_SET}"
        for parent in model.get("depends_on", {}).get("nodes", []):
            if parent in self._tables:
                upstream = self._tables[parent]["name"]
            elif parent in self._sources:
                upstream = _source_table(self._sources[parent])
            else:
                continue
            self._data_edges[(f"{upstream}.{ROW_SET}", target)] = (EdgeKind.TRANSFORM, True)

    def _trace(
        self, model: Mapping[str, Any]
    ) -> tuple[list[str], list[tuple[str, str, EdgeKind]], set[str], list[tuple[str, str, str]]]:
        sql = model.get("compiled_code")
        if not sql:
            raise _UntraceableError("the manifest has no compiled SQL; run `dbt compile`")
        name = model["name"]
        tree = sqlglot.parse_one(sql, dialect=DIALECT)
        raw = self._raw_columns(model)
        schema = self._schema
        if raw is not None:
            declared = {key: column for key, column in raw.items() if key}
            in_file = _name_the_file(tree, declared)
            raw = {**in_file, "": raw[""]}
            schema = {**self._schema, _FILE_TABLE: dict.fromkeys(in_file.values(), "text")}
            sql = tree.sql(dialect=DIALECT)  # before `qualify` rewrites the tree
        qualified = qualify(tree, schema=schema, dialect=DIALECT, validate_qualify_columns=False)
        if not isinstance(qualified, exp.Query):
            raise _UntraceableError("the model is not a query")
        _require_known_columns(qualified)
        columns = list(qualified.named_selects)

        data: list[tuple[str, str, EdgeKind]] = []
        alternatives: list[tuple[str, str, str]] = []
        for column in columns:
            target = f"{name}.{column}"
            root = lineage(column, sql, schema, dialect=DIALECT)
            leaves = [(self._resolve(leaf, raw), kind) for leaf, kind in _leaves(root)]
            data += [(source, target, kind) for source, kind in leaves]
            # A member reached a second way is needed for that other use, so it stays required.
            paths = Counter(source for source, _ in leaves)
            for group in _coalesce_groups(root):
                members = [self._resolve(leaf, raw) for leaf in group]
                if len(set(members)) == len(members) and all(paths[m] == 1 for m in members):
                    label = " | ".join(sorted(members))
                    alternatives += [(member, target, label) for member in members]

        filters: set[str] = set()
        for scope in traverse_scope(qualified):
            for ref in _filter_columns(scope):
                filters |= self._filter_sources(qualified, scope, ref, raw, schema)
        return columns, data, filters, alternatives

    # -- resolving what the trace ends at --------------------------------------------------

    def _raw_columns(self, model: Mapping[str, Any]) -> dict[str, str] | None:
        """Declared columns of the one raw source a model reads, by lowercase name.

        None when the model reads no source. A model reading several would make a raw leaf
        ambiguous, so that is left to the fallback.
        """
        parents = [p for p in model.get("depends_on", {}).get("nodes", []) if p in self._sources]
        if not parents:
            return None
        if len(parents) > 1:
            raise _UntraceableError("reads more than one raw source")
        source = self._sources[parents[0]]
        table = _source_table(source)
        declared = {column.lower(): column for column in source.get("columns", {})}
        return {"": table, **declared}

    def _resolve(self, leaf: Node, raw: Mapping[str, str] | None) -> str:
        """The node id a leaf of a column trace stands for."""
        column = leaf.name.rsplit(".", 1)[-1].strip('"')
        if isinstance(leaf.source, exp.Table) and leaf.source.name in self._schema:
            return f"{leaf.source.name}.{column}"
        if isinstance(leaf.source, exp.Placeholder | exp.Table) and raw is not None:
            table = raw[""]
            return self._node(table, raw.get(column.lower(), column), NodeKind.RAW)
        raise _UntraceableError(f"unknown upstream table for {leaf.name!r}")

    def _filter_sources(
        self,
        root: exp.Expr,
        scope: Scope,
        ref: exp.Column,
        raw: Mapping[str, str] | None,
        schema: dict[str, object],
    ) -> set[str]:
        """The upstream columns a WHERE, JOIN, GROUP BY or HAVING reference reads."""
        source = scope.sources.get(ref.table)
        if isinstance(source, Scope):
            inner = source.expression.copy()
            with_clause = root.args.get("with_")
            if with_clause is not None and "with_" not in inner.args:
                inner.set("with_", with_clause.copy())
            traced = lineage(ref.name, inner.sql(dialect=DIALECT), schema, dialect=DIALECT)
            return {self._resolve(leaf, raw) for leaf, _ in _leaves(traced)}
        if isinstance(source, exp.Table) and source.name in self._schema:
            return {f"{source.name}.{ref.name}"}
        if source is not None and raw is not None:
            return {self._node(raw[""], raw.get(ref.name.lower(), ref.name), NodeKind.RAW)}
        raise _UntraceableError(f"cannot place {ref.sql()!r}")


def _source_table(source: Mapping[str, Any]) -> str:
    """`raw.<publisher>.<dataset>`: the source group `raw_nse` is the publisher `nse`."""
    publisher = str(source["source_name"]).removeprefix("raw_")
    return f"raw.{publisher}.{source['name']}"


def _name_the_file(tree: exp.Expr, declared: Mapping[str, str]) -> dict[str, str]:
    """Put a stand-in table where the model reads its file, and list the columns it has.

    sqlglot expands a `*` only over a table whose columns it knows. A name the SQL reads without
    defining it can only come from the file, so a column missing from the source declarations is
    traced all the same.

    Args:
        tree: The parsed model, changed in place.
        declared: The source's declared columns, by lowercase name.

    Returns:
        The file's columns by lowercase name; a declared spelling wins over the SQL's.
    """
    for table in tree.find_all(exp.Table):
        reader = table.this
        if isinstance(reader, exp.Func) and reader.sql(DIALECT).lower().startswith("read_"):
            table.set("this", exp.to_identifier(_FILE_TABLE))
    # `trim("Symbol") as symbol` reads a column of its own name, so that name comes from below.
    # Any other alias makes up a name, which the file need not have.
    defined = {
        alias.alias.lower()
        for alias in tree.find_all(exp.Alias)
        if alias.alias.lower()
        not in {column.name.lower() for column in alias.this.find_all(exp.Column)}
    }
    read = {
        column.name.lower(): column.name
        for column in tree.find_all(exp.Column)
        if column.name.lower() not in defined and not column.is_star
    }
    return {**read, **{column: column for column in PATH_COLUMNS}, **declared}


def _require_known_columns(query: exp.Query) -> None:
    """Refuse a column that the step it is read from does not output.

    sqlglot does not fail on one. It links the column to every column the step reads and only logs
    a warning, which would put wrong edges in the graph, so the model falls back to an `inferred`
    edge instead (FR-LIN-05).
    """
    for scope in traverse_scope(query):
        # A column `qualify` could not place has no table; sqlglot then gives it the only input.
        only = next(iter(scope.sources.values())) if len(scope.sources) == 1 else None
        for column in scope.columns:
            source = scope.sources.get(column.table) if column.table else only
            if not isinstance(source, Scope) or not isinstance(source.expression, exp.Query):
                continue
            step = source.expression
            if not step.is_star and column.name not in step.named_selects:
                raise _UntraceableError(f"{column.sql()!r} is not an output of what it reads")


def _expression_kind(expression: exp.Expr) -> EdgeKind:
    """How a select item produces its value from its inputs."""
    item = expression.unalias() if isinstance(expression, exp.Alias) else expression
    if isinstance(item, exp.Column):
        return EdgeKind.DIRECT
    for function in item.find_all(exp.AggFunc):
        if function.find_ancestor(exp.Window) is None:
            return EdgeKind.AGGREGATE
    return EdgeKind.TRANSFORM


def _leaves(node: Node, inherited: EdgeKind = EdgeKind.DIRECT) -> Iterator[tuple[Node, EdgeKind]]:
    """Every leaf of a column trace with the strongest relationship on the way to it."""
    if not node.downstream:
        if isinstance(node.source, exp.Table | exp.Placeholder):
            yield node, inherited
        return
    kind = max(inherited, _expression_kind(node.expression), key=_STRENGTH.__getitem__)
    for child in node.downstream:
        yield from _leaves(child, kind)


def _coalesce_groups(node: Node) -> Iterator[list[Node]]:
    """Leaves that stand in for each other: the arguments of a `coalesce`, one column each.

    An argument counts only if it reads exactly one column, which traces to exactly one leaf; a
    `coalesce` with a constant, or an argument combining columns, is no group, because its columns
    are not interchangeable.
    """
    if not node.downstream:
        return
    children = {child.name.replace('"', "").lower(): child for child in node.downstream}
    # A column also used outside the `coalesce`, as in `coalesce(a, b) || a`, is needed anyway.
    mentions = Counter(_column_key(column) for column in node.expression.find_all(exp.Column))
    for coalesce in node.expression.find_all(exp.Coalesce):
        group: list[Node] = []
        for argument in (coalesce.this, *coalesce.expressions):
            columns = list(argument.find_all(exp.Column))
            key = _column_key(columns[0]) if len(columns) == 1 else None
            child = children.get(key) if key is not None and mentions[key] == 1 else None
            leaves = [leaf for leaf, _ in _leaves(child)] if child is not None else []
            if len(leaves) != 1:
                group = []
                break
            group.append(leaves[0])
        if len(group) >= 2:
            yield group
    for child in node.downstream:
        yield from _coalesce_groups(child)


def _column_key(column: exp.Column) -> str:
    """How sqlglot names the trace node of a qualified column: `table.column`, lower case."""
    return f"{column.table}.{column.name}".lower()


def _filter_columns(scope: Scope) -> Iterator[exp.Column]:
    """Columns this scope uses to choose, group or order rows rather than to produce values."""
    select = scope.expression
    if not isinstance(select, exp.Select):
        return
    clauses = [select.args.get(key) for key in ("where", "group", "having", "qualify")]
    clauses += [join.args.get("on") for join in select.args.get("joins", [])]
    for clause in clauses:
        if clause is not None:
            yield from (c for c in clause.find_all(exp.Column) if c.table)
