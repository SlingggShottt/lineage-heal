"""The column-level lineage graph: nodes, edges and the version that identifies a build of it.

A node is one column of one table, named `<table>.<column>`; a raw file column is
`raw.<source>.<dataset>.<column>`. Each table also has a row-set node `<table>.*` that stands for
the rows as a whole; for a raw file it is the file itself, and it feeds each of the file's columns.
An edge points from the upstream node to the node it feeds (FR-LIN-02).
The graph is immutable, so a version can be compared, stored and traversed without surprises.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

# A node that stands for a table's rows, or a whole raw file, rather than one of its columns.
ROW_SET = "*"
# DuckDB adds these from where a raw file is stored (`filename = true`,
# `hive_partitioning = true`). A model reads them like any column, but no file contains them.
PATH_COLUMNS = ("filename", "trade_date")


class EdgeKind(StrEnum):
    """How an upstream column feeds a downstream node."""

    DIRECT = "direct"  # copied or renamed, value unchanged
    TRANSFORM = "transform"  # computed from the column, row by row
    AGGREGATE = "aggregate"  # combined with other rows
    FILTER = "filter"  # decides which rows exist; points at the row-set node


class NodeKind(StrEnum):
    """What a node's table is."""

    RAW = "raw"
    SEED = "seed"
    MODEL = "model"


@dataclass(frozen=True, slots=True, order=True)
class LineageNode:
    """One column of one table, or a table's row-set when `column` is `*`."""

    table: str
    column: str
    kind: NodeKind

    @property
    def id(self) -> str:
        """The node's name in the graph and in stored rows."""
        return f"{self.table}.{self.column}"


@dataclass(frozen=True, slots=True, order=True)
class LineageEdge:
    """An upstream node feeding a downstream one.

    `inferred` is true when the edge is a guess at table level because the model's SQL could not
    be traced (FR-LIN-05): it then joins row-set nodes, and a reader should not trust the columns.

    `alternatives` names a group of upstream nodes of which any one is enough for the target, as
    when a model reads a renamed column under both names with `coalesce` (LH-128). Edges into the
    same target with the same label are one group; None means this source is needed on its own.
    """

    source: str
    target: str
    kind: EdgeKind
    inferred: bool = False
    alternatives: str | None = None


@dataclass(frozen=True, slots=True)
class LineageGraph:
    """Every node and edge of the project, tagged with the version of the project it came from."""

    version: str
    nodes: tuple[LineageNode, ...]
    edges: tuple[LineageEdge, ...]
