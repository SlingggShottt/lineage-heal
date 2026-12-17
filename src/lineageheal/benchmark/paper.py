r"""The paper's benchmark results, written from a run's `report.json` (Goal 5, NFR-REPRO-01).

`lineageheal bench paper` writes three LaTeX fragments that the paper reads with `\input`: the
overall table, the per-class table and the abstract's results sentence. No figure in them is
typed by hand, so the paper says exactly what the scored run says, and regenerating them after a
resumed or rescored run cannot leave a stale number behind.

The report is checked against its schema first, so a report in an old shape is refused rather than
rendered with gaps. The `none` system is left out: it answers nothing and only proves that the
corpus is runnable. Baselines come before LineageHeal, the order the paper compares them in.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from pydantic import ValidationError

from lineageheal.benchmark.metrics import FAULT_CLASSES
from lineageheal.benchmark.report import LINEAGEHEAL
from lineageheal.core.benchmark_report import BenchmarkReport, Rate, Scope, SystemReport
from lineageheal.core.errors import BenchmarkError

OVERALL_FILE = "overall.tex"
BY_CLASS_FILE = "by_class.tex"
ABSTRACT_FILE = "abstract.tex"

_HIDDEN = frozenset({"none"})
_LABELS = {"rule-based": "Rule-based", "plain-llm": "Plain LLM", LINEAGEHEAL: "LineageHeal"}
_ARTICLES = {"rule-based": "the rule-based baseline", "plain-llm": "the plain-LLM baseline"}
_CLASS_LABELS = {
    "schema_drift": "Schema drift",
    "nulls": "Nulls",
    "duplicates": "Duplicates",
    "unit_change": "Unit change",
    "late_data": "Late data",
}
_SPECIAL = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
DASH = "--"


def load_report(path: Path) -> BenchmarkReport:
    """A scored run's `report.json`, checked against the report schema.

    Raises:
        BenchmarkError: The file is missing, is not JSON or does not fit the schema.
    """
    if not path.is_file():
        raise BenchmarkError(f"{path} does not exist; score the run first with `bench report`")
    try:
        return BenchmarkReport.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (ValueError, ValidationError) as exc:
        raise BenchmarkError(
            f"{path.name} does not fit the report schema; score the run again with "
            f"`bench report`: {exc}"
        ) from exc


def render(report: BenchmarkReport) -> dict[str, str]:
    """The three fragments, keyed by file name.

    Raises:
        BenchmarkError: The report has no LineageHeal results, so there is nothing to compare.
    """
    systems = _shown(report)
    if not any(s.name == LINEAGEHEAL for s in systems):
        raise BenchmarkError(f"run {report.run_id} has no {LINEAGEHEAL} results to report")
    header = _header(report)
    return {
        OVERALL_FILE: header + _overall(report, systems),
        BY_CLASS_FILE: header + _by_class(report, systems),
        ABSTRACT_FILE: header + abstract_sentence(report) + "\n",
    }


def write(report: BenchmarkReport, directory: Path) -> list[Path]:
    """Write the fragments into `directory`, replacing earlier ones; return their paths."""
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name, text in render(report).items():
        path = directory / name
        path.write_text(text, encoding="utf-8")
        written.append(path)
    return written


def abstract_sentence(report: BenchmarkReport) -> str:
    """One sentence with the headline: LineageHeal's top-1 against the strongest baseline."""
    systems = _shown(report)
    ours = next((s for s in systems if s.name == LINEAGEHEAL), None)
    if ours is None:
        raise BenchmarkError(f"run {report.run_id} has no {LINEAGEHEAL} results to report")
    top1 = ours.overall.top1
    text = (
        f"On the {top1.total} test faults, LineageHeal's first-ranked root cause is right in "
        f"{_share(top1)}"
    )
    best = _strongest_baseline(systems)
    if best is not None:
        name = _ARTICLES.get(best.name, latex(best.name))
        text += f", against {_share(best.overall.top1)} for the strongest baseline, {name}"
    produced = ours.overall.patches_produced
    passing = ours.overall.patch_pass.hits
    if produced == 1:
        text += f", and its one patch {'passes' if passing else 'fails'} the sandbox"
    elif produced:
        text += f", and {passing} of its {produced} patches pass the sandbox"
    else:
        text += ", and it produces no patch"
    return text + "."


def latex(text: str) -> str:
    """`text` with LaTeX's special characters escaped."""
    return "".join(_SPECIAL.get(char, char) for char in text)


# -- the tables ----------------------------------------------------------------------------------


def _overall(report: BenchmarkReport, systems: list[SystemReport]) -> str:
    rows: list[tuple[str, Callable[[Scope], str]]] = [
        ("Acc@1", lambda o: _cell(o.top1)),
        ("Acc@3", lambda o: _cell(o.top3)),
        ("Fix location", lambda o: _cell(o.fix_location)),
        ("Patches produced", lambda o: str(o.patches_produced)),
        ("Patch pass rate", lambda o: _cell(o.patch_pass)),
        ("First-attempt pass rate", lambda o: _first(o)),
        ("Patch coverage", lambda o: _cell(o.patch_coverage)),
        ("Median / p90 time (s)", lambda o: f"{_seconds(o.time_median)} / {_seconds(o.time_p90)}"),
        ("Quota wait per fault (s)", lambda o: _seconds(o.waited_mean)),
        ("LLM calls per fault", lambda o: _number(o.calls_mean)),
        ("Tokens per fault", lambda o: _number(o.tokens_mean, 0)),
        ("Crashed", lambda o: str(o.errored)),
    ]
    scored = next(s.overall.top1.total for s in systems if s.name == LINEAGEHEAL)
    lines = [
        r"\begin{table}[t]",
        r"\centering",
        r"\caption{Benchmark Results on the "
        + str(scored)
        + r" Test Faults of Run \texttt{"
        + latex(report.run_id)
        + r"} (Percent, Wilson 95\% Intervals in Brackets)}",
        r"\label{tab:bench}",
        r"\footnotesize",
        r"\setlength{\tabcolsep}{3pt}",
        r"\begin{tabular}{@{}l" + "c" * len(systems) + "@{}}",
        r"\toprule",
        "Metric & " + " & ".join(_label(s) for s in systems) + r" \\",
        r"\midrule",
    ]
    for title, cell in rows:
        lines.append(title + " & " + " & ".join(cell(s.overall) for s in systems) + r" \\")
    lines += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
    return "\n".join(lines) + "\n"


def _by_class(report: BenchmarkReport, systems: list[SystemReport]) -> str:
    count = len(systems)
    separated = {
        fault_class
        for fault_class, row in (report.goals.g4_by_class if report.goals else {}).items()
        if row.separated and row.result == "ahead"
    }
    lines = [
        r"\begin{table*}[t]",
        r"\centering",
        r"\caption{Benchmark Results by Fault Class (Percent, Wilson 95\% Intervals in Brackets)."
        r" $^\dagger$: LineageHeal's Top-1 Lead Over the Best Baseline Is Beyond Chance"
        r" (Paired Exact McNemar Test, $p < 0.05$)."
        r" Pass Rates Are Over Patches Produced; First Attempt Counts Only Patches That Passed"
        r" Without a Revision}",
        r"\label{tab:benchclass}",
        r"\footnotesize",
        r"\setlength{\tabcolsep}{3pt}",
        r"\begin{tabular}{@{}l" + "c" * (3 * count) + "@{}}",
        r"\toprule",
        rf" & \multicolumn{{{count}}}{{c}}{{Acc@1}} & \multicolumn{{{count}}}{{c}}"
        rf"{{Patch pass rate}} & \multicolumn{{{count}}}{{c}}{{First-attempt pass rate}} \\",
        rf"\cmidrule(lr){{2-{count + 1}}}\cmidrule(lr){{{count + 2}-{2 * count + 1}}}"
        rf"\cmidrule(l){{{2 * count + 2}-{3 * count + 1}}}",
        "Fault class (faults) & "
        + " & ".join(_label(s) for s in [*systems, *systems, *systems])
        + r" \\",
        r"\midrule",
    ]
    for fault_class in FAULT_CLASSES:
        scopes = [s.by_class.get(fault_class) for s in systems]
        faults = max((scope.top1.total for scope in scopes if scope), default=0)
        accuracy = [
            DASH
            if scope is None
            else _cell(scope.top1)
            + (r"$^\dagger$" if s.name == LINEAGEHEAL and fault_class in separated else "")
            for s, scope in zip(systems, scopes, strict=True)
        ]
        patches = [DASH if scope is None else _cell(scope.patch_pass) for scope in scopes]
        first = [DASH if scope is None else _first(scope) for scope in scopes]
        label = _CLASS_LABELS.get(fault_class, latex(fault_class))
        lines.append(f"{label} ({faults}) & " + " & ".join([*accuracy, *patches, *first]) + r" \\")
    lines += [r"\bottomrule", r"\end{tabular}", r"\end{table*}"]
    return "\n".join(lines) + "\n"


# -- helpers -------------------------------------------------------------------------------------


def _shown(report: BenchmarkReport) -> list[SystemReport]:
    shown = [s for s in report.systems if s.name not in _HIDDEN]
    return sorted(shown, key=lambda s: s.name == LINEAGEHEAL)  # stable: baselines keep their order


def _strongest_baseline(systems: list[SystemReport]) -> SystemReport | None:
    measured = [s for s in systems if s.name != LINEAGEHEAL and s.overall.top1.value is not None]
    if not measured:
        return None
    return max(measured, key=lambda s: s.overall.top1.value or 0.0)  # ties: the first listed


def _header(report: BenchmarkReport) -> str:
    lockfile = report.manifest.lockfile_sha256 or "unknown"
    return (
        f"% Generated by `lineageheal bench paper --run-id {report.run_id}` from report.json\n"
        f"% (scored {report.generated_at}, lockfile {lockfile[:12]}). Do not edit by hand.\n"
    )


def _label(system: SystemReport) -> str:
    return _LABELS.get(system.name, latex(system.name))


def _cell(rate: Rate) -> str:
    """A rate as `72 (58--83)` in percent, or a dash when nothing was measured."""
    if rate.value is None or rate.low is None or rate.high is None:
        return DASH
    return f"{rate.value * 100:.0f} ({rate.low * 100:.0f}--{rate.high * 100:.0f})"


def _share(rate: Rate) -> str:
    r"""A rate for prose: `72\% (95\% CI 58--83\%)`."""
    if rate.value is None or rate.low is None or rate.high is None:
        return "no measured share"
    return f"{rate.value * 100:.0f}\\% (95\\% CI {rate.low * 100:.0f}--{rate.high * 100:.0f}\\%)"


def _first(scope: Scope) -> str:
    """The first-attempt pass rate, or a dash in a report scored before it existed."""
    return DASH if scope.patch_pass_first is None else _cell(scope.patch_pass_first)


def _seconds(value: float | None) -> str:
    return DASH if value is None else f"{value:.0f}"


def _number(value: float | None, digits: int = 1) -> str:
    return DASH if value is None else f"{value:,.{digits}f}"
