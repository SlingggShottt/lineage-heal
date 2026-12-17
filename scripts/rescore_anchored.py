"""Re-score a run's stored LineageHeal answers with the raw-node rule of LH-150 (D-118).

Run `uv run python scripts/rescore_anchored.py full-2` after `dbt compile`. It reads the run's
stored results from `BENCH_DIR`, the test-split specifications and the compiled manifest, moves
each first-ranked answer that names a bronze node to the raw node it reads (the original moves to
second place), and prints top-1 and top-3 before and after, overall and per fault class.

Only the bronze half of the rule can be replayed. The late-data half needs to know which feed the
search examined, which a stored result does not keep, so late-data answers are left as they were.
Nothing is called and nothing is written; the figures are reported beside the run's own, never in
their place.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from lineageheal.agents.investigator.anchor import anchor
from lineageheal.benchmark.loader import load_cases
from lineageheal.core.settings import get_settings
from lineageheal.lineage.builder import build_lineage
from lineageheal.lineage.service import LineageService

ROOT = Path(__file__).resolve().parents[1]
SYSTEM = "lineageheal"


def rescored(lineage: LineageService, ranked: Sequence[str]) -> list[str]:
    """The ranked answers with a bronze first answer moved to raw and kept second."""
    answers = list(ranked)
    if not answers or answers[0] not in set(lineage.node_ids):
        return answers
    moved = anchor(lineage, answers[0], fault_class="unknown")
    if moved is None or moved == answers[0]:
        return answers
    return [moved, *(node for node in answers if node != moved)]


def main(run_id: str) -> None:
    """Print top-1 and top-3 before and after for one run."""
    manifest = json.loads((ROOT / "dbt" / "target" / "manifest.json").read_text())
    lineage = LineageService(build_lineage(manifest))
    cases = {c.id: c for c in load_cases(ROOT / "benchmark" / "cases") if c.split == "test"}
    results = Path(get_settings().bench_dir) / "results" / run_id / "results"
    counts: dict[str, Counter[str]] = {}
    for path in sorted(results.glob(f"*__{SYSTEM}.json")):
        stored = json.loads(path.read_text())
        case = cases.get(stored["case_id"])
        if case is None or stored.get("diagnosis") is None:
            continue
        before = list(stored["diagnosis"]["root_causes"])
        after = rescored(lineage, before)
        accepted = case.expected.accepted
        for key in (case.fault_class, "all"):
            c = counts.setdefault(key, Counter())
            c["faults"] += 1
            c["top1_before"] += bool(before) and before[0] in accepted
            c["top1_after"] += bool(after) and after[0] in accepted
            c["top3_before"] += any(n in accepted for n in before[:3])
            c["top3_after"] += any(n in accepted for n in after[:3])
    for key in sorted(counts, key=lambda k: (k == "all", k)):
        c = counts[key]
        sys.stdout.write(
            f"{key:13} faults {c['faults']:3}  top-1 {c['top1_before']:3} -> {c['top1_after']:3}"
            f"  top-3 {c['top3_before']:3} -> {c['top3_after']:3}\n"
        )


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: rescore_anchored.py RUN_ID")
    main(sys.argv[1])
