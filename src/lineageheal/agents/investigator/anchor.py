"""Move a conclusion from a node that only carries a fault to the raw file it came from (LH-150).

Two answers recur in investigations that found the right file but named the wrong node:

- A bronze model. Bronze is the typed raw file (D-02), so a fault seen there entered with the
  file; the cause is the raw node the bronze node reads, which is also what a reader must fix or
  ask the publisher about.
- A bookkeeping node for a missing file: the raw zone's file listing, the version table or a
  calendar. They are where a missing file is noticed, not what is missing; the cause is the feed
  whose file did not arrive.

The model's own answer is never dropped: the caller keeps it as an alternative, so a rule that is
wrong for some incident costs the top place, not the answer.
"""

from __future__ import annotations

from collections.abc import Iterable

from lineageheal.lineage.graph import PATH_COLUMNS, ROW_SET, NodeKind
from lineageheal.lineage.service import LineageService

BRONZE_PREFIX = "brz_"
# Tables that record files rather than hold a feed's data.
BOOKKEEPING_TABLES = ("raw.zone.files", "brz_meta__raw_file_versions", "slv_meta__calendar")
SEED_CALENDAR_PREFIX = "seed_calendar_"


def anchor(
    lineage: LineageService,
    node: str,
    *,
    fault_class: str,
    feeds_examined: Iterable[tuple[str, str]] = (),
) -> str | None:
    """The raw node a conclusion should name instead of `node`, or None to keep it.

    Args:
        lineage: The graph the conclusion was checked against.
        node: The node the model named.
        fault_class: The conclusion's fault class.
        feeds_examined: `(source, dataset)` pairs the investigation's tools were called with.

    Returns:
        A different node in the graph, or None when `node` should stand.
    """
    table, _, column = node.rpartition(".")
    if fault_class == "late_data" and _is_bookkeeping(table):
        return _missing_feed(lineage, feeds_examined)
    if table.startswith(BRONZE_PREFIX) and not _is_bookkeeping(table):
        return _raw_under_bronze(lineage, table, column)
    return None


def _is_bookkeeping(table: str) -> bool:
    return table in BOOKKEEPING_TABLES or table.startswith(SEED_CALENDAR_PREFIX)


def _missing_feed(lineage: LineageService, feeds: Iterable[tuple[str, str]]) -> str | None:
    """The one feed file the search looked at; with none or several, there is no safe choice."""
    known = set(lineage.node_ids)
    candidates = {f"raw.{s}.{d}.{ROW_SET}" for s, d in feeds} & known
    return candidates.pop() if len(candidates) == 1 else None


def _raw_under_bronze(lineage: LineageService, table: str, column: str) -> str | None:
    """The raw column a bronze column reads, or the raw file when that is not one column."""
    known = lineage.node_ids
    raw_parents: dict[str, set[str]] = {}
    for member in (n for n in known if n.startswith(f"{table}.")):
        for reach in lineage.upstream(member, 1, include_filters=False).reached:
            if lineage.kind_of(reach.node) == NodeKind.RAW.value:
                raw_parents.setdefault(member, set()).add(reach.node)
    files = {parent.rpartition(".")[0] for parents in raw_parents.values() for parent in parents}
    files.discard("raw.zone.files")
    if len(files) != 1:
        return None
    (file,) = files
    own = {p for p in raw_parents.get(f"{table}.{column}", set()) if p.startswith(f"{file}.")}
    # A column taken from the file's path (its name, its date) says which file, not what is in it.
    if column != ROW_SET and len(own) == 1:
        (parent,) = own
        if parent.rpartition(".")[2] not in PATH_COLUMNS:
            return parent
    whole = f"{file}.{ROW_SET}"
    return whole if whole in known else None
