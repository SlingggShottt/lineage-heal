# Review round 3: revised draft v3 (`paper/drafts/v3_after_round2.tex`)

**AE recommendation: Accept with minor editorial changes, conditional on the benchmark run.** The manuscript is now accurate about what it shows. The design sections are clear, every formula is defined, and the real-data and live-run evidence is presented with suitable caution. Acceptance as a Transactions paper still depends on filling Table X; until then it is best suited to a venue that takes system papers with preliminary evaluation. The editorial points below should be fixed in the final version.

## Accuracy

3.1 **Ethics statement overclaims.** It says the loaders "identify themselves", but Section IV-A's source notes (and the design) show that NSE rejects a non-browser client, so the NSE loaders send a browser-like User-Agent. Say this openly. "Stop a backfill when a site refuses" holds for the FBIL loader; say which loader.

3.2 **Live-run confounds.** The text says the prompt, the tool and the tool's description changed *between* the groups. The tool's description changed *within* the last group (after the first of runs 4 to 6). Correct this.

3.3 The survey citation reads "67 data incidents a month per organization". The survey reports an average across respondents. Reword to match.

3.4 Section IV-H omits how a rate-limit refusal is handled (straight to the next provider). Section IV-G omits that a patch failing the allowlist or size checks is returned once with the reason before any build. Both matter for the cost of a run.

## Clarity

3.5 Table VIII (calibration) has four rows that the text never discusses: par value against face value, the corporate-action parser, the split adjustment and the price-range rule. Every table row should be explained. Add a short paragraph.

3.6 Table X: the caption should say that TBD cells are produced by the scoring code after the full run, so a reader of a preprint is not misled.

## IEEE style

3.7 References are not numbered in order of first citation. Reorder the bibliography.

3.8 Use American spelling consistently ("license", "catalog").

3.9 Language check: no em dashes, no filler, no unsupported superlatives. Verbs are mostly concrete. A few stock phrases remain ("worth a sentence"); replace them with direct statements.

## Remaining condition (outside the authors' editorial control)

3.10 Run the full benchmark (`lineageheal bench run` for the three systems and both held-out cases, then `bench report`), fill Table X and the abstract sentence that is commented out, and report the per-class results and first-attempt patch pass rate in a second table.
