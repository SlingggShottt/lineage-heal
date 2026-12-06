# Review round 1: draft v1 (`paper/drafts/v1_draft.tex`)

Simulated panel: Associate Editor (AE) and three referees. R1 works on data management and lineage, R2 on LLM agents and evaluation, R3 on software engineering, reproducibility and production quality.

**AE recommendation: Major revision.** The system is carefully engineered and the real-data findings are useful. However, the central comparison (Table X) is empty, the live-run evidence is over-read, and the manuscript has production defects that would stop it compiling or render it badly. Please address every point below.

## Referee 1 (data management, lineage)

1.1 **Missing main result.** Table X and the last sentence of the abstract hold TBD placeholders. A Transactions paper cannot rest its claim on a pending run. Either report the run or reframe the paper so its claims match the evidence that exists (system design, real-data calibration, live runs), and keep the abstract free of placeholders.

1.2 **Novelty claim.** "No prior system we know of combines ..." is reasonable, but Table I's ticks come from your reading of other papers. Say so, and hedge the claim to "to our knowledge".

1.3 **Definition of root cause.** Section III says a fault is "injected at, or caused by, an unknown node r*". Define r* operationally: the most upstream node whose values or schema differ from the clean run. Explain how a withheld file (no values at all) maps to a node.

1.4 **Grouping depth is not binding.** The longest path in your graph is 5 edges (Table III), but the grouping depth is 6. In this project, any two signals sharing *any* non-filter ancestor are merged. State this, and discuss what happens on deeper projects. It also explains your stated limitation that two columns of one file always become one incident.

1.5 **Two-kind calendar is coarse.** Fig. 6 shows Saturdays and Sundays as two clusters (-7% and +18%) inside one "other" kind, which forces τ = 0.35 and lets the 26 August report (-33.4%) pass. Discuss a finer partition (per weekday kind) and its cost (fewer history points per kind).

1.6 Eq. (12) (the frontier) is hard to parse: the set difference and union have unclear precedence, and "first_10" of a set is undefined because sets have no order. Use an ordered list.

## Referee 2 (LLM agents, evaluation)

2.1 **Live runs are over-interpreted.** Six runs on one fault, with the prompt, a tool and (per the text) a tool description all changing between groups, cannot support "raised correct diagnoses from one of three to three of three" in the abstract without qualification. At minimum report an exact test: with 1/3 vs 3/3 the one-sided Fisher exact p-value is 0.20. Say plainly that this is a case study.

2.2 **Model identity.** Name the model the live runs used. "Groq provider" is not reproducible.

2.3 **Patch comparison is confounded.** LineageHeal gets two attempts with sandbox feedback; the plain-LLM baseline gets one with none. Patch pass rates will mix "better diagnosis" with "more attempts". Report first-attempt pass rate as well, or state the confound as a threat.

2.4 **Prompt-injection claim.** Delimiting and truncation reduce but do not remove indirect injection risk. Tone down and mention the second line of defence (code-side validation, sandbox environment).

2.5 **Ablations.** The paper attributes gains to lineage, tools and retrieval, but has no ablation that removes one of them. If not run, list it as future work rather than implying it.

2.6 Cost: report the model calls or tokens of the live runs where known (run 1: 6 calls).

## Referee 3 (software engineering, reproducibility, production)

3.1 **Will not compile as is.** `\makecell` is used in Table I but `makecell` is not loaded.

3.2 `\mathbb{1}` from amsfonts does not render a blackboard-bold one; use `\mathbf{1}` or load `bbm`.

3.3 In Algorithm 2 the `\textbf{break}` inside `\If ... \EndIf` is not a `\State`; it typesets on the condition line. Use a proper `\State`.

3.4 Fig. 8 uses two `\addplot` series in an `xbar` axis; pgfplots shifts each series sideways, so the bars will not line up with the tick labels. Set `bar shift=0pt`.

3.5 Fig. 2: several nodes overlap (the bronze row set collides with the bronze column; the file-version node collides with the gold column). Re-layout with table and column on two lines.

3.6 Fig. 1: the dashed arrow from the approver to the knowledge index passes through the database and LLM boxes. Re-route it.

3.7 Table V: the "Total (seed / test)" row shows 35/35/35, which are totals, not seed/test. The unit-change injection reads ×10^1..3, but the corpus contains a ×10^4 case.

3.8 Table IX (live runs) and Table III are likely wider than a column. Use `p{}` columns.

3.9 `\cn` adds `\small` inside `\footnotesize` tables, making code larger than its surroundings. Add `\usepackage[T1]{fontenc}` so `<`, `>` and `"` render correctly in typewriter text.

3.10 **Reproducibility.** Give versions of the key components (dbt Core, dbt-duckdb, DuckDB, sqlglot, LangGraph, fastembed) and the licence. "About 22,000 lines of Python" should separate package and test code.

3.11 IEEE style: index terms should be in alphabetical order; references must be numbered in order of first citation (they are not: [1] is cited third).

## AE summary of required changes

- Remove placeholders from the abstract and reframe claims (1.1, 2.1).
- Operational definition of r* (1.3), frontier as an ordered list (1.6).
- Discussion: non-binding depth (1.4), calendar granularity (1.5), attempts confound (2.3), ablations (2.5), injection limits (2.4).
- Name the model and versions (2.2, 3.10).
- Fix every production defect (3.1 to 3.9, 3.11).
