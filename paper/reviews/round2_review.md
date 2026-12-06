# Review round 2: revised draft v2 (`paper/drafts/v2_after_round1.tex`)

**AE recommendation: Minor revision.** The authors addressed the round-1 points: the abstract no longer depends on missing results, the live runs are framed as a case study with an exact test, the model and versions are named, and the production defects are fixed. The points below remain.

## Referee 1

2.1 **Table II is too wide.** The "Tests" column holds four typewriter names on one line and will overrun the column. Use a `p{}` column.

2.2 Eq. (5) uses dow(t) ≤ 5 without saying how weekdays are numbered. State ISO numbering (Monday = 1).

2.3 **Rule votes are incomplete.** Section IV-D lists votes for some checks, but not what the volume monitor or a singular test votes. From the description, any unlisted check votes "unknown". Say so. It matters because a halved file trips the volume monitor, so its rule class is "unknown" until the model refines it.

2.4 Section II mentions Elementary without a citation.

2.5 Section IV-B says "a move beyond 25% in the main EQ series only warns". Say whether a warning tier exists for NAVs too.

## Referee 2

2.6 Algorithm 2, line 10: `\Return` is not inside a `\State`.

2.7 **Abstract length.** About 265 words; IEEE asks for 150 to 250. "A weekday rule had failed a healthy holiday report by 92%" is also hard to parse.

2.8 The Introduction says monitors "flag a null price or a half-empty file within minutes". Nothing in the paper measures this. Reword without the time claim.

2.9 The conclusion's "LineageHeal shows that ..." claims more than the evidence supports while the benchmark is pending. Use "suggests" and tie it to the evidence.

2.10 Define "fix" once. The paper uses fix, patch and suggestion interchangeably in places. A fix is either a patch (cause in dbt) or a suggestion (cause outside).

## Referee 3

2.11 Fig. 1: the signals-to-Detector arrow runs at a slight slant (its two ends are at different heights). The "planned" learning arrow's label is long and will sit on other arrows. Shorten it.

2.12 **Ethics and data use.** The system scrapes public websites. Add a short statement: request spacing, identification, storage of files as published, acknowledgement of RBI as the source of the FBIL rates, and no personal data.

2.13 Section V-C should say how benchmark isolation is achieved for LineageHeal (a per-fault copy of the index), not only that the builder refuses test cases.

## AE

Please also re-check that every figure and table is discussed in the text, and that captions can be read on their own.
