# Design and Architecture — LineageHeal

| | |
|---|---|
| **Status** | Baseline for build |
| **Last updated** | Week 2 |
| **Related** | [SRS](SRS.md) · [Tech stack](techstack.md) · [Style guide](style_guide.md) · [Context](context.md) |

## 1. Purpose

This document explains how LineageHeal is put together: its components, data flows, agent design, data models, deployment and the reasoning behind them. Requirements live in the SRS; this document describes how they are met. Significant decisions are summarised in [context.md](context.md#key-decisions) and recorded in detail as ADRs in `docs/adr/`.

## 2. System context

```mermaid
flowchart LR
    subgraph Sources["Public data publishers"]
        NSE["NSE"]
        AMFI["AMFI"]
        FBIL["FBIL"]
    end

    LH["LineageHeal"]

    subgraph Services["External services"]
        LLM["Gemini / Groq"]
        LS["LangSmith"]
        GH["GitHub<br/>repo, App, Actions"]
    end

    ENG["Approver"]
    VIS["Viewer"]

    Sources -- daily files --> LH
    LH -- prompts --> LLM
    LH -- traces --> LS
    LH -- PRs, issues --> GH
    GH -- schedules, runs --> LH
    ENG -- review, approve --> LH
    VIS -- browse read-only --> LH
```

## 3. Runtime topology

```mermaid
flowchart TB
    subgraph GA["GitHub Actions"]
        PIPE["pipeline.yml<br/>ingest + dbt"]
        HEAL["heal.yml<br/>agents"]
        BENCH["benchmark.yml"]
        CI["ci.yml"]
    end

    subgraph Data["Data plane"]
        R2[("Cloudflare R2<br/>raw files")]
        MD[("MotherDuck<br/>prod warehouse")]
        DDB[("Local DuckDB<br/>sandbox, bench")]
    end

    PG[("Neon Postgres + pgvector<br/>app state, lineage, knowledge,<br/>Dagster runs")]

    subgraph Serve["Serving"]
        API["FastAPI on Render"]
        WEB["React on Cloudflare Pages"]
    end

    PIPE --> R2
    PIPE --> MD
    PIPE --> PG
    PIPE -- failure --> HEAL
    HEAL --> PG
    HEAL --> DDB
    HEAL --> MD
    HEAL -- PRs, issues --> GHR["GitHub repository"]
    BENCH --> DDB
    BENCH --> PG
    WEB --> API
    API --> PG
    API -- merge, close, dispatch --> GHR
```

Design choices worth noting:

- **Heavy work runs in GitHub Actions, not on the API host.** Render's free instance has 512 MB of memory and sleeps when idle, so the API only serves reads and records decisions. Healing, benchmark runs and post-decision indexing all execute as workflows.
- **Two warehouses, one dbt project.** `prod` targets MotherDuck. `dev`, `ci` and `bench` target local DuckDB files. The sandbox and the benchmark never touch MotherDuck, which protects its free compute allowance.

## 4. Repository structure

See the repository map in [CLAUDE.md](../CLAUDE.md#repository-map). Each Python subpackage under `src/lineageheal/` owns one concern and depends only on `core` and on packages below it in this order:

```
core  ←  store  ←  ingestion, lineage, llm, vcs, rag  ←  agents  ←  orchestration, api, benchmark
```

`api` and `orchestration` never import each other. A command-line entry point, `lineageheal` (built with Typer), exposes `ingest`, `backfill`, `detect`, `heal`, `index` and `bench` commands so that GitHub Actions and developers use the same code path.

## 5. Data architecture

### 5.1 Raw zone (R2)

```
raw/source=<source>/dataset=<dataset>/trade_date=<YYYY-MM-DD>/<sha256-prefix>__<original_filename>
```

- Files are stored exactly as published (compressed where the source compresses them).
- The SHA-256 prefix (first 16 hex characters; the full digest is stored as object metadata) makes a changed re-publication a new object instead of an overwrite (FR-ING-05). An identical file resolves to the existing key and is skipped. Reading a file re-checks its hash against the key.
- File names are reduced to `A-Za-z0-9._-` before they enter a key.
- `RAW_ZONE_BACKEND` selects `r2` (the bucket) or `local` (a directory, `.data/raw` by default). Tests, offline development and benchmark sandboxes use `local`, so they cannot touch the production bucket.
- Every attempt is recorded in the `ingestion_log` table (FR-ING-06).
- Benchmark and sandbox copies live outside the raw zone (`bench/` prefix or a local directory), so injected faults can never contaminate production data.

### 5.2 Source datasets

| Source | Dataset | Bronze model |
|---|---|---|
| NSE | `cm_bhavcopy` (CM-UDiFF) | `brz_nse__cm_bhavcopy` |
| NSE | `security_master` | `brz_nse__security_master` |
| NSE | `corporate_actions` | `brz_nse__corporate_actions` |
| AMFI | `navall` | `brz_amfi__navall` |
| FBIL | `reference_rates` | `brz_fbil__reference_rates` |

#### Source access details

Filled in by the data spikes (LH-012, LH-013, LH-080).

| Dataset | URL pattern | Format | Headers needed | Publication time (IST) | History available | Reachable from Actions |
|---|---|---|---|---|---|---|
| NSE `cm_bhavcopy` | `https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_YYYYMMDD_F_0000.csv.zip` | Zip holding one CSV: 34 columns, ISO dates, LF endings, two-decimal prices, about 3,700 rows | Browser-like User-Agent and `Accept` headers; see [NSE findings](#nse-findings) | About 16:30 IST on the trade date | UDiFF back to at least 2 Jan 2024; old format until 5 Jul 2024 | Not tested yet (check in LH-033) |
| NSE `security_master` | `https://nsearchives.nseindia.com/content/cm/NSE_CM_security_DDMMYYYY.csv.gz` | Gzipped CSV with 120 named columns, about 38,100 rows, regular (no ragged or quoted lines) | As above | About 20:20 IST | Not available for 2 Jan 2024 (404); earliest date unknown | Not tested yet |
| NSE `corporate_actions` | `https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date=DD-MM-YYYY&to_date=DD-MM-YYYY` | JSON array of objects | As above; answered without cookies in the spike | Not measured | Date ranges back to at least Jan 2024 | Not tested yet |
| AMFI `navall` | `https://portal.amfiindia.com/DownloadNAVHistoryReport_Po.aspx?frmdt=DD-Mon-YYYY&todt=DD-Mon-YYYY` (set both to the same date). Live snapshot: `https://portal.amfiindia.com/spages/NAVAll.txt` | Semicolon-delimited text, UTF-8, CRLF; see [AMFI findings](#amfi-findings) | None; the default curl User-Agent worked | Evening; not yet published at 18:47 IST on the same day, and the live file was last modified 15:27 IST on 19 Oct 2026 | From at least 2 Jan 2024 (tested), one request per date | Not tested yet (check in LH-033) |
| FBIL `reference_rates` | Through the RBI Reference Rate Archive, which republishes them: `https://www.rbi.org.in/scripts/ReferenceRateArchive.aspx`. A form: GET it, POST a date range and currencies, then POST the Excel download event; see [FBIL findings](#fbil-findings). `fbil.org.in` itself offers no file or API | An HTML table named `BankWise.xls`: `Date` and one column per currency, four decimals, newest first, CRLF | The project User-Agent and the session cookie were enough; `robots.txt` answers 418 | Not measured | At least 1 Jan 2024 (697 business days in one download); earlier dates not tested | Not tested yet (check in LH-033) |

#### NSE findings

Measured on 19 October 2026 (LH-012) with about 16 requests, spaced at least four seconds apart, from a home network (not yet from a GitHub Actions runner).

- **The project User-Agent is rejected.** NSE sits behind Akamai. A request identifying itself as `lineageheal/0.1` was reset (curl error 92, an HTTP/2 stream reset), with or without `Accept` headers. A Chrome-style User-Agent with `Accept` and `Accept-Language` headers was served over HTTP/2 and HTTP/1.1. NSE loaders therefore send a browser-like User-Agent (as the data rules in CLAUDE.md anticipate), keep the three-second spacing, and never retry in a tight loop.
- **The loader** (`ingestion/nse.py`) stores the zip exactly as published after checking it is an intact zip (a damaged, truncated or HTML response is rejected, never stored), and reports a 404 as `no_data`. A 404 is normal for weekends and holidays but is also what NSE returns before publication or when a file is genuinely missing, so telling those apart needs the exchange calendar (LH-016). Verified live: the stored zip for 16 Oct 2026 was byte-identical (same SHA-256) to a manual download.
- **The reference loaders** (`NseSecurityMasterLoader`, `NseCorporateActionsLoader`) share the bhavcopy loader's flow: the file is validated (a complete gzip, or a JSON list), stored as published, and a 404 is `no_data`. The corporate actions API filters by **ex-date**: a one-day query returns that day's actions (4 on 16 Oct 2026) or `[]`, which is reported as `no_data` and not stored. Two requests seconds apart returned identical bytes, but hours later the same four records came back in a different order, so a later ingest stores a new version with the same content. Bronze reads every version, and silver must deduplicate corporate actions by content (D-21), never by position. A security master for 2 Jan 2024 is `no_data`. Both are loaded with `lineageheal ingest nse --dataset security_master|corporate_actions`.
- **A missing file is HTTP 404.** Saturday 17 Oct 2026 and the old-format URL for 8 Jul 2024 both returned a 3.4 KB HTML error page with status 404. This differs from AMFI, which answers 200 with an HTML page.
- **Two formats exist side by side.** The old files live at `.../content/historical/EQUITIES/YYYY/MON/cmDDMONYYYYbhav.csv.zip` and were served up to 5 Jul 2024 (404 from 8 Jul). UDiFF files were served for every date tried back to 2 Jan 2024. The July 2024 change was therefore a change of publication, and both formats overlap from January to July 2024. Backfills use UDiFF only (D-20); old-format files are the held-out schema-drift case.
- **UDiFF itself has two header layouts (found loading 2024, LH-016).** The 117 files from 1 January to 20 June 2024 have a header with 35 fields and rows of 34: it ends in a comma and names the reserved columns `Rsvd01` to `Rsvd04`. From 21 June 2024 the header has 34 fields and `Rsvd1` to `Rsvd4`. Read without `null_padding`, DuckDB cannot find the columns of an early file alone, and read together with later files returns every column of the early ones as NULL: 316,322 rows lost silently, caught only because the bronze `not_null` checks failed loudly. The bronze source therefore sets `null_padding`. The two layouts hold the same data in the same order, so nothing else changes.
- **The two formats hold the same data.** For 5 Jul 2024 both have 2,775 rows (1,906 `EQ`), and every row matches on close, volume, value and trade count. The pair is ground truth for a replay (fixtures in `tests/fixtures/nse/`).
- **What changed between the formats:**

  | Old | UDiFF | Note |
  |---|---|---|
  | `SYMBOL` | `TckrSymb` | |
  | `SERIES` | `SctySrs` | |
  | `OPEN`, `HIGH`, `LOW`, `CLOSE` | `OpnPric`, `HghPric`, `LwPric`, `ClsPric` | |
  | `LAST`, `PREVCLOSE` | `LastPric`, `PrvsClsgPric` | |
  | `TOTTRDQTY`, `TOTTRDVAL` | `TtlTradgVol`, `TtlTrfVal` | |
  | `TIMESTAMP` (`05-JUL-2024`) | `TradDt` (`2024-07-05`) | date format changes |
  | `TOTALTRADES` | `TtlNbOfTxsExctd` | |
  | `ISIN` | `ISIN` | unchanged name; column moves from last to seventh |
  | trailing empty column | none | the old header and rows end with a comma |
  | not present | `FinInstrmId`, `FinInstrmNm`, `SttlmPric`, `BizDt`, and about 17 constant or empty columns (segment, expiry, strike, option type, open interest, reserved fields) | new in UDiFF |

  Numbers also change shape: prices always have two decimals in UDiFF (`990.00`) but trailing zeros are trimmed in the old format (`990`).
- **Security master.** A regular CSV: 120 named columns, 38,107 rows on 16 Oct 2026, every line with exactly 120 fields and no quoting, so DuckDB reads it without special options. (An earlier version of this note called the rows ragged; that was a misreading of a truncated header, corrected in LH-018.) It includes dummy instruments such as `011NSETEST`. No file was served for 2 Jan 2024, so the master is effectively a snapshot captured from now on, and silver conformance for older dates must cope with symbols that are missing from it.
- **`EQUITY_L.csv`** (`.../content/equities/EQUITY_L.csv`) is a latest-only list of about 2,620 equities, not addressable by date, with leading spaces in some header names.
- **Corporate actions are an API, not an archive file.** It returned 27 records for 1 to 16 Oct 2026 and 15 for 1 to 15 Jan 2024, with fields `symbol`, `series`, `isin`, `subject`, `exDate`, `recDate`, `bcStartDate`, `bcEndDate`, `ndStartDate`, `ndEndDate`, `faceVal`, `comp`, `ind` and `caBroadcastDate`. Completeness against NSE's website was not checked. Because it lives on the main site rather than the archive host, it is the most likely endpoint to be rate limited or blocked; fetch it with wide date ranges and few requests.
- **Publication times.** The bhavcopy zip entry is stamped 16:30 IST and the file was last modified at 16:33 IST on the trade date. The security master was last modified at 20:22 IST.

#### AMFI findings

Measured on 19 October 2026 (LH-013) with a handful of requests, spaced a few seconds apart.

- **Two endpoints, two layouts.** The live snapshot has the columns `Scheme Code; ISIN Div Payout/ ISIN Growth; ISIN Div Reinvestment; Scheme Name; Plan; Option; Net Asset Value; Date`. The history report has `Scheme Code; NAV Name; Plan; Option; ISIN Div Payout/ISIN Growth; ISIN Div Reinvestment; Net Asset Value; Date`. Names and order differ, so bronze must select columns by header name, never by position.
- **The live file is not date-addressable.** It is a snapshot of the latest NAV per scheme and held 829 distinct NAV dates (8,035 rows dated Friday 16 Oct, 709 dated Sunday 18 Oct, the rest older). The history report returns exactly one NAV date per file, so the loader uses it, which keeps ingestion idempotent per trade date (D-19).
- **Row types.** Data rows have eight fields. Blank lines (a single space in the live file), category lines such as `Open Ended Schemes(...)` and fund-house names are interleaved with them. Bronze must keep only lines with eight fields. Category lines can contain non-ASCII characters (a curly apostrophe), so read the file as UTF-8.
- **Weekends are partial, not missing.** Saturday 17 Oct 2026 returned 603 rows (83 KB) against 8,747 on Thursday 15 Oct. Row-count monitors, not file existence, will catch a truncated weekday file. Behaviour on a full market holiday has not been observed.
- **No data is an HTML page, not an error.** For a date with no NAVs (tested with a future date) AMFI answers HTTP 200 with a `text/html` page containing "No data found on the basis of selected parameters for this report". Real reports are `text/plain`. The loader treats the marked page as "no data", and any other HTML as a failure.
- **Reports for past dates are not immutable.** Two downloads of the 15 Oct 2026 report 40 minutes apart held the same 8,747 rows, but AMFI had corrected one: the Plan for scheme 154764 changed from blank to "Direct Plan", and the section order shifted. The raw zone keeps the second version as a new object and leaves the first untouched (FR-ING-05). Row order must never be relied on.
- **Placeholders differ.** Plan and Option are blank on about 40% of live-file rows. A missing ISIN is always `-` in the live file (799 rows in the first ISIN column, 9,795 in the second) but an empty string in the history report (about 640 rows in the first column), with a stray `-` in one or two rows. Bronze should treat both as null.
- **Size and cost.** A single date is about 1 MB and takes under a second. Backfilling from 1 January 2024 is roughly 700 requests, about 35 minutes at one request every three seconds.
- **Backfill in practice (LH-035).** The last 13 weeks (24 July to 22 October 2026) were backfilled for real: 91 AMFI days, 62 NSE trading days, 58 days of corporate actions and the latest security master, about 220 requests in 11 minutes at the default spacing, none failed. They occupy 87 MB raw plus 38 MB of unzipped bhavcopies, because weekend and holiday AMFI reports are small (about 100 KB against 1.2 MB); the whole range from 2024 would be about 1 GB, about 2,500 requests and about two hours.
  - **A re-run carries on.** `backfill` does not ask for a day it already has: it lists what the raw zone holds for the date (local or R2) and skips it, so an interrupted run resumes and a finished one is repeated in about a second with no request. A day with no file is asked for again, because it may have appeared since (a re-run of NSE therefore re-asks only the weekday holidays). `--refresh` downloads stored days again, which is how to pick up a corrected AMFI report, since AMFI republishes past ones. `--skip-weekends` saves the requests NSE would answer with nothing, at the price of missing a special weekend session; AMFI publishes at weekends, so it should not be used there.
  - **What 13 weeks taught.** Eight days of data had hidden three problems that a quarter of it exposed at once; they are described under the anomaly monitors and the price-range check below.
- **Date format** is `DD-Mon-YYYY` in both the query and the data.
- **Precision.** History NAVs have at most four decimal places. 476 live-file NAVs have more, up to eight, so a `DECIMAL(18, 4)` column fed from the live file would silently round them, which is another reason to use the history report.

#### FBIL findings

Measured on 29 October and 25 November 2026 (LH-080) with fifteen requests to `rbi.org.in` in all (LH-080, LH-109), at least three seconds apart. The decision is D-81.

- **No route at FBIL itself.** `fbil.org.in` is a JavaScript application behind reCAPTCHA; its readable text is a single line, so its terms could not be read either. The RBI Reference Rate Archive republishes the same rates: RBI's homepage labels its exchange rates "(Source : FBIL)". One date was compared with FBIL's own site: USD/INR for 20 November 2026 is 92.9699 on both. The other currencies and other dates were not compared.
- **A form with three steps, no captcha and no login.** The page is ASP.NET WebForms. (1) GET it, keeping the session cookie and the hidden `__VIEWSTATE`, `__VIEWSTATEGENERATOR` and `__EVENTVALIDATION` values. (2) POST them back with the currency boxes (`chkUSD`, `chkGBP`, `chkEURO`, `chkYEN`; the page also offers AED, IDR and RUB), `txtFromDate` and `txtToDate` as `DD/MM/YYYY`, and `btnSubmit`. (3) POST again with `__EVENTTARGET=lnkDownloadExcel` and the new hidden values from step 2's page. The date boxes are read-only in a browser, but the server accepts typed values. Every request carries the project User-Agent and a `Referer` of the page itself. **Step 2 is optional:** the download event works straight from the first page's hidden fields with no search before it, and the same fields served three posts in a row, so one date costs one POST after one GET per session.
- **The download is HTML, not Excel.** The answer is `application/vnd.ms-excel` with `Content-Disposition: attachment; filename="BankWise.xls"`, but the body is a `<table>` with tab-indented rows and CRLF line endings. The header cells are `Date`, `USD (INR / 1 USD)`, `GBP (INR / 1 GBP)`, `EUR (INR / 1 EUR)` and `JPY (INR / 100 JPY)`. DuckDB cannot read it, so like the NSE zips (D-22) it needs a derived staging step that turns the table into the CSV dbt reads, while the raw file stays as published. A real five-day sample is `tests/fixtures/fbil/reference_rates_2026-11-16_2026-11-20_sample.xls`.
- **Units differ by currency.** The yen is quoted per 100 yen and the others per unit, so silver must carry the unit explicitly; it is also a natural unit-change fault for the benchmark.
- **One download covers the backfill.** A single range of 1 January 2024 to 20 November 2026 for the four currencies returned 697 rows (70 KB). A range would make a backfill three requests; a single date costs one request, so a backfill date by date is about 755 weekday requests, roughly 40 minutes at three seconds. Dates before 2024 and the largest range the form allows were not tested.
- **Business days only.** 697 rows against 755 weekdays in the range, so there is no row on a holiday and a missing day cannot be told from one, the same problem NSE had (D-36). FBIL has its own calendar seed, `seed_calendar_fbil` (LH-108, D-103, section 5.3).
- **A day with no rate is a header-only table.** A Saturday (21 November 2026) returned the same download with only the header row, HTTP 200 and 300 bytes, not an error page, so a table without data rows means no data.
- **Not measured.** When the day's rate appears; what the page returns after a block; how long the first page's hidden fields stay valid; whether it is reachable from a GitHub Actions runner (LH-033).
- **RBI's rules.** `https://www.rbi.org.in/robots.txt` answers HTTP 418 ("Unauthorised Access") to every client tried, so its crawler rules could not be read. The Disclaimer and Website Policies page (`/Scripts/Disclaimer.aspx`) never mentions crawling, scraping, robots or automated access. It does say RBI "reserves all right to deny or restrict access to this Web Site to any particular person, or to block access from a particular Internet address", and under Copyright Policy that the material "may be reproduced accurately and without modification, subject to appropriate acknowledgement of the RBI as the source". The sentence "caching and links to, and the framing of this Web Site or any of the contents are prohibited" sits under "Links to this Web Site from other web sites" and reads as a linking rule, but is not explicit. So the loader stays polite (a clear User-Agent, three seconds between requests, no request for a range it already holds), stores the file unmodified and credits RBI as the source. If RBI blocks the loader, the fallback is a file downloaded by hand in a browser and placed in the raw zone.

### 5.3 Lakehouse layers (dbt)

| Layer | Responsibility | Example models |
|---|---|---|
| Bronze | Read raw files, apply types, rename to project conventions, add `_source_file`, `_ingested_at` | `brz_nse__cm_bhavcopy`, `brz_amfi__navall` |
| Silver | Clean, deduplicate on keys, conform units and identifiers, join reference data | `slv_nse__equity_eod`, `slv_nse__securities`, `slv_nse__corporate_actions`, `slv_amfi__nav`, `slv_fbil__reference_rates` |
| Gold | Business-ready tables for consumers | `gld_equity_daily_prices`, `gld_mf_nav_daily`, `gld_fx_reference_rates`, `gld_market_daily_summary` |

**How bronze reads the raw zone.** Each raw dataset is a dbt source whose location is a DuckDB `read_csv(...)` over the raw-zone folder, so raw files are the first node of every lineage path. The folder comes from `RAW_ZONE_DIR`, the setting the loaders write to; this local-path mode serves `dev`, `ci` and `bench`, and reading from R2 on `prod` is LH-082. `brz_amfi__navall` shows the pattern:

- Columns are matched by header name, not position. A renamed column makes the model fail (the schema drift surfaces in dbt, where lineage can trace it), while an added column is ignored.
- Blank lines, category headings and fund-house names are dropped, but any line with a scheme code or another value is kept, so a damaged data row reaches the tests instead of vanishing.
- Values that do not convert become null and are reported by `not_null` tests. A singular test checks that every row's NAV date equals the trade date of the folder it was stored in.
- Bronze reads every stored version of a report, so a day AMFI republished appears once per version, told apart by `_source_file`. Silver chooses which version to keep (D-21).

**NSE zips are staged (D-22).** The NSE bhavcopy is a zip archive. DuckDB cannot read zip natively (it does read gzip, which the security master uses), and the raw zone keeps the zip as published (D-02). So the NSE loader also unzips each stored file into a sibling `staged/` area of the same store, and dbt reads from there:

```
raw/source=nse/dataset=cm_bhavcopy/trade_date=D/<hash>__BhavCopy_..._0000.csv.zip     as published
staged/source=nse/dataset=cm_bhavcopy/trade_date=D/<hash>__BhavCopy_..._0000.csv      derived
```

The staged key is derived from the raw key, so the hash prefix still says which raw version a row came from, and staging is idempotent: re-running an ingest repairs a missing staged copy, and the whole area can be rebuilt from the raw zone. Raw bytes are never touched. Staging checks the raw object's hash, accepts only single-file zips, and refuses one that would expand beyond 256 MB. Alternatives considered: a DuckDB community extension that reads zip (it works, but loads third-party binary code at run time, in every CI run, and its behaviour on MotherDuck is unknown) and a dbt-duckdb Python model (it would hide the SQL from column-level lineage).

**FBIL tables are staged too (D-81, D-82).** The FBIL download is an HTML table that is named `.xls`, which DuckDB cannot read either, so the same staged area holds a CSV of it:

```
raw/source=fbil/dataset=reference_rates/trade_date=D/<hash>__reference_rates_D.xls     as published (an HTML table)
staged/source=fbil/dataset=reference_rates/trade_date=D/<hash>__reference_rates_D.csv  derived
```

`HtmlTableStager` follows the zip stager's rules (a derived key, idempotent, hash checked, raw bytes untouched) and adds those of a table: exactly one table, closed, with rows of equal width, UTF-8 and under 16 MB. It writes the text of each cell and nothing else, so dates stay `DD/MM/YYYY` and rates stay text, and it does not check column names. Typing and naming belong to the bronze model, so a renamed column or a changed date format fails there, with its lineage, instead of at ingestion. The loader runs the same table check before it stores a file, so a block page or a cut-off download is never kept as a raw file.

`brz_nse__cm_bhavcopy` follows the same pattern over the staged files. Its checks are `not_null` on the key and price columns and on the ISIN (every row of every file from January 2024 has one, LH-143), "not negative" on prices, volume and turnover, uniqueness per day, symbol, series and file, a date-match test, and a range test (the high is never below the low, the close lies between them, and the high is at most twice the low, judged on the share of a file: from January 2024 to November 2026 no file had more than one row wider than that, and none had more than 0.29% of its rows out of range under all the rules, against a limit of 0.5%). A file in the pre-July-2024 format is rejected, because its column names do not match: alone it fails the model, and next to a healthy file it shows up as missing values.

`brz_nse__security_master` reads the gzipped CSV directly (DuckDB handles gzip) and `brz_nse__corporate_actions` reads the JSON arrays with `read_json`. Both match columns or keys by name, so a renamed one fails the model (matching ignores letter case, so `exDate` and `exdate` are the same). Details worth knowing:

- NSE counts dates in **seconds since 1980-01-01**, and uses 0 for "not set"; 616 of 38,106 instruments have no listing date. Verified by decoding RELIANCE to its real 29 November 1995 listing.
- The security master's par value is in **paise**: 1000 means Rs 10. Corporate actions publish face value in rupees, and every instrument present in both was exactly 100 times larger in the master. Bronze keeps the published unit (`par_value_paise`); a silent switch to rupees would pass every bronze check, so silver catches it with a cross-feed check (below), and it is a unit-change fault for the benchmark.
- A corporate action's face value (`faceVal`) is the company's face value **when the file is fetched**, not on the ex-date, while the security master is a dated snapshot (LH-122). Fetched in the 27 October 2026 backfill, TDPOWERSYS's dividend of 5 August 2026 says Re 1, the face value after its split from Rs 2 on 24 August, and BLSE's dividend of 8 September says Rs 5, after its split from Rs 10 on 6 October. A daily run fetches on the ex-date and sees the face value of that day; a backfill does not.
- NSE writes `-` where a corporate action field does not apply, which bronze turns into null. The action's meaning stays as free text in `subject`; classifying it is silver's job.
- A day with no corporate actions has no file, and a model whose source has no files at all fails (for example a fresh environment where nothing was ingested); that is deliberate, since a missing source is a real failure.

`brz_fbil__reference_rates` reads the staged CSVs of the FBIL tables (D-81, D-82). It stays wide, one row per date as the file has it, and names the yen column `jpy_inr_per_100` because FBIL quotes it per 100 yen; silver unpivots it to one row per currency and converts the yen (LH-025). Its checks are `not_null` on every column, `positive` on the four rates, `unique` on `_source_file` (a file holds one date, so more rows mean a range came back), and a date-match test (the date inside the file equals the folder's trade date). Each kind of damage trips exactly one of them, which a scenario test per fault shows. A rate in the wrong scale that is still positive, such as the yen per unit, passes bronze: it needs the rate's history, which the move check on the silver table reads (section 5.4). Like the other bronze models it fails when no FBIL file has been stored at all, so a fresh environment needs one `lineageheal ingest fbil --date <date>` first.

**Silver: choosing a version (D-21, D-26).** A day's file can be republished, and bronze keeps every version. Silver keeps one: the version that arrived last.

- `brz_meta__raw_file_versions` has one row per stored raw file: source, dataset, trade date, the 16-character hash that names the version, size, and `arrived_at`. Arrival time is the file's modification time, read in SQL from the storage layer without opening the file. Raw objects are write-once, so that is when the version was stored. Only raw objects are listed, never the staged copies.
- The macro `latest_version_rows` joins a bronze model to the latest version of each trade date. Bronze rows carry their version in `_source_file` (the `<hash>__` prefix).
- **Why file times and not the Postgres log:** `dbt build` stays independent of a database (CI, and the benchmark sandbox, which must not depend on a server), and a metadata-only read of 60 files took 0.03 s. The ingestion log records the same fact and remains the authoritative record; reconciling the two is LH-086. The weakness of file times is that copying or restoring a raw zone resets them.
- **Fail-open:** a trade date missing from the versions model keeps all its rows instead of losing them, so a stale versions model shows up as duplicate keys in the uniqueness tests rather than as missing data.
- **Gating:** `dbt build` skips models downstream of a failed test, so a bad republication that fails a bronze check never reaches silver. A bad version that passes bronze would be chosen if it is the latest.

`slv_amfi__nav` is the first silver model: one row per scheme per date from the latest version, with plan and option conformed to a small vocabulary (`direct` or `regular`; `growth`, `idcw` or `bonus`). Only unambiguous text is mapped. 662 of 10,056 real rows (6.6%) publish no plan, and silver leaves them null rather than guess from the scheme name, because a name such as "Regular Savings Fund - Direct Plan" contains both words.

**Silver for NSE.**

- `slv_nse__securities` is a daily snapshot of the instrument list from the latest stored version of each day's master, with par value converted from paise to rupees. Only days with a stored master have a snapshot.
- `slv_nse__equity_eod` has one row per instrument per day from the latest bhavcopy, plus `change_pct` against the previous close. **NSE's previous close is not adjusted for splits** (BANSALWIRE showed -80.5% on its 5-to-1 split day), so a later price-jump check must consult corporate actions (LH-028).
- `slv_nse__corporate_actions` parses each description into a type and its numbers: `dividend`, `distribution` (InvITs and REITs), `interest`, `split`, `bonus`, `rights`, `buyback`, `demerger`, `meeting`, `capital_reduction`, `redemption`, `arrangement`, `rights_securities` or `other`. Built against 1,849 real actions (520 distinct descriptions in 112 shapes) it classified all but 3 real ones: "Scheme Of Arrangement - Bonus NCRPS", deliberately not a plain bonus. The wording varies a lot (`Rs`, `Re`, `Rs.`, `Rs5`, `Per Sh`, double spaces, a missing currency on rights premiums), so matching uses a lower-cased, whitespace-collapsed copy. A dividend announced with a special dividend has its payments added (checked: 120 + 60 = 180). A distribution lists its total first. The full backfill from January 2024 (LH-088) added three rarer spellings, each rewritten as `rs <amount>` before the numbers are read: a dash before the amount (`Rs - 26`, `Rs -10`), the amount after "Per" (`Rs Per 0.50 Share`) and the amount before the currency (`1 Rs Per Share`). If a recognised type loses its numbers, `assert_slv_nse__corporate_actions_are_fully_parsed` fails, which is how a change in NSE's wording would surface; a dividend whose description holds no number at all (`Dividend - Rs  Per Sh/`, SIYSIL on 15 July 2024) is excused, because NSE left the amount out and there is no wording to parse. Unrecognised wording is a warning. NSE can also list one action twice with different date fields (Norben Tea's EGM on 23 December 2024, once with a record date and once with book-closure dates): bronze keeps both rows, its uniqueness check (`brz_nse__corporate_actions_one_row_per_action`) includes those dates so an exact repeat is still caught, and silver merges them into one row carrying every date given. NSE reorders the same records between requests, so nothing depends on their order. Until July 2025 NSE also listed general meetings (843 from January 2024, as "Annual General Meeting", "Extra Ordinary General Meeting" and three other spellings); they are `meeting`, and a meeting with a dividend stays a dividend. A consolidation ("From Re 1 Per Share To Rs 10 Per Share", VERTOZ on 25 June 2025) is a split in reverse, so gold divides the share count by ten; the parse check requires a sub-division to lower the face value and a consolidation to raise it. "Distributn" and a rights ratio written "11: 50" are read too (LH-143). Capital reductions, the redemption of government securities, schemes of arrangement (bonuses of NCRPS) and a rights issue of other securities (QUINT's CCPS and warrants, 25 August 2026) are recognised but carry no numbers, so no real action from January 2024 to November 2026 is `other` and the warning is left for wording not seen before.
- **The cross-feed check** `assert_par_value_matches_corporate_action_face_value` compares the master's par value (in rupees after conversion) with the face value on corporate actions for the same instrument and date. On real data they matched for 1,812 of 1,816 dividend, bonus, rights and buy-back actions (the four exceptions are one InvIT whose "face value" is a unit issue price), and a master switched to rupees would match none. Splits are excluded because par value moves, and distributions because their figure is an issue price. An action whose face value is exactly the new face value of a later split of the same symbol is excused, because NSE gives the face value at fetch time (above); a master switched to rupees matches no such split, so the unit fault is still caught (D-104). This is the check that catches a silent paise-versus-rupees change that no single-feed check can see.

**Silver for FBIL.** `slv_fbil__reference_rates` has one row per currency per date from the latest stored version of each day's file, chosen the same way as for the other feeds. Bronze has a column per currency; silver unpivots them with four explicit selects, one per currency, so the column-level lineage shows which bronze column feeds which currency. `rate_inr` is rupees per one unit. FBIL quotes the yen per 100, so it is converted by multiplying with 0.01 (DuckDB's `/` returns a floating point number even for decimals, and rates stay exact), and the published figure and the units it refers to stay in `quoted_rate_inr` and `quoted_units`, so a reader can audit the conversion.

- **The conversion check.** `assert_slv_fbil__reference_rates_conversion_matches_the_quote` requires `rate_inr × quoted_units` to equal the published figure on every row. Without it a wrong yen conversion would pass every other check, because the values stay positive, well formed and unique. A scenario test damages the built table and shows only this check failing.
- **The other checks.** Uniqueness per date and currency, `not_null`, accepted lists for the currency and the quantity, `positive` on both rates, and a freshness warning at five days: the longest gap between two published dates from 2024 to 2026 was five calendar days (over Easter), and AMFI's three days would warn on ordinary holidays.
- **The move check.** A rate that is well formed but wrong in scale, such as a hundredfold jump, needs the rate's history: `implausible_fx_move` compares each rate with the currency's previous one (section 5.4, D-92).

**Gold: `gld_equity_daily_prices` (D-27).** One row per instrument per trading day, so consumers can compare a price from before a split with one from after it.

- **What adjusts.** Only splits and bonuses, because only they change how many shares a price refers to. A split from Rs 5 to Re 1 gives a multiplier of 5 (old face value over new), and a bonus of n for every h held gives (h + n) / h. Dividends do not change the share count and are not adjusted. Rights issues, demergers and buy-backs are flagged by `has_corporate_action` but not adjusted; that is a stated limitation.
- **Columns.** The published open, high, low, close, previous close, volume, turnover and trades are carried through unchanged so a reader can audit the adjustment. `action_factor` is the multiplier of changes whose ex-date is that day (1 if none); `adjustment_factor` is the reciprocal of all multipliers after that day, so `adj_close_price_inr` is the close restated on the latest share count known; `daily_return_pct` compares the close with the previous close after putting that previous close on the same footing, because NSE does not restate it. On the real BANSALWIRE split this turned -80.47% into -2.33%, while the genuine 20% circuit-limit moves of other instruments stayed as published.
- **Mechanics.** Two changes on one ex-date, and changes on different dates, compound by multiplying DECIMAL(24, 10) factors, never floating point. The same announcement appears once per series, so it is counted once per symbol (`select distinct`) and applied to every series of that symbol. No real day yet lists one symbol under two series, so this rests on a test with constructed data and should be re-checked when the backfill (LH-035) provides more.
- **Renamed symbols (D-111, LH-138).** NSE's corporate actions give the symbol at the time of the download, so an action of a company renamed since carries the new symbol: HEG's 1:5 split of 18 October 2024 came as `HEGAM`, and LAL's split and bonus of 28 March 2024 as `MONTEIL`. Gold ties each action to the symbol the bhavcopy used on its ex-date through the ISIN that day, and falls back to the action's own symbol when no price row has that ISIN. Matching stops at the ex-date because an ISIN usually changes at a split, so the symbol carries the earlier history.
- **Limits.** Corporate actions are known only for the ex-dates that were ingested, so a split on a day that was never fetched adjusts nothing; the adjustment is as complete as the backfill. A model whose corporate-actions source has no files at all fails at bronze, which stops gold too, by design.
- **Checks.** `assert_gld_equity_daily_prices_match_silver` proves gold loses, invents or changes no silver price (a fan-out from a bad join shows up here); `action_factor` and `adjustment_factor` must be present and positive, which also catches a split whose numbers could not be read. That case is stopped earlier still, because the silver "fully parsed" check fails and `dbt build` skips gold.

**Gold: `gld_mf_nav_daily`.** One row per scheme per date: the published NAV beside the scheme's previous NAV, the number of calendar days between them (`days_since_prev_nav`) and the change in percent.

- The previous NAV is the scheme's last date with a NAV, not the day before. On real data most are one day apart, but 8,012 of 53,722 rows follow a weekend (3 days) and 106 follow a gap of 2, and AMFI publishes only about 600 to 700 schemes on a Saturday or Sunday against about 8,700 on a weekday. `days_since_prev_nav` makes a change over a gap readable.
- A scheme with a NAV of 0 (108 on the last real day) has no change computed from it, because nothing can be compared with zero. A NAV that falls to 0 is shown as -100, which is what the feed says. Dividend (IDCW) payouts lower a NAV and are not adjusted for.
- `assert_gld_mf_nav_daily_match_silver` proves no silver NAV is lost, invented or changed; a duplicating window or join would show up there.

**Gold: `gld_fx_reference_rates` (D-83).** One row per currency per date: the rate in rupees per one unit beside the currency's previous rate, the calendar days between them (`days_since_prev_rate`) and the change in percent. It reads `slv_fbil__reference_rates` only and is built like `gld_mf_nav_daily`.

- **The previous rate is the currency's last date with a rate, not "yesterday".** FBIL publishes on bank working days only, so a Monday's previous rate is the Friday's (a gap of 3), and a day that was never ingested shows as a wider gap. A scenario test covers both.
- **Gold carries the converted rate only.** The published quote and its units stay in silver, where the conversion is checked against them, so a consumer meets one unambiguous per-unit rate and never the yen's per-100 figure. D-27 kept the published prices in the gold price table because the adjustment happens in gold; here the derivation happens in silver, so the audit columns live there.
- **The percent change is computed in floating point and stored as a decimal**, as in the NAV table: it is a ratio, not a money value. The rates themselves stay exact decimals.
- **Checks:** uniqueness per date and currency, `not_null` on the keys and the rate, `positive` on both rates and the gap, and an accepted list of currencies. The limits on a rate's move are checked on the silver table (D-92), so a failing rate never reaches this one.

**Gold: `gld_market_daily_summary` (D-28, D-108).** One row per date across the three feeds, which is the model whose lineage crosses sources. Equity totals (instruments, volume, turnover) cover every series; advancers, decliners, unchanged and the median return cover the EQ series only and use the adjusted returns, so a split day is not a crash. Beside them: how many schemes published a NAV and the median NAV change, and FBIL's USD/INR rate.

- There is a row for every date on which any feed was expected (by `slv_meta__calendar`) or delivered, so a day on which every expected file is missing still appears. A feed that is absent has its figures null (not zero, which would claim nothing traded). `has_equity_data`, `has_nav_data` and `has_fx_data` say which feeds arrived; `equity_expected`, `nav_expected` and `fx_expected` say whether each was due, and `*_missing` is expected and absent. The expected flags are null where the calendar does not judge a feed (before its first stored file), which is unknown rather than not expected (FR-ING-07, LH-091).
- Because it reads all three feeds, `dbt build` skips it when any of them fails a check, so the summary never publishes a day with one side wrong. Each feed's own gold table still builds.
- `assert_gld_market_daily_summary_reconciles_with_sources` compares its counts, totals and USD rate with the silver tables rather than the gold tables it reads, so the check does not trust the model it checks; a second check keeps advancers, decliners and unchanged within the instrument count.

The dbt project lives in `dbt/`. Its profile has four targets: `dev` (local DuckDB file in `DBT_DATA_DIR`, default `.data`), `ci` (in-memory DuckDB), `bench` (a separate local file) and `prod` (MotherDuck, with the token read from `MOTHERDUCK_TOKEN`). Only `prod` is remote, and a test guards that the benchmark target can never be. Each layer builds into a schema of the same name (`bronze`, `silver`, `gold`) on every target, through a `generate_schema_name` override.

`gld_market_daily_summary` deliberately joins the feeds (equity turnover and breadth beside NAV coverage and USD/INR per day), so lineage paths cross sources and the agents must reason about which feed a failure came from.

**Calendars (FR-ING-07, D-36).** To tell "no file expected" from "file missing" there must be a record of which days a source publishes that does not come from the files themselves; defined by what was stored, "expected" would always equal "present" and a missing file could never show.

- **`seed_calendar_nse`** (`dbt/seeds/`, bronze) holds only the *exceptions* to the plain rule that weekdays are open and weekends closed: a weekday it was closed, or a weekend or holiday on which it held a session. Each row names its source and the day it was recorded, and the file is written by the tool and never by hand.
  - **Official rows (`nse_api`).** `lineageheal calendar fetch-nse` downloads NSE's own holiday list. It is official and looks forward, but the API serves only the current year, so it is run each January. Holidays that fall on a weekend are dropped, since the exchange is closed anyway. A holiday marked with a star has a Muhurat (Diwali) trading session, so it is a `special_session`: on 8 November 2026 a file is expected on a "holiday".
  - **Observed rows (`observed`).** For years the API no longer serves, `lineageheal calendar observe-nse` reads the raw zone after a backfill: a weekday with no bhavcopy is asked for once more and recorded as closed only if NSE still has nothing (a failed download is stored instead, and is not a holiday); a weekend with a file is a special session. This is good evidence for the past and says nothing about tomorrow.
  - **Merging.** An official row replaces an observed one; a row that contradicts an existing one is reported and not applied, because one of the two is wrong and a person should look.
  - **Why the observed rows can be trusted.** From 1 January to 23 July 2026 the 10 weekdays NSE published nothing for were exactly the 10 official weekday holidays, and the same held for the three in the 13 weeks to 22 October. The 935 days from 1 January 2024 were probed in 47 minutes at the default spacing (635 files, 300 days with nothing, no failures), which gave 16 weekday closures in 2024 and 13 in 2025 that read as the real NSE holidays, and five special weekend sessions: Saturdays 20 January, 2 March and 18 May 2024, and the Union Budget days, Saturday 1 February 2025 and Sunday 1 February 2026. The Muhurat days (1 November 2024, 21 October 2025) have files, so they are open days, not closures.
- **AMFI needs no seed.** It publishes a report for every calendar day (91 of 91 days stored). What varies is the size of the report: a market holiday gets a weekend-sized one (D-34), so the *kind* of report follows the NSE calendar. The full history from January 2024 showed more sizes (LH-143): a bank holiday on a trading day gives about 60% of a full report (4,246 to 5,761 schemes on 13 such days), a Diwali Muhurat day a weekend-sized one, a weekend or holiday that ends a month 1,650 to 2,200 schemes against about 700, and 31 March a full report whatever the day, because schemes declare an NAV for the end of each month and of the financial year.
- **`seed_calendar_fbil` (D-103, LH-108)** holds FBIL's exceptions in the same form: weekdays with no rate, all `observed`, because FBIL publishes no holiday list the project can read (its site is behind reCAPTCHA, D-81). It follows bank holidays, not NSE's closures: on Wednesday 26 August 2026 NSE traded and FBIL published nothing.
  - **Where the rows came from.** The 57 weekdays from 22 January 2024 to 20 October 2026 for which the RBI archive's one range download of 29 November 2026 (LH-087) has no row, recorded with that date, so making the seed cost no request. They are the days the corpus generator already avoided (D-93), which now reads them from the seed, so no case date moved.
  - **Keeping it current.** `lineageheal calendar observe-fbil` works like `observe-nse` over a range of the raw zone: a weekday with no stored file is asked for once more, one request per date, and recorded as closed only if the archive answers with its header-only table; a failed download is not a holiday, and a weekend with a stored file would be a special session, as for NSE. A refusal from RBI (HTTP 403 or 418) stops the run, but the days already confirmed are still written to the seed and the command exits with an error. The download the seed came from ended on 20 November 2026; after the full backfill, `observe-fbil` over November 2026 confirmed two bank holidays the seed did not hold (10 and 24 November, one request each), so the seed now covers the stored history to 30 November 2026. A later bank holiday warns as a missing file until it is observed after a backfill: the seed is evidence for the past, never a forecast.
- **`slv_meta__calendar` (silver, D-37).** For each judged feed and each date from the feed's first stored file to the run's reference date, it says why a file is or is not expected (`every_day`, `weekday`, `special_session`, `holiday`, `weekend`) and whether one is stored. The NSE bhavcopy, AMFI and FBIL are judged (FBIL by its own seed, from LH-108): the corporate actions loader stores nothing for a day with no actions, so absence there is normal, and the security master has no history. The reference date is the `as_of_date` variable when the run supplies it, otherwise the newest date any judged feed has (a security master or a corporate action dated later does not count, D-107), and never the clock. The scheduled pipeline must supply it, and a date after publication (16:30 IST), because with no date a run in which every feed misses the same newest day finds nothing.
  - **`file_present_when_expected`** is the generic test on that model. It returns one row per expected date with no file (feed, dataset, date, reason) and runs with severity `warn`, so a late file becomes a Detector signal without stopping the layers that built on the data that did arrive. A feed that lags the others is caught even without a run date.
- **Used by the monitors (D-38).** The volume and distribution monitors on the AMFI NAVs and the NSE prices read the seed directly and sort dates into business days (a weekday that is not in the seed) and everything else (weekends, holidays, special sessions). The expected and missing flags on the market summary are still to do (LH-091).

### 5.4 Data quality

- **Generic tests:** `not_null`, `accepted_values` and the project's own `non_negative`, `positive` and `unique_combination` (in `dbt/tests/generic/`), checked one row or one key at a time.
- **Anomaly monitors (D-29):** `volume_anomaly`, `distribution_anomaly` and `fresh_within`, on the silver tables. They look at a whole day rather than a row, so they catch what every value check accepts: a partial or duplicated file, or prices in the wrong unit.
  - **How they judge.** Each date's row count (or median of a column) is compared with the median of the previous ten dates of each *pattern*, weekday and weekend, and judged anomalous beyond a tolerance (20% for NSE rows and prices, 35% for AMFI rows because Saturday and Sunday differ by 17%, 25% for NAVs) only if it is far from **every** pattern. A date is judged only when its own pattern has five earlier dates, and the other pattern can excuse it but never condemn it. Only dates that exist are compared, so a holiday is a gap and not a zero. Only the latest three dates in the data are judged, and "now" is never read, so the same data gives the same verdict today, in CI and in a benchmark replay of a past date.
  - **Market holidays look like weekends (found on 13 weeks of real data).** AMFI publishes a weekend-sized report on a weekday market holiday: on Dussehra, Tuesday 20 October 2026, 714 schemes against 8,742 the day before, with a median NAV of 1,004 against 18.7. A rule that tells dates apart by weekday failed the build on both monitors for a healthy report. Accepting a match with either pattern fixes it, and a half-empty file still matches neither. The price was a blind spot: a weekday report truncated to weekend size was accepted as a holiday, which only the exchange calendar can tell apart.
  - **Calendar-aware patterns (D-38, LH-090).** With `calendar: nse` on the AMFI and NSE monitors, the two patterns are business days and everything else, taken from the NSE calendar seed, and a date is judged against its own pattern only, so nothing excuses it. Dussehra is a holiday in the seed, so its small report is compared with weekend-sized ones and passes, while a report of the same size on an ordinary Monday is compared with business days and fails; a full-size report on a weekend fails too. A weekend special session (Diwali) has no earlier sessions to be compared with and is left unjudged. The seed is also made a parent of the two silver models with a `depends_on` hint: dbt holds back the models downstream of a failed test only if they descend from every parent of that test, so without it a failed monitor would no longer stop gold. Not every date has its kind decided by the calendar: where no calendar is given a monitor still uses the weekday.
  - **AMFI's other sizes (D-112, LH-143).** The AMFI monitors use `calendar: amfi`: the NSE seed decides the two patterns as before, and FBIL's seed is read as well, so that a weekday only one of the two calendars marks (a bank holiday on a trading day, a Muhurat day) and a non-business day that ends a month are left out, neither judged nor used as history. Those reports have neither of the two sizes, and on the full history they failed the build in at least 6 of the 105 benchmark scenarios built without a fault. About 10 days a year are left out (28 from January 2024 to November 2026), on which a partial or rescaled AMFI report is not seen by the monitors; the value checks still apply. FBIL's seed is a parent of `slv_amfi__nav` for the same reason as NSE's.
  - **Real data.** On the latest real day the deviations were -0.14% (NSE rows), -2.1% (median close), -0.22% (AMFI rows) and -0.82% (median NAV), against tolerances of 20 to 35%, so the monitors are quiet on healthy data and a halved file (-50%) or prices a hundred times larger are far outside.
  - **Severity.** Volume and distribution fail the build, so a half-empty or rescaled day does not reach gold (`dbt build` skips what is downstream of a failed test). `fresh_within` warns and does nothing unless the run supplies `as_of_date` (`--vars '{as_of_date: 2026-10-16}'`): a development database holds old data by design, and a missing file on a trading day is the exchange calendar's job (LH-016), not a clock comparison here.
  - **Gold is not monitored separately** because it derives from silver and a failed silver monitor already stops it.
  - **Why not Elementary (D-29).** The spike installed Elementary 0.26.1 and it ran on DuckDB: its 32 models built and its tests stored results. On a synthetic 80-day history with the last day halved, the default volume monitor did not flag it: weekends counted as zero-row buckets, so the 14-day training set had a mean of 2,511 and a standard deviation of 1,723 (a score of -0.4). Its day-of-week seasonality, which should fix that, produced a training set of 490 buckets with a mean of 419, which is wrong for weekday data on DuckDB; the cause was not pursued. Its windows also follow the wall clock unless `custom_run_started_at` is set. Getting useful detection from it meant fighting its model, with a package and 32 extra tables, so the project's own monitors were chosen. MotherDuck was not tested (D-23).
- **Domain checks (D-30).**
  - **Price ranges (bronze).** The open, close and last price all lie between the day's low and high, and a traded instrument has a non-zero close. The range rule is judged on the share of a file (more than half a percent of its rows), not row by row: in 13 weeks (224,156 rows) exactly one row broke it, IIFL in the T0 series on 16 September 2026, whose close was above that series' own high on 5,000 shares, so NSE evidently derives some closing prices from outside a single series. A per-row rule would have failed the build for ever over it, while a damaged file breaks thousands of rows. The traded-instrument rule had no violations and stays per row. A related change: the warning for unrecognised corporate-action wording now looks at the latest three ex-dates only, since four real descriptions (schemes of arrangement and a rights issue of preference shares) would otherwise warn on every build.
  - **Price jumps (gold).** `unexplained_price_move` runs on `gld_equity_daily_prices`, whose returns are already restated for splits and bonuses, and treats any corporate action on the date as an explanation, because rights issues, demergers and buy-backs also move prices. Two tiers, because the certainty differs: a rise over 400% or a fall over 80% is a change of scale (prices a hundred times too large or small) and **fails the build**; a move over 25% in the EQ series, beyond the widest price band, only **warns**. The second leaves out other series, where real data showed legitimate moves of 25 to 33% (a rights entitlement, a trade-to-trade stock, an SME stock). A listing needs no exemption: its first-day moves stay within the exchange's bands, far inside the scale tier. Only the latest three dates are judged, so an old odd day cannot block the build for ever. Blind spot: a scale fault on a day with an unrelated corporate action for the same symbol is explained away. **Measured against the instrument's own close (D-111, LH-138).** Both tiers compare a close with the instrument's own close in the same series on the previous trading date in the data, not with NSE's previous close: NSE's is the last close it knows, which for a block deal (`BL`), a relisting or a resumed stock can be years old or a placeholder (STEELXIND's block deal of 30 November 2026 against 89.30 from before a tenfold split; 20 April 2026, when several EQ stocks carried previous closes of a few rupees). With the backfill from January 2024 that removed about 70 of the roughly 90 dates on which the scale tier failed, and an instrument that did not trade the day before is not judged. It also catches a whole file scaled, whose previous closes are scaled with it. **Unit splits NSE does not list.** ETFs split by a power of ten and SME stocks by other ratios without a corporate action, so `seed_nse_price_splits` records the ones seen in the history (36: ETFs tenfold and two gold ETFs a hundredfold, five SME stocks and one ST stock), found by `scripts/observe_price_splits.py` as a scale-sized move with no corporate action, from the previous trading date, whose level held on the next; a listed instrument and date is excused while the move is within 20% of the observed ratio. With the seed, the whole history passes the scale tier. Both splits seeds are declared parents of their gold models, because dbt holds back the market summary after a failed check only when it descends from every parent of the check; without that, the NAV seed of LH-134 had let a failed NAV check leave the summary built.
  - **NAV jumps (gold).** `implausible_nav_move` on `gld_mf_nav_daily`, with the same two tiers (real data: the largest daily rise was 5% and the largest fall 13%, a dividend payout). A NAV of 0 is never judged, since segregated portfolios and matured schemes publish it on ordinary days.
    - **Unit splits (D-109, LH-134).** A scheme that splits its units publishes a NAV ten times smaller from that day, which the scale tier cannot tell from a unit fault. The backfill from January 2024 to November 2026 holds 51 such splits on 13 dates: 49 tenfold, among them all 21 plans of UTI Liquid Fund on 20 June 2026 and six schemes on 13 May 2024, and two gold exchange-traded funds that split a hundredfold. AMFI publishes no list of splits, so `seed_amfi_nav_splits` records the ones seen in its own history, and both tiers excuse a listed scheme on its listed date while the NAV before divided by the NAV after is within 20% of the seed's ratio. `scripts/observe_nav_splits.py` finds them in `gld_mf_nav_daily`: a scale-sized move within 5% of a power of ten, from a NAV at most a week older, whose next NAV stays within 25% of the new level. A move across a longer hole in the stored history, or any other large move, is printed for a person and never written. The script only adds rows, so a split is never forgotten when its scheme's history is later rebuilt. Blind spot: a unit fault on the exact day and scheme of a listed split that happens to equal the split's ratio is excused.
  - **Limit.** These tests run after the gold table is built, so a failure stops what is downstream (the market summary) but the table itself already exists in the warehouse; consumers read only after a successful run, which the scheduled pipeline (LH-033) will enforce.
  - **NAV not negative** is a column test (zero is valid: about 100 segregated-portfolio schemes publish exactly 0 on an ordinary day).
  - **NAV published as `N.A.` (D-110, LH-135).** AMFI writes exactly `N.A.` when it has no NAV for a scheme that day: four SBI fund-of-fund plans on 14 October 2024, the only such rows from January 2024 to November 2026, which never has a blank NAV. Bronze marks them `nav_not_available`, the null test on `nav_inr` skips them, and silver drops them, so the scheme has no row that day, as if it were absent from the report. Only that exact text counts: a blank (the benchmark's nulls fault) or any other spelling still fails. A report that said `N.A.` for most schemes would leave silver short of rows, which the volume monitor catches.
  - **FX moves (silver, D-92, LH-087).** `implausible_fx_move` on `slv_fbil__reference_rates` compares each currency's rate with its previous published one and judges the latest three dates, with one pair of limits for all four currencies: beyond **20%** either way fails the build, beyond **3%** warns.
    - **Why on silver.** dbt then skips `gld_fx_reference_rates`, so a failing rate never reaches gold, whereas the price and NAV checks run after their gold table is built. The price is that the test finds each previous rate itself, as gold also does.
    - **Measured** on one download of 701 published days, 1 January 2024 to 27 November 2026, from the RBI archive (two requests with a generic client name, 29 November 2026; kept outside the raw zone). In one step USD, GBP and EUR moved 2.1% at most. The yen passed 3% twice (+4.8% on 5 August 2024 and -3.2% on 2 May 2025), so on this history the fail limit never fires and the warning fires twice. The longest gap between published days was five days.
    - **Holes in the stored days.** The previous rate is the last stored one, however old. Between any two published days the largest change was 8.8% within 7 days, 13.9% within 31, 16.0% within 92 and 23.5% within 366, so on this history a hole of up to three months would not have failed genuine data, but one of about a year could.
    - **Swapped columns**, as the change on the first bad day over the whole history: the dollar column showing the pound reads +22% to +39%, which always fails. The dollar showing the euro reads +2% to +20% and the euro showing the dollar -17% to -2%, so a dollar and euro swap usually only warns and can pass. A limit low enough to catch all of it would sit inside genuine daily movement.
    - **Verified** with dbt on the full history: the healthy build passes both tiers; a republished latest day with the yen per 1 fails and gold is skipped; a dollar and euro swap warns and gold is built; the corrected file passes again. The Detector's rules class a failure as `unit_change`.
    - **Blind spots.** A currency's first date is not judged; a wrong unit that stays passes once its first day is older than the latest three dates; a move of 3% or less passes. One bad day also makes the step back from it a move, so the failing row's date may be the good one, and only a corrected file for the bad day clears it early.

## 6. Orchestration

- **Raw assets** (`orchestration/assets.py`) are daily-partitioned Dagster assets, one per dataset, backed by the loaders.
  - **Keys and partitions.** An asset's key is the name of the dbt source that reads its files (`raw_amfi/navall`, `raw_nse/cm_bhavcopy`, `raw_nse/security_master`, `raw_nse/corporate_actions`), so `dagster-dbt` can link the bronze models to them without a mapping (LH-031); a test compares the two lists. A partition is a trade date from 2024-01-01, in Asia/Kolkata, and the latest is the day before today because a day's files are published after it closes.
  - **What a run does.** It calls `ingestion.runner` (the same loader construction and ingestion-log entry as `lineageheal ingest`), so a download from the command line and from Dagster are indistinguishable. The materialisation records the outcome (`stored`, `unchanged` or `no_data`), the HTTP status and the object key, size and hash. A date with no file is a success marked `no_data`, not an error. The file's hash is the asset's data version, so a re-ingest of an identical file does not mark anything downstream stale.
  - **Politeness.** All raw assets share one Dagster pool, limited to one step at a time in `dagster_home/dagster.yaml`, so a backfill of many dates fetches them one after another and the sources see the same request spacing as from the command line. A failed run is retried once by the daemon.
  - **Verified live** against a scratch raw zone: an AMFI weekday stored a file, a repeat reported `unchanged` with the same data version, and an NSE Saturday finished as `no_data` with HTTP 404.
- **dbt assets** (`orchestration/dbt_assets.py`) come from the dbt manifest via `dagster-dbt`, so Dagster's graph matches dbt's: the models (13 since LH-089) and the calendar seed as assets and every dbt test as an asset check, all in one multi-asset whose run is one `dbt build`.
  - **Joined to the raw assets.** The dbt source names equal the raw asset keys (LH-030), so each bronze model depends on the raw dataset it reads. The one source that stands for every dataset (`raw_zone/files`, read by `brz_meta__raw_file_versions` for file times) is replaced by a dependency on all four raw assets, so no dangling asset is left in the graph. dbt models are not partitioned: they read every stored day, so each depends on all partitions of its raw assets.
  - **Names.** A model's key is its schema and name (`bronze/brz_amfi__navall`) and its group is the layer, so the UI shows raw, bronze, silver and gold side by side.
  - **A failed test fails the run.** `dbt build` skips what is downstream of a failed test, so those models are simply not materialised, and the failed check names the test. Verified with a damaged AMFI report: the run fails on `not_null_brz_amfi__navall_nav_inr`, the AMFI silver and gold models are not built, and the NSE side still builds.
  - **The manifest** is parsed when it is missing or older than any project file, so a fresh checkout, the container and CI need no setup step and an edit to a model shows up on the next load. Parsing reads files only and takes about 12 seconds.
  - **Paths cross a process boundary.** dagster-dbt starts dbt inside `dbt/`, but the settings and the profile write their defaults (`.data/raw`, `.data/dev.duckdb`) relative to the repository root, where the loaders run. The asset therefore gives dbt absolute `RAW_ZONE_DIR` and `DBT_DATA_DIR`, both from the settings, for that one subprocess only. A first real run exposed this: without it dbt looked for its database under `dbt/.data`, and with a relative `RAW_ZONE_DIR` it would have read an empty folder while the loaders wrote to the right one.
  - **Which value wins (D-105, LH-112).** `dagster dev` copies a `.env` found in the folder it starts in over the shell's variables, while the settings (pydantic-settings) let an exported variable win over `.env`. A demo rehearsal exported its own folders and still had Dagster rebuild the real warehouse, also because the dbt data folder was a constant. `make dagster` now starts Dagster in `dagster_home/`, which has no `.env`, so the settings are the only reader of the repository's `.env` and the shell wins everywhere; the settings read `.env` and resolve relative paths from the repository root, so the folder a process starts in does not matter. `DBT_DATA_DIR` is a setting, and `WAREHOUSE_PATH` defaults to `dev.duckdb` in it. A variable dbt reads itself that is not a setting (the MotherDuck token for `prod`) is no longer put into dbt's environment by Dagster, so the `prod` target must pass it through `dbt_environment()` (LH-033).
  - **One writer.** The dbt asset shares a `warehouse` pool, limited to one step like the ingestion pool, because DuckDB allows one writer.
  - **Verified live** on 8 real days: 12 models materialised and 187 of 187 checks passed, with a relative `RAW_ZONE_DIR`.
- **Run artifacts and failure signals** (FR-WH-07, `orchestration/run_artifacts.py`). After every dbt run, also a failed one, the asset keeps what dbt wrote, in the same object store as the raw zone (a folder locally, the bucket on R2):

  ```
  runs/<run_id>/manifest.json       the project as dbt saw it (models, tests, columns, dependencies)
  runs/<run_id>/run_results.json    what happened to every node
  runs/<run_id>/signals.json        the summary below; written last, so its presence means the folder is complete
  ```

  - **Signals** (`core/signals.py`, parsed by `lineage/dbt_artifacts.py`). Joining the two dbt files turns "test.lineageheal.not_null_brz_amfi__navall_nav_inr failed with 1 row" into a record naming the model, the column and the kind of check. The kinds are `test_failed`, `test_warning`, `test_error`, `model_error` and `run_error`, and, added by the Detector from the ingestion log, `ingestion_error` and `version_conflict` (section 8.3). The summary also counts nodes by status and lists the models skipped because something upstream failed, which is the downstream impact the Detector needs (FR-DET-03). Passing nodes and skipped tests are counted, not listed.
  - **A run that never started.** If dbt cannot connect or parse, it writes no `run_results.json`. The run still gets a summary, with one `run_error` signal carrying dbt's message, so the Detector hears about it. Tested with a database path dbt cannot open.
  - **Tags.** The Dagster run is tagged `lineageheal/signals` (a count) and `lineageheal/has_failures`, so the UI, and later the healing workflow (LH-057), can find the runs that need attention.
  - **Reading them.** `lineageheal signals <run_id>` prints a run's summary from the store. The parser is a pure function of the two files, with no clock and no warehouse, so the Detector can call it directly. The application database will import these summaries as its run and signal rows (LH-036); until then the files are the record.
  - **Verified live.** A damaged AMFI report on real data failed the run; `lineageheal signals` then showed `brz_amfi__navall.nav_inr`, `not_null`, 1 row, with `gld_market_daily_summary`, `gld_mf_nav_daily` and `slv_amfi__nav` skipped, and the three files were in `runs/<run_id>/`.- **Run storage** uses `dagster-postgres` on Neon, so the local Dagster UI can browse runs executed in Actions.
- **Scheduling:** `pipeline.yml` runs on a cron (default early morning IST) for the previous trade date, after all three feeds have published. It materialises the day's partition, uploads dbt artifacts, and records signals.
- **Hand-off to healing:** if the run records any failure signal, a dependent `heal` job in the same workflow starts with the run's artifacts. `heal.yml` can also be triggered manually. There is no resume after review: a decision is learned at the start of the next `heal` run (D-106).

## 7. Lineage

### 7.1 Collection

- **Loaders** emit OpenLineage `RunEvent`s with a schema facet listing the raw file's column names (FR-ING-09). This lets the system compare today's raw schema with the expected one.
- **dbt** runs are wrapped with `openlineage-dbt` to emit events for each model.
- Events are stored as JSONB in `lineage_events`.

### 7.2 Graph construction

`lineage.builder.build_lineage(manifest)` builds the graph in memory from `target/manifest.json` after `dbt compile` (LH-039); `store.lineage.LineageRepository` stores it (LH-092, see section 9).

1. Read models, seeds and sources from the manifest, and order models so a model is traced after its parents.
2. For each model, use `sqlglot.lineage` (DuckDB dialect) on the compiled SQL to map each output column to the upstream model, seed or raw column it reads. Each edge takes the strongest relationship on its path: `direct` (pass-through or rename), `transform` (expression, including window functions), `aggregate`. Columns used only in `WHERE`, `JOIN ... ON`, `GROUP BY`, `HAVING` or `QUALIFY` get a `filter` edge to the model's row-set node `<model>.*`, traced through CTEs to the column they really read.
3. Link raw file columns to bronze columns. The compiled SQL reads raw files with table functions, which name no table and list no columns, and sqlglot can expand a `*` only over a table whose columns it knows. So before tracing, each `read_*(...)` call is replaced by a stand-in table listing the file's columns: the declared columns of the one source the model depends on, `filename` and `trade_date` (which DuckDB adds from the file's path), and every other column name the SQL reads but does not make up itself, so a column missing from the declarations is traced all the same (`trim("Symbol") as symbol` reads the name it defines, so it does not make it up). Declared spellings restore the published names (DuckDB lowercases quoted names, so matching is case-insensitive). Without the stand-in, a `* exclude (...)` ended every column at the file's row-set, which hid the raw columns of NSE and FBIL (LH-127). The schema facet comparison of FR-ING-09 comes with the OpenLineage work (LH-037, LH-038).
4. If a model cannot be traced (no compiled SQL, SQL sqlglot rejects, an unknown upstream table, more than one raw source, or a column that the step it is read from does not output), add table-level edges `<parent>.*` to `<model>.*` marked `inferred` (FR-LIN-05). Its declared columns still exist as nodes, so models built on it still trace. The last case is checked here because sqlglot does not fail on it: it links the column to every column the step reads and only logs a warning.
5. Link each raw file's row-set node, which stands for the file as a whole, to every column of that file with a `direct` edge (D-95). A walk upstream from a column therefore reaches its file, so the Investigator can name a whole file as the root cause, and the Detector sees one cause behind failures in several of its columns.
6. Mark alternatives (LH-128, D-98). When a column's expression has a `coalesce` whose arguments each read exactly one column, mentioned nowhere else in that expression, and each argument traces to exactly one leaf, the edges from those leaves to the column share an `alternatives` label (the sorted member ids joined by ` | `), meaning any one of them is enough. A member also reached another way for the same column stays unlabelled. A fix for a renamed raw column reads both names like this; in the current project the only group is the market summary's date after its full outer join (`coalesce(price_date, nav_date)`). The label is stored on `lineage_edge.alternatives` (migration 0011), and the builder revision was raised to 3 so stored graphs are rebuilt with it.
7. Tag the graph with a version: a hash of every model's compiled SQL, every declared column and the builder's revision, with the machine's raw-zone path removed, so the same project has the same version on any machine (FR-LIN-04). The revision is raised when the builder starts reading a manifest differently, because a version that is already stored is not written again.

**Node identity:** `<dataset>.<column>`, where dataset is either `raw.<source>.<dataset>` or a dbt model or seed name, e.g. `raw.nse.cm_bhavcopy.ClsPric` or `slv_nse__equity_eod.close_price_inr`. Every table also has a row-set node `<table>.*`. For a model or seed it stands for which rows exist; for a raw file it stands for the file as a whole and feeds each of its columns.

**Known limits:** a `JOIN ... USING` column is not yet traced as a filter edge, and a bronze model reading two raw sources falls back to `inferred`.

### 7.3 Traversal

`lineage.service.LineageService` wraps a built `LineageGraph` in a NetworkX directed graph (LH-040). It offers `upstream(node, depth)` and `downstream(node, depth)`, which return the reached nodes nearest first with their distance and the edges between them; `path(a, b)`, the shortest path in flow order or `None`; and `common_ancestors(nodes)`, the closest nodes that feed all of them, which the Detector uses for correlation. A node counts as its own ancestor, and an ancestor that reaches the others only through another common ancestor is dropped.

- `depth=None` is unlimited and `0` returns nothing; a negative depth and an unknown node id are errors.
- Filter edges are followed by default; `include_filters=False` follows values only.
- Every traversal and path reports `inferred` when it crossed a table-level guess, so the Investigator can lower its confidence.

## 8. Agent design

### 8.1 Workflow

```mermaid
flowchart TD
    S([Start]) --> L["Learn: index decided incidents"]
    L --> D["Detect and correlate"]
    D --> I["Investigate"]
    I -->|more evidence needed, budget left| I
    I -->|root cause in dbt| P["Write patch"]
    I -->|root cause outside dbt| G["Draft suggestion"]
    I -->|budget exhausted| U["Mark unresolved"]
    P --> V["Verify in sandbox"]
    V -->|failed, attempts left| P
    V -->|failed, no attempts left| X["Mark fix unverified"]
    V -->|passed| PR["Open pull request"]
    G --> IS["Open issue"]
    PR --> E([End])
    IS --> E
    X --> E
    U --> E
    PR -.->|"approver decides in the dashboard;<br/>learned at the start of the next run"| L
```

As built (LH-051, LH-056), the graph is `detect`, then `investigate` repeated for each of the run's incidents, then `fix` repeated for each incident the Investigator concluded on (`agents/graph/`). The `fix` node runs the patch, sandbox and pull request branch for a cause in dbt and the suggestion and issue branch for one outside it, and opens nothing on GitHub unless publishing is on (`heal --publish`); Each node is a plain method over the Detector, Investigator and repositories, so LangGraph only decides the order. An incident already past investigation is skipped, and an investigation that crashes is recorded as `failed` without stopping the others.

**No pause for review (LH-097, D-106).** A run ends once its pull requests and issues are open; it does not wait at an interrupt and is not checkpointed. The incident's `fix_proposed` status is the pause: the approver decides in the dashboard, the API records the decision once GitHub has acted (D-67) or reconciles one made on GitHub (D-70), and nothing in the graph needs to continue. What the decision teaches is picked up by the `learn` node, the first step of every `heal` run (`agents/learning.py`): it reads every incident whose fix has a review, writes it up like a benchmark seed case (symptoms from its signals, the concluded root cause, the fix's reason and files) with one more line, the outcome (an approval, or a rejection with its reason, never the reviewer's login), and indexes it into the live namespace as `incident-<id>`. That meets FR-REV-04 ("before the next healing run") by construction. A write-up already indexed as it stands is skipped before anything is embedded, so a run with nothing new costs one read per decided incident, and the embedding model is loaded only if something is embedded. The demo's sample incidents (`seed:` fingerprints, D-63) and an incident with no concluded root cause are left out. `lineageheal learn` does the same on demand. The benchmark builds its graph without a learner, so its index holds seed cases only (FR-BEN-07).

### 8.2 State

The graph state is a typed model holding: incident ID, signals, affected nodes, retrieved knowledge, an evidence list, ranked hypotheses with confidence, the chosen root cause, fix location (`dbt` or `external`), patch attempts with sandbox results, GitHub links, and counters for the budget (LLM calls, elapsed time).

### 8.3 Detector

Mostly deterministic, so its behaviour is predictable and testable:

1. Collect signals (`agents/detector/collect.py`, LH-044). dbt's own already cover test failures, model errors, the anomaly monitors and the expected-file check, because the monitors and that check are dbt tests (D-29, D-37). What dbt cannot know is a download that failed before it ran, so the collector adds an `ingestion_error` signal for each failed attempt in the ingestion log that no later attempt has answered (a later stored file, an unchanged one or a "no data" answer resolves it). The window is the run's own time back a week, so an old gap in a backfill does not raise a signal for ever, and the clock is never read, so collecting for a past run gives the same signals. Ingestion signals are stored on the run being examined, named `<source>/<dataset>/<trade date>`, and a run's status stays as dbt's results set it. The collector also checks silver's choice of each republished file (`agents/detector/versions.py`, LH-086, D-102): silver keeps the version with the newest file time (D-26), and a copied or restored raw zone resets file times but not the ingestion log. So it reads `brz_meta__raw_file_versions` from the warehouse the run built, read-only through the data tools' module (D-50), takes every day stored more than once, and compares silver's pick (newest file time, then highest version, as the `latest_version_rows` macro orders them) with the version the log says first arrived last, matched by the hash in the version. A difference is a `version_conflict` error signal with the same name form, placed on the raw file's row-set node, classed as late data at 0.6, and investigated from that day's ingestion log. Only the versions the warehouse holds are compared, so a file stored after the run is not held against it. A day is judged only when the log knows every version and no two share the latest time; others are skipped and counted in the structured log, because a copied zone (a benchmark scenario, a demo) has no log entries. A missing or locked warehouse skips the check with a warning and leaves the other signals alone. `lineageheal detect RUN_ID` runs this step.
2. Map each signal to a lineage node (`agents/detector/grouping.py`, LH-045): a column-level signal sits on its column, falling back to the model's row-set when the column is not in the graph; a failed download sits on the raw file's row-set; a signal with no model (a run error) cannot be placed.
3. Group signals whose nodes share an upstream ancestor within six edges (FR-DET-02). Filter edges are left out of this step, because many models filter on the same calendar and that would merge failures with nothing in common; the Investigator still follows them. A group's root is the nearest node all its members share, or the most widely shared one when none is in every member. A signal that cannot be placed is a group of its own. The result is deterministic: the same signals and graph give the same groups in the same order.
4. Describe each group (FR-DET-03): the models it touches downstream, the failing columns, the gold tables a reader would see, and a severity (`error` if any signal is an error, otherwise `warn`).
5. Fingerprint the group from its root node and its rule-based fault class, and look for an open (not resolved) incident with that fingerprint (FR-DET-05). If there is one, the group's signals are attached to it and nothing new is opened. The rule class, not the model's answer, goes into the fingerprint, because the same signals always give the same rule class while a model can answer differently next time.
6. Only for a new incident, classify it (`agents/detector/classify.py`, FR-DET-04). Rules map each failing check to a class and a confidence, and always produce an answer. When an LLM key is configured, one light-tier call (prompt `detector.classify.v1`) may overrule the rules, give a confidence and write the summary; if that call fails or returns something unusable, the rules' answer stands. The incident records who decided (`rules`, or the prompt and model), and the graph version it was diagnosed against.

`lineageheal detect RUN_ID` runs steps 1 to 6, so a re-run costs no model call for a cause that already has an incident.

A failed download sits on the node for the whole file, so it joins the failing checks that its file feeds, as long as they are within six edges (today no column is more than five from its file).

**Known limits:** failing checks on two columns of one file become one incident rooted at the file, even when their causes differ (D-95). The Investigator's list of nodes to consider then holds only the file, although it may still name any node in the graph. A check cannot tell nulls from schema drift (a renamed column makes every value null), so the rules call it nulls with modest confidence and leave the distinction to the model and the Investigator.

### 8.4 Investigator

A **lineage-guided search** (`agents/investigator/`, LH-050, D-51), a plain class that the LangGraph graph wraps (LH-051).

1. **Seed, no model.** Similar knowledge, the failing checks (or the ingestion log for a failed download), the lineage four edges above the failure and the dates the failing model holds, as numbered evidence.
2. **Loop.** A model sees the evidence (the newest in full, older ones short, every value delimited) and the **frontier**: unrefuted nodes at or above the failing node, nearest first, with raw file nodes always offered. It returns a structured step: an assessment of the newest evidence (supports, refutes or unclear for one node), its leading node and confidence, and either one registered tool call or `conclude`. A refuted node leaves the frontier; a repeated call is skipped; an invented tool is an error result.
3. **Stop** when the model concludes, or its leading node reaches the confidence threshold (default 0.8) with two supporting findings, or the budget runs out.
4. **Conclude.** A final call gives the root-cause node, fault class, explanation, evidence ids, confidence, up to three alternatives and the fix location (FR-INV-04, FR-INV-06). It is checked: the node must be in the graph (one correction is allowed, the only way to pass the call limit), cited evidence must exist, confidence is capped at 0.3 with no evidence and 0.6 with fewer than two supporting findings, alternatives naming unknown nodes are dropped, and late data is always `external`.
5. **Budget** (FR-INV-05): `INVESTIGATOR_MAX_LLM_CALLS` (12, one kept for the answer) and `INVESTIGATOR_MAX_SECONDS` (240). The seconds leave out time the LLM client spent holding calls back for a provider (request and token pacing, backoff before a retry), which the client counts in `usage.waited_seconds`: on Groq's free tier each call waited about a minute for tokens, so a wall-clock limit stopped 10 of 11 benchmark investigations before they could conclude (D-114, LH-145). Reaching either, or an unreachable model, ends the search as `budget_exhausted` with the evidence and the best guess so far, never an answer.

The prompts are `investigator.step.v3` and `investigator.conclude.v3`. A checked conclusion that names a bronze node is moved to the raw node it reads, and one that names the raw zone's file listing, the version table or a calendar for late data is moved to the one feed file the search examined; the model's own answer is kept as an alternative (D-118).

**Dates (LH-124, D-94).** Several tools take a date, and until 29 November 2026 nothing told the model which dates exist: the prompts hold none and a failure signal has no trade date. In a live run it made one up, found no file for it and reported a missing file. The seed now ends with `get_data_dates` for the first failing model (and column), and step prompt v2 says to give a tool only a date that appears in the evidence. The dates lead the tool's answer so they survive being shown short. Two live runs followed (Groq only, a renamed AMFI column, nothing published), and both used real dates:

- **First run, 39 s: wrong.** It concluded that AMFI had published blank values, a cause outside dbt. It had been shown the lineage edge from `Net Asset Value` and the file's columns, which held `NAV` instead (LH-125).
- **Second run, 213 s including the fix: diagnosis right.** It compared the columns of two days and concluded a renamed column, fixable in dbt, with confidence 0.90. Its patch only swapped the column name; the sandbox rejected it because the `not_null` check still failed (older files use the old name). The second attempt was refused by Groq as too large for the free tier's per-minute limit (8,179 tokens against 8,000), so the fix stayed `unverified` and nothing was proposed (LH-126).

**Missing columns (LH-125, D-96).** In the first of those runs the model had both facts, the column the lineage reads and the file's header, and did not put them together. `get_raw_schema` now does: `missing_columns` lists what the models need from the file and the header lacks (`LineageService.requirements_from`: groups of raw columns, without `filename` and `trade_date`, which come from a file's path). A column read on its own is a group of one; columns read as alternatives are one group, missing only when the file has none of them, and then listed as `A or B` (LH-128, D-98). A column read only in a filter is needed on its own, while one that also gives a value is judged by that value, because filters such as bronze's "keep any row with a value" read many columns at once. Capitals are ignored, as DuckDB ignores them. It is null, not empty, when the lineage knows no column read from the file, and it leads the answer so it survives being shown short. Step prompt v3 also says what `*` means for a raw file (D-95). On the 862 stored AMFI and NSE feed days nothing is listed, and a test renames one column in each of four sample files and expects exactly that one. Three live runs followed on 30 November (Groq only, a renamed AMFI column, nothing published). All three named `raw.amfi.navall.Net Asset Value`, schema drift fixable in dbt (confidence 0.60, 0.88, 0.60). In two the Fixer's first patch, which reads both names, passed the sandbox (123 and 147 s in all); in the other Groq's free limit refused the Fixer's request, so there was no patch (43 s). The first run was made before the warning below was added to the tool's description. This is one kind of fault, so it does not show that live diagnosis is reliable.

With the fix those runs wrote (`coalesce("Net Asset Value", "NAV")`), none of the 91 stored AMFI days lists anything, where before LH-128 every one listed `NAV`. Known limits: alternatives are recognised only in `coalesce`, not in a `CASE` or a union of two files. For a JSON file the header is the first record's keys, and for FBIL's `.xls` file, an HTML table, it is the table's first row, read by the same parser that stages it for dbt (LH-110). Read as text, the first line of that file is a `<style>` tag, so all five columns the models read had looked missing; on the stored FBIL days nothing is listed now.

| Tool | Returns |
|---|---|
| `get_lineage` | Upstream or downstream nodes and edges |
| `get_data_dates` | The dates a model holds, each with its row count, one column's blank count (dates with blanks first) and, in bronze, the number of file versions |
| `get_raw_schema` | Which columns the models read from the file that it lacks, then the column names of the latest stored raw file for a feed and date, as published |
| `compare_schemas` | Columns added, removed or reordered between two dates (a rename shows as one removed and one added) |
| `profile_column` | Null rate, distinct count, min, max, mean for a column on a date |
| `compare_profiles` | A column's profile on two dates, with the ratio of each figure |
| `sample_rows` | At most 10 rows, for a date or one `column = value` |
| `get_model_sql` | Raw and compiled SQL for a model |
| `get_test_failure` | Test definition and sample failing rows |
| `get_ingestion_log` | Ingestion attempts for a source, dataset and date |
| `get_corporate_actions` | Corporate actions for a symbol within up to 30 days of a date |
| `get_calendar` | Whether a file was expected on a date, judged by the feed's own calendar (`CALENDAR_SEEDS`: NSE's and FBIL's seeds; AMFI publishes every day) |
| `search_knowledge` | Top similar incidents and runbook sections |

All tools are read-only and return bounded, delimited output (NFR-SEC-04). `agents/tools/` implements them (LH-049, D-49); the data tools `get_data_dates`, `get_raw_schema`, `compare_schemas`, `profile_column`, `compare_profiles`, `sample_rows` and `get_corporate_actions` are in `data_tools.py` (LH-095, D-50).

- **A closed set.** A `ToolRegistry` is built in code for each investigation. The model chooses a tool name and arguments; both are checked before anything runs. Each tool's arguments are a Pydantic model that refuses unknown fields, so an argument cannot name a path or widen what the tool reads. `specifications()` gives each tool's name, description and JSON schema for the LangGraph binding (LH-050).
- **Where the data tools read.** All of them go through `data_access.py`. The warehouse (`WAREHOUSE_PATH`) is opened read-only; a model or column is used only if the warehouse's catalogue lists it by exact name, and is then quoted; filter values are bound parameters; a query running longer than 5 seconds is interrupted. Raw files are read through the raw zone's checksum check, and for zip and gzip only the header is expanded. Every tool that takes a feed accepts `amfi`, `nse` and `fbil` (LH-110). Profile figures are returned as text so decimals stay exact, and a day filter uses the table's own date column (`price_date`, `nav_date`, `ex_date`, `calendar_date` or `trade_date`).
- **Errors are results.** An unknown tool, invalid arguments, an unknown node or a missing database comes back as `{"error": ...}` with `ok = false`, with near matches where they help, so the agent can try another route. A bug in a tool still raises.
- **Bounds.** Each tool caps its rows (lineage: 40 nodes and 60 edges at most, a depth of 1 to 6; log: 20 attempts, newest kept; knowledge: 5 hits) and its text fields (1,500 characters; SQL 3,000). The registry then cuts the whole output at 6,000 characters and wraps it as `<data name="<tool>">`, with a closing tag inside the content broken so it cannot end the block. A result also carries its payload as data, which becomes the `evidence` row.
- **Where each tool reads.** The run's manifest and signal summary (model SQL, test failures), the stored lineage graph, the ingestion log (needs `DATABASE_URL`), the calendar seed, and the knowledge index.

### 8.5 Fixer

1. Read the relevant dbt files and the Investigator's root cause.
2. Ask a model for the complete new content of each file it changes, and compute the unified diff from that (`agents/fixer/`, D-54). A model may only change a file it was shown (the root cause's model, the models it feeds and the schema file beside it). Reject the result immediately if it touches anything outside `.sql` under `dbt/models/` or `dbt/macros/` or `.yml` under `dbt/models/`, creates a file, or exceeds the size limits of 4 files and 120 changed lines (FR-FIX-01). An answer that fails the checks is sent back once with the reason. **Prompt budget (LH-126, D-97).** A request must fit the free tier: Groq refuses any single request above 8,000 tokens a minute, and a retry with the sandbox's output added once came to 8,179. With `FIXER_MAX_PROMPT_TOKENS` (6,000 by default) the Fixer estimates a prompt's tokens from its characters (3.5 per token, plus the schema the client adds; the refused request was about 4.1) and, while over, leaves out files from the end of what it shows: the models furthest downstream, then the schema files. Only when the root cause's own model is all that is left does it cut the failure output from 1,500 to 400 characters, and if even that does not fit it returns `too_large` without calling a model. A file left out cannot be edited, because the path check uses the files actually shown. On the renamed AMFI column of the live runs the retry falls from about 9,700 estimated tokens to about 5,200, keeping the bronze model, its tests and the whole failure output.
3. **Sandbox verification** (FR-FIX-02): create a temporary git worktree, apply the patch, build the affected subgraph on a DuckDB copy containing the incident's data, and compare test results before and after. Pass means: originally failing tests now pass, and no previously passing test fails. As built (LH-053): `Sandbox.verify` (`agents/fixer/sandbox.py`) builds `<model>+` twice, on the unpatched and on the patched worktree, each against its own copy of the warehouse file and the `dev` target, with a fixed `PATH` and no inherited environment. A test the patch deletes counts as failing, and a build where nothing failed first does not pass. `verify_incident` (`verify.py`) retries from the failure output up to `FIXER_MAX_ATTEMPTS`, and `FixRepository.save_attempts` stores every attempt and sets the incident to `fix_proposed` or `fix_unverified`.
4. On failure, feed the error back and retry, up to the attempt limit (FR-FIX-03).
5. On success, the GitHub App pushes branch `heal/<incident-id>` and opens a pull request using the PR template in section 10.3. As built (LH-054): `vcs/` holds `AppAuth` (App JWT, cached installation token), `GitHubClient` (branch, one commit from the patch's new file texts, pull request, issue, close; approve and squash-merge only with an approver's token passed per call) and `render_pull_request`. The client re-checks the `heal/<id>` branch name and every path, and never repeats a request that may have reached GitHub. For external root causes, it opens an issue instead (FR-FIX-05). As built (LH-055): `Suggester` drafts a title, the component to change, the change, an optional sketch, how to verify and risks from the diagnosis and evidence (no repository files), and `file_suggestion` stores it as a `suggestion` fix (migration 0007 adds `fix.suggestion`), opens one issue through `GitHubClient.open_issue` and sets the incident to `suggestion_filed`. A retry after a GitHub failure reuses the stored draft; only `open_issue` is reachable on this path.

### 8.6 LLM layer

`lineageheal.llm` is the only way agents reach a model (IF-SW-05). Agents build an `LLMRequest` (a prompt and a tier, `standard` or `light`) and call `LLMClient.complete` or `complete_structured`; they never name a provider or model.

- **Endpoints.** The client holds an ordered list of `Endpoint`s, each a `Provider` plus its own token-bucket limiter. The limiter spaces calls evenly to the configured requests per minute, so the free-tier quota is respected before a provider has to refuse (LH-041).
- **Retries and fallback (NFR-REL-03).** A server error or timeout is retried on the same provider with doubling backoff, then the next provider is tried. A rate-limit error moves to the next provider at once when there is one, and waits for the provider's `retry-after` when there is not. A rejected request (bad key or parameters) is raised immediately.
- **Keeping an outage short (LH-114, D-87).** Retries once cost a call up to about five minutes against a provider that went quiet: each attempt waited up to 90 seconds and there were three, and the Investigator's time budget is only checked between steps. Now one request waits at most `LLM_ATTEMPT_TIMEOUT_SECONDS` (30), a provider is retried only while the call is within `LLM_CALL_DEADLINE_SECONDS` (60; a wait that would pass it is not started), and a provider that failed all its attempts goes to the back of the order for `LLM_COOLDOWN_SECONDS` (60), so the next calls go straight to the next provider instead of paying for the struggling one again. A cooling provider is not removed: it is still tried last, and when every provider is cooling they are all tried in order, so an outage that ends is noticed within one call. A rejected request does not start a cooldown. **A request too large for one provider (LH-126, D-97)** is a fourth kind of failure, `RequestTooLargeError`: Groq's 413 (a single request above its tokens per minute) and its `context_length_exceeded` code, and a 413 from Gemini. The client goes straight to the next provider without a retry, a wait or a cooldown, since the provider is healthy and would refuse the same request after any wait; with no other provider the error surfaces at once. **Tokens per minute (LH-129, D-99).** A free tier can cap tokens as well as requests (Groq: 8,000 a minute), and an investigation's few large calls once left the Fixer's first call over quota. Each endpoint may carry a `TokenWindow` (`GROQ_TOKENS_PER_MINUTE`, 8,000 by default; `GEMINI_TOKENS_PER_MINUTE`, 0 meaning no pacing, since Gemini's limits differ by project). Before a call the client estimates its tokens with `llm.tokens` (the prompt and system prompt at 3.5 characters a token, plus the reply's cap or 1,000 tokens), the same estimate the Fixer budgets with. A request larger than the whole minute is `RequestTooLargeError` without being sent; one the minute has no room for yet goes to the next provider at once, as a refused quota does, or waits for the oldest calls to leave the minute when there is no other provider. After a call the tokens the provider reports are recorded in the window. A test checks that a Fixer prompt at its budget plus the reply's reserve fits Groq's minute. `LLM_PROVIDER_ORDER` chooses who is first (default `gemini,groq`); a provider without a key is left out.
- **Structured output.** `complete_structured` asks for JSON matching a Pydantic model's schema, accepts a fenced reply, and on an invalid one asks once more, naming the problem. The result keeps every completion, so token accounting includes the correction.
- **Records.** Every completion carries provider, model, input and output tokens and latency, which LH-043 persists; prompt versions join them with LH-042. Prompt text and keys are never logged.
- **Testing.** `FakeProvider` replays a script of answers and failures and keeps the requests it received; nothing in CI calls a real model.
- **Configuration.** Model IDs per tier and requests per minute per provider are settings (`GEMINI_MODEL`, `GEMINI_LIGHT_MODEL`, `GROQ_MODEL`, `OPENROUTER_MODEL`, `*_REQUESTS_PER_MINUTE`). `GeminiProvider` and `GroqProvider` call the two REST APIs over plain `httpx` and make one attempt per call; `OpenRouterProvider` reuses `GroqProvider` with OpenRouter's address, because the protocol is the same, and serves the free variant of Groq's model (D-117, LH-149). `build_client` in `llm/factory.py` assembles them from settings in `LLM_PROVIDER_ORDER` (default Gemini, Groq, OpenRouter), leaving out a provider with no key. A run's manifest records the OpenRouter model beside the others. `lineageheal dev llm-smoke` checks keys and model IDs against the live services.

### 8.7 Prompts

Prompts are Markdown files in `src/lineageheal/agents/prompts/`, named `<agent>.<purpose>.v<N>.md`, with YAML front matter listing their variables (LH-042). `PromptRegistry` loads them all at start-up and refuses a malformed file, so a typo fails at load rather than in a live run: the declared variables must be exactly those the template uses, and rendering needs exactly those values. The newest version is the default and an older one can be pinned; the `id` (`detector.classify.v1`) is what `agent_run.prompt_versions` records (NFR-REPRO-01).

A change is a new version file; old ones stay. `versions.lock.json` holds a SHA-256 per prompt, and a test fails when a locked file's content changes under the same version (NFR-MAINT-03). Feed data goes through the `untrusted` filter, which wraps it in `<data name="...">` tags it cannot close and truncates it, and the templates run in a Jinja sandbox with undefined variables as errors.

## 9. Application data model

```mermaid
erDiagram
    PIPELINE_RUN ||--o{ SIGNAL : produces
    INCIDENT ||--|{ SIGNAL : groups
    INCIDENT ||--o{ AGENT_RUN : "investigated by"
    AGENT_RUN ||--o{ EVIDENCE : collects
    INCIDENT ||--o{ FIX : proposes
    FIX ||--o{ REVIEW : "decided by"
    KNOWLEDGE_DOCUMENT ||--|{ KNOWLEDGE_CHUNK : "split into"
    LINEAGE_NODE ||--o{ LINEAGE_EDGE : "source of"
    BENCHMARK_RUN ||--|{ BENCHMARK_RESULT : contains
```

Plus standalone tables: `ingestion_log`, `lineage_events` and Dagster's own schema. There are no LangGraph checkpoint tables: a run does not pause for review (D-106).

### Ingestion log

`ingestion_log` (FR-ING-06) holds one row per ingestion attempt, successful or not:

| Column | Meaning |
|---|---|
| `source`, `dataset`, `trade_date` | What was asked for |
| `outcome` | `stored` (a new object), `unchanged` (an identical file was already there), `no_data` (the source had nothing) or `failed` |
| `object_key`, `size_bytes`, `sha256` | The raw object, for `stored` and `unchanged` |
| `http_status` | The source's answer, when there was one |
| `error` | Why a `failed` attempt failed (truncated, never a secret) |
| `started_at`, `finished_at` | Timezone-aware UTC timestamps |

The database enforces the rules, not just the code: an unknown outcome, a stored file without its key, hash and size, and a failure without a reason are all rejected. Migrations are Alembic revisions written by hand, and a test fails if the models and the migrations ever describe different schemas.

What the log is for:

- **Choosing a version.** A day's file can be republished (AMFI did, repeatedly). `stored_versions(source, dataset, trade_date)` returns each stored object with the time it first arrived, oldest first, so silver can pick the latest version by arrival time (D-21). An `unchanged` re-ingest does not move a version, and failed or empty attempts add none.
- **Late and missing data.** Together with the exchange calendars it distinguishes "no file expected" from "file missing" (FR-ING-07).

How it is used:

- It is optional. With no `DATABASE_URL`, ingestion works exactly as before and keeps no log. With one, `ingest` and `backfill` record every attempt, and a failure to write the log is an error, because a silent gap would hide exactly what the log exists to show (D-24).
- Files written by a fault injector are logged as ordinary stored versions with no HTTP status, so the log matches what is actually in the raw zone.
- `lineageheal db upgrade` and `db status` manage the schema; `lineageheal log` reads recent attempts.

### Application tables (LH-036, D-39)

Seven tables hold the healing workflow's state. The benchmark's published runs are one table, `benchmark_run` (run id, when it was scored and published, the number of test faults and the whole report as JSON; LH-120), because the dashboard shows a report as a unit and the per-fault results stay in the run's files. The other benchmark tables in the diagram are not built; the rest of this sentence is superseded: The benchmark tables in the diagram are created by the task that defines them (LH-069), because their shape depends on the benchmark runner. The lineage and knowledge tables are described below.

| Table | One row per | Key columns |
|---|---|---|
| `pipeline_run` | dbt run | `run_id` (the Dagster run id, text, which is also the folder under `runs/`), `status` (`failed` when any signal is an error, `succeeded` otherwise), `counts`, `skipped_models`, `artifacts_prefix` |
| `signal` | failure observation | `run_id`, `incident_id` (empty until the Detector groups it), `kind`, `severity`, `model`, `column_name`, `check_type`, `failures`, `message`; unique per run, kind and name |
| `incident` | grouped failure | `status` (the lifecycle below), `fault_class` (the five classes or `unknown`), `confidence`, `classified_by` (`rules`, or prompt and model), `summary`, `severity`, `root_node`, `fingerprint` (the cause across runs), `affected` (JSON: models, columns, gold tables), `lineage_version`, `root_cause` (JSON, the Investigator's), `opened_at`, `resolved_at` |
| `agent_run` | healing execution | `incident_id`, `status`, `model_ids`, `prompt_versions` (prompt id to content hash), `llm_calls`, token counts, `trace_url`, `error` (NFR-REPRO-01). Opened `running` before the search; closed with its evidence and the incident update in one transaction (`InvestigationRepository`, D-52) |
| `evidence` | tool output | `agent_run_id`, `tool`, `arguments`, `output`, `hypothesis`. `arguments` and `output` are stored as plain JSON: a tool returns warehouse rows as they are, with `date` and `Decimal` values, so `json_safe` turns them into text first (dates as ISO text, decimals as text so their digits stay). Without it the save fails: psycopg encodes JSONB itself, SQLAlchemy lets its error out unwrapped, and a single such value lost the whole investigation (LH-113) |
| `fix` | proposed change | `incident_id`, `kind` (`dbt_patch` or `suggestion`), `status`, `patch`, `files`, `sandbox_result`, `suggestion` (for a `suggestion` kind: title, target, change, sketch, how to verify, risks), `branch`, `github_url`, `github_number` |
| `review` | approver decision | `fix_id`, `reviewer_login`, `decision`, `reason` |
| `web_session` | signed-in dashboard session (LH-059) | `id_hash` (SHA-256 of the cookie's session id, so the table holds no usable cookie), `github_id`, `login`, `token_encrypted` (the approver's GitHub token, Fernet-encrypted with a key derived from `SESSION_SECRET`), `csrf_token`, `created_at`, `expires_at` (checked to be after creation). No foreign keys; expired rows are pruned at sign-in |

- **The database enforces the lifecycle's rules,** as it does for the ingestion log, so a bug in the Fixer or the API cannot write a state the design forbids: an incident is `resolved` exactly when it has a resolution time; a confidence is between 0 and 1; a finished agent run has an end time and a failed one says why; a `dbt_patch` has a diff; **a patch cannot be `verified`, `published` or `merged` without a sandbox result on record** (the rule that no pull request is opened for an unverified patch); a published fix links to GitHub; a rejection has a non-blank reason.
- **Deleting an incident** deletes its agent runs, evidence, fixes and reviews, but only releases its signals, which belong to the run that raised them.
- **`record_run`** (`store/runs.py`) imports the `RunSummary` that LH-034 writes to `runs/<run_id>/signals.json`. It is idempotent: a run already recorded is left as it was. A summary that repeats a signal is refused whole, since a half-imported run would read as a healthy one.
- **Structured data** (the root cause, evidence output, counts, model and prompt versions) is JSON, stored as JSONB on Postgres and plain JSON on SQLite, which the unit tests use. The test engine switches SQLite's foreign keys on so that the same rules apply there.

### Lineage tables (LH-092, D-44)

`lineage_version`, `lineage_node` and `lineage_edge` keep built lineage graphs (FR-LIN-04). `LineageRepository` (`store/lineage.py`) saves and loads them.

- **A version is the manifest hash** of LH-039. Its nodes and edges belong to it, and an edge's source and target must be nodes of the same version, so a graph can never point into another one.
- **The current version is the one activated most recently.** There is no `current` flag that two rows could both claim. `save` returns True for a new version and False for one already stored; saving an older version again (a model change was reverted) activates it again, and saving the current one changes nothing.
- **Two versions are kept,** the current and the one before it, so a change can be compared with what it replaced. A new version deletes older ones; the foreign keys cascade to their nodes and edges. An incident records the version it was diagnosed against (LH-045), and a version an incident uses is never deleted: pruning skips it, and the foreign key from the incident refuses the delete in any case.
- **The database refuses** an unknown node or edge kind and a guessed (`inferred`) edge between anything but row-set nodes (FR-LIN-05).
- **Saving is one transaction,** so a graph is stored whole or not at all.

### Incident lifecycle

```mermaid
stateDiagram-v2
    [*] --> detected
    detected --> investigating
    investigating --> fix_proposed: verified dbt patch
    investigating --> suggestion_filed: root cause outside dbt
    investigating --> fix_unverified: no patch passed sandbox
    investigating --> unresolved: budget exhausted
    fix_proposed --> approved: approver approves
    fix_proposed --> rejected: approver rejects
    approved --> resolved: next pipeline run passes
    rejected --> resolved: fixed manually
    suggestion_filed --> resolved: fixed manually
    fix_unverified --> resolved: fixed manually
    unresolved --> resolved: fixed manually
    resolved --> [*]
```

### Knowledge tables (LH-047, D-47)

| Table | One row per | Key columns |
|---|---|---|
| `knowledge_document` | runbook (later, decided incident) | `namespace` (`live`, or the benchmark's own), `source` (`runbook` or `incident`), `slug`, `title`, `fault_class`, `feeds`, `content_hash`, `indexed_at`; unique per namespace, source and slug |
| `knowledge_chunk` | section of a document | `document_id`, `position`, `heading`, `text` (title, heading and body, which is what is embedded and searched), `embedding` (`vector(384)`), `embedding_model` |

Migration 0006 enables the pgvector extension and adds an HNSW index on `embedding` using cosine distance and a GIN index on `to_tsvector('english', text)`; a keyword query must repeat that expression to use the index. On SQLite, which the unit tests use, the vector is stored as JSON and the full-text index is not created. `lineageheal index` is idempotent: it skips a runbook whose text and embedding model are unchanged before embedding anything, replaces an edited one in one transaction, and removes one deleted from the repository. A runbook that does not follow the template stops the run before anything is removed.

## 10. API and review flow

### 10.1 Endpoints

| Method | Path | Access |
|---|---|---|
| GET | `/health` | Public |
| GET | `/auth/login`, `/auth/callback`; GET `/me` | Public |
| POST | `/auth/logout` | Signed in (CSRF token) |
| GET | `/feeds/health` | Public |
| GET | `/incidents`, `/incidents/{id}` | Public |
| GET | `/incidents/{id}/lineage`, `/incidents/{id}/fix` | Public |
| POST | `/incidents/{id}/approve` | Approver |
| POST | `/incidents/{id}/reject` (reason required) | Approver |
| GET | `/runbooks`, `/runbooks/{slug}` | Public |
| GET | `/benchmark/runs`, `/benchmark/runs/{id}` | Public |

As built (LH-058) the app is created by `create_app(settings)` in `api/app.py`, so a test gets its own settings and database, and is served by `lineageheal api` or `make api`. Conventions every endpoint follows:

- **Errors** are RFC 9457 `application/problem+json` with `type`, `title`, `status`, `detail`, `instance` and, for a rejected input, `errors` (a field and a message each, never the submitted value). `type` is `urn:lineageheal:problem:<slug>` and a slug never changes meaning. An endpoint raises `ApiError(status, slug, title, detail)`; unknown URLs, wrong methods and unhandled exceptions get the same shape, and a 500 carries no internals.
- **Pagination** is `limit` (1 to 100, default 25) and `offset`, answered as `{items, total, limit, offset}`; a value out of range is a 422.
- **Health.** `GET /health` is liveness and never uses the database. `GET /health/ready` runs `SELECT 1` and compares the migration revision with this code's head, answering 503 problems `database-unavailable` or `schema-out-of-date`.
- **Incident endpoints (LH-060, D-62).** All public and read-only. `GET /incidents` takes `status`, `fault_class`, `severity` and `feed` filters (unknown values are a 422 naming the parameter) and the usual `limit` and `offset`. `GET /incidents/{id}` returns the stored diagnosis, the signals, the latest investigation with numbered evidence (`RootCause.evidence_ids` refer to those numbers), the fixes in brief, and the past incidents and runbook sections the Investigator itself retrieved, read from its stored `search_knowledge` evidence, so the API host never loads an embedding model. `GET /incidents/{id}/lineage` returns the paths from the root cause to the failing columns and, through their columns, the affected gold tables (a table's row-set node only receives filter edges, so it is not followed), tagged `root`, `affected` or `path`, from the graph version the incident was diagnosed against, with `unreached` listing affected nodes the root does not feed and `truncated` set past 40 targets. `GET /incidents/{id}/fix` returns the newest fix with its diff, the suggestion for a cause outside dbt, and the sandbox verdict (statuses and the lists of fixed, still failing and broken nodes), never the raw dbt output tail, which holds local paths. A concluded root cause carries the incident's confidence, since that is where a conclusion stores it. The status of a pull request or issue is the stored one; reading one incident or its fix reconciles with GitHub first (LH-103, D-70). A database failure is a 503 `database-unavailable` problem that does not repeat the error. The `feed` filter reads the model naming convention on the root node, so an incident rooted in a gold table has no feed.
- **Benchmark endpoints (LH-120, D-90).** `GET /benchmark/runs` lists published runs, newest scored first, each with its headline numbers per system (top-1, patches passing, median time), and `GET /benchmark/runs/{run_id}` serves one run's full scored report, with a typed schema (`core/benchmark_report.py`) shared with the publisher so the dashboard's generated types are real. Both are public and read-only, and there is no write endpoint: a run reaches the API only through `lineageheal bench publish`, run by whoever ran the benchmark against the deployed database. A run published in an older report shape answers a 503 problem saying to publish it again, without echoing what is stored.
- **Cross-origin access** is limited to `API_CORS_ORIGINS` with credentials allowed, because sign-in will use a cookie.
- **Database.** The engine is created on first use from `DATABASE_URL`; endpoints are plain `def` functions over the synchronous repositories (D-59).

**Dashboard and API on one origin (LH-062, D-61).** The dashboard calls the API under `/api`. In development Vite proxies `/api/*` to `localhost:8000`, removing the prefix because the API's own paths have none; production does the same with a proxy on the dashboard host (a deployment task). The browser therefore sees one origin, the session cookie is sent without `SameSite=None`, and CORS is not needed for credentials. `web/openapi.json` is the API's schema (`lineageheal dev openapi-schema`) and `web/src/api/schema.d.ts` the types generated from it by `make web-types`; a unit test compares the committed schema with the running API.

**Sample incidents (LH-100, D-63).** `lineageheal dev seed-demo` stores three incidents through the same repositories the healing graph uses, so the dashboard reads them like real ones: an AMFI header rename (`NAV` for `Net Asset Value`) with a verified patch published as a pull request, an NSE price unit change with a patch the sandbox rejected and a second it accepted (not yet published), and a missing AMFI report with a suggestion filed as an issue. They are built from the project itself (`demo/scenarios.py`): node names from the lineage graph, test ids from the compiled manifest, runbook hits from `docs/runbooks/`, the calendar answer from the real seed, and each patch is the real model file with one exact edit applied, so a model that changed makes the scenario fail loudly. No model made them, so each investigation records zero calls and the id `seed`; they hold no invented past incidents. They are told apart only by a `seed:` fingerprint, which no endpoint returns, and `--reset` removes exactly those incidents and the runs stored for them. The late-data incident is rooted at the whole AMFI file, so its lineage slice runs from the file through its columns to both gold tables.

**Approve and reject (LH-061, D-67).** `POST /incidents/{id}/approve` and `/reject` sit behind `approver_action` (signed in, on the allowlist, CSRF token and `Origin`), which runs before anything else, so nothing is sent to GitHub for someone who may not decide. The incident must be `fix_proposed` with a published dbt patch; the pull request is read first and must be open and have the fix's own `heal/<id>` head, so the API never acts on another pull request that happens to share a number.

- **Approve** reads the approver's GitHub token from their session (stored encrypted), submits an approving review with it and squash-merges with it; the App never merges (IF-SW-06). GitHub requires the review before it will merge and cannot say beforehand whether the merge will be accepted, so a refused merge (required checks pending, a conflict) leaves the approving review on the pull request, records nothing and answers 409 with GitHub's own reason, and the approver can try again.
- **Reject** requires a written reason (blank or over 1000 characters is a 422). The App closes the pull request with a comment naming the approver and quoting the reason, with `@` mentions defused so it cannot notify anyone; closing is not merging, so it needs no user token.
- **Reconciling on read (LH-103, D-70).** `api/reconcile.py` runs in `GET /incidents/{id}` and `/fix`, never in the list. For the newest published fix it asks GitHub at most once a minute (the last lookup per fix is kept in the API process). A pull request is trusted only if its head is the fix's own `heal/<id>` branch; one merged there is recorded as an approval by the merger, one closed unmerged as a rejection by `github` with the reason "Closed on GitHub; no reason was recorded.", both through the same transaction as a dashboard decision and skipped if a decision exists. A closed issue marks its suggestion `closed` and is not a decision. Any GitHub failure, or GitHub not being configured, is logged and the stored state is served, with nothing written.
- **Recording** happens only after GitHub has done it, in one transaction: the review, the fix (`merged` or `closed`) and the incident (`approved` or `rejected`). The database allows one review per fix (migration 0009), so two approvers racing cannot both record. If GitHub acted but recording failed, the answer is a 503 `decision-not-recorded` that says the pull request was changed on GitHub, since retrying cannot help; reconciling on read (LH-103) closes that gap.
- **Failures** are problems an approver can act on: 401 `github-token-unusable` (sign in again), 403 `github-forbidden`, 409 `github-refused` or `not-decidable`, 503 `github-unavailable` (not configured, rate limited or unreachable). Messages carry GitHub's short reason and never a token.
- The incident detail now returns the `decision` (decision, reviewer, reason, time), so the dashboard can show who decided.

**Runbooks screen (LH-066, D-73).** `/runbooks` lists every runbook with its fault class and feeds; `/runbooks/:slug` shows one section by section, in the file's order, from the API's `sections`. A small renderer (`features/runbooks/markdown.tsx`) handles the forms the runbook template allows (paragraphs, bulleted and numbered lists, bold, inline code); it builds React elements and never sets HTML, so runbook text cannot inject markup, and any other syntax shows as plain text. A runbook the API cannot find says so and keeps the way back; any other failure offers a retry. The incident page's related runbook sections link to the runbook they came from (similar past incidents have no page and stay plain text).

**Overview screen (LH-101, D-72, LH-130).** The home page is four cards that load and fail independently, so one failing request never blanks the others. Feeds shows each dataset's status in words (Up to date, Late, Failing, No data yet), newest day and lag from `/feeds/health`, with a failed attempt's reason beneath. The latest run shows pass or fail, when, and its error, warning and skipped-model counts, or "No run recorded yet". Open incidents counts the six statuses where something is still to be done (`detected`, `investigating`, `fix_proposed`, `fix_unverified`, `suggestion_filed`, `unresolved`) and lists the newest five, linking to each. The list endpoint filters by one status, so the card asks once per open status for its newest five and merges them, which keeps the count exact with no API change. The benchmark card (LH-130, D-101) reads the same run list as the benchmark screen, whose summaries already carry the headline numbers, so it adds no endpoint: for the newest run, LineageHeal's top-1 with the best baseline's beneath it (the baseline with the highest measured top-1, never LineageHeal or the scenario-only `none`), patches passing and median time, every rate with its interval and counts on hover, and a link to that run; with no published run it says so, and a run without LineageHeal says that instead of showing a baseline alone.

**Benchmark screen (LH-075, D-100).** `/benchmark` shows the newest published run and `/benchmark/:runId` a chosen one, so a link to a run stays a link to it; with several runs a native `select` switches between them. It reads `GET /benchmark/runs` (once, at the API's page cap, since runs are published by hand) and then the chosen run's report, never before the list has named one. The report is shown as tables, each with a hidden caption and row headers: every system over all test faults (top-1, top-3, fix location, patches passing over patches produced, patch coverage over dbt faults, median and p90 time, mean calls and tokens, faults with crashes) and top-1 per fault class in the project's order, with a dash where a system has none. Every rate shows its Wilson interval as "72% (52–86%)", with the counts on hover. With no published run the screen says how one is published, and a failed request says why and offers a retry. Below the tables (LH-131) come the PRD goals, each in words beside a badge that also says met or not met: G1 to G3 for LineageHeal, and G4 per fault class as ahead, tied or behind the best baseline and whether the lead is beyond chance (the intervals do not overlap); a run without LineageHeal says that its goals are not checked. Then the held-out replay case by case and system by system, never as a rate (D-89), where a crash reads as a miss and a scenario that could not be built as unscored; then what produced the run (when it was scored, test faults and any seed results left out, models with their temperature, prompt ids and the lockfile hash), so a reader can tell whether two runs are comparable. Above the per-class table (LH-130, D-101), a chart shows the same figures as one panel per fault class: a row per system with its name, a dot at its top-1 rate and a line across the interval on a 0 to 100% track, and the figure in words. LineageHeal is drawn in the chart emphasis colour (`--chart-emphasis`, slot 1 of the dataviz reference palette in each mode) and the baselines in grey; a row with no faults in the class shows a dash and no dot, and a zero rate is a dot. Hovering a row names the system, class, rate and counts. The chart is in-repo SVG and HTML with no library, is one labelled image that points to the table, and a narrow panel (a container query) puts each name above its track. The class order is shared by the chart and the table (`classesIn`), so they cannot disagree.

**Review controls (LH-065, D-68).** The Proposed fix card ends with a Review panel, driven by who is asking and what the incident is waiting for. While a published dbt patch awaits a decision: an approver sees "Approve and merge…" and "Reject…"; a signed-in non-approver sees why there are no buttons; a signed-out visitor sees a sign-in link. A suggestion or an incident past waiting shows nothing, and a decided incident shows who decided, when and (for a rejection) why. Hiding the buttons is courtesy: the server checks on every request.

- **Confirmation** is the browser's own modal `<dialog>`, so focus stays inside, Esc closes it and focus returns to the button that opened it. Approve says what will happen and as whom (an approving review as the approver, squash-merging pull request #N with their GitHub account) and that a merge cannot be undone from here. Reject requires a written reason (the button stays off until it is not blank, at most 1000 characters) and says the reason will be posted on the pull request.
- **While a request runs** the dialog cannot be dismissed and its buttons are off, so a double click cannot send a decision twice. A failure stays inside the dialog with the API's own words (GitHub's reason for a refused merge, for example), the dialog stays open and the approver can retry; a token GitHub no longer accepts adds a sign-in link, and a CSRF failure says to reload.
- **After a decision** the incident, its fix and the list are read again, so the page shows the recorded decision and the new status. The header badge gains **Sign out**, which posts to the logout endpoint with the CSRF token and refreshes `/me`.
- A seeded incident's pull request number is not a real one, so approving it is refused by the head check (D-67); the approve flow is shown for real on an incident published by `heal --publish`.

### 10.2 Review sequence

```mermaid
sequenceDiagram
    participant GA as GitHub Actions
    participant AG as Agents
    participant SB as Sandbox (DuckDB)
    participant APP as GitHub App
    participant PG as Postgres
    participant API as FastAPI
    actor R as Approver

    GA->>AG: heal job with run artifacts
    AG->>PG: create incident, store evidence
    AG->>SB: apply patch, build affected subgraph
    SB-->>AG: tests pass
    AG->>APP: push branch, open pull request
    AG->>PG: status fix_proposed (the run ends here)
    R->>API: approve (signed in with GitHub)
    API->>API: check allowlist and CSRF token
    API->>APP: approving review + squash merge with approver's token
    API->>PG: record decision
    GA->>AG: next heal job
    AG->>PG: learn: index the decided incident and its outcome
```

The API never runs the agents: indexing needs the embedding model, which the API host is kept free of (D-62), so the decision is learned by the next `heal` run or by `lineageheal learn`.

### 10.3 Pull request template (agent-generated)

```markdown
## Incident <id>: <one-line summary>

**Fault class:** <class> · **Confidence:** <0.00–1.00>

### Root cause
<explanation>

### Lineage path
<root node> → … → <failing column>

### Evidence
- <evidence item with tool and value>

### Change
<what the patch does and why>

### Verification
<tests that failed before and pass now; count of tests still passing>

[View incident in dashboard](<url>) · [Agent trace](<url>)
```

## 11. Retrieval design

- **Corpus:** runbooks (`docs/runbooks/*.md`, chunked by heading) and decided incidents (one document each: summary, root cause, fix, decision, reviewer reason).
- **Embedding:** `BAAI/bge-small-en-v1.5` via fastembed, 384 dimensions, stored in pgvector with an HNSW index.
- **Keyword search:** Postgres `tsvector` with a GIN index.
- **Fusion:** reciprocal rank fusion (k = 60) over both result lists. Filters by fault class and source are applied inside each search, so a filtered query still fills its limit. Each search returns 20 candidates, and the keyword side matches any query word (English-stemmed), because queries are sentences, not exact names. A hit reports its fused score and each search's rank (`rag/retriever.py`, `lineageheal search`).
- **Benchmark isolation:** benchmark runs use a separate namespace containing runbooks plus seed-split incidents only (FR-KB-03, FR-BEN-07).

## 12. Benchmark design

### 12.1 Fault specification

```yaml
id: nse-schema-drift-007
class: schema_drift
source: nse
dataset: cm_bhavcopy
trade_date: 2024-09-12
split: test
seed: 7
injection:
  type: rename_column
  column: ClsPric
  new_name: ClosePrice
expected:
  root_cause: raw.nse.cm_bhavcopy.ClsPric
  fix_location: dbt
```

The specification has three optional additions for the held-out replay (LH-117, D-88). `pipeline: pre_july_2024` runs the case on the pre-change project and converts the NSE bhavcopy history before 8 July 2024 to the old layout as it is copied in; it is only valid for the NSE bhavcopy on 2024-07-08. The injection `real_file` delivers the day's real file unchanged (the fault is that the project cannot read it) and needs a replay. `expected.also_accept` lists further nodes that count as right, for a fault with no single column to name. The split `heldout` marks a replay: scored apart from the corpus, never indexed, and kept in `benchmark/heldout/`, so the corpus's counts and checks are unaffected.

### 12.2 Run procedure

For each fault and each system (LineageHeal, rule-based, plain LLM):

1. Build a sandbox DuckDB with clean data up to the fault's date.
2. Copy the day's raw files and apply the injector.
3. Run the pipeline for that date and collect signals.
4. Run the system under test and record diagnosis, patch, verification result, timings, LLM calls and tokens.
5. Score against the expected root cause and fix location.

Results are written per fault, so an interrupted run resumes where it stopped (FR-BEN-06).

**Specifications and the injection engine (LH-067, D-74).** Each fault is one YAML file validated by `benchmark/spec.py` (`FaultCase`): `id`, `class`, `source`, `dataset`, `trade_date` (2024-01-01 or later), `split`, `seed`, an `injection` (a type with its own parameters) and `expected` (the root-cause node and where the fix belongs). Unknown fields are errors, the injection type must agree with the class (`rename_column` is schema drift, `blank_value` nulls, `duplicate_row` duplicates, `scale_values` unit change, `stale_date` and `withhold_file` late data), a late-data fault can only be fixed outside dbt, and the root cause must be in the fault's own dataset. `benchmark/loader.py` reads a file or a folder and refuses two files with one id, since results are stored per id. `benchmark/injection.py` applies a case to a file's bytes and returns the damaged bytes, or None for a withheld file; the row it damages is chosen from a hash of the seed, so the same specification gives the same bytes on any Python version. Nothing is written by the engine; the runner (LH-069) stores the result in a sandbox copy. AMFI `navall` and NSE `cm_bhavcopy` have injectors (LH-105, D-75); the other NSE datasets are not yet covered and FBIL waits for access (LH-080), and an unsupported dataset is refused, not guessed. A bhavcopy is a zip, so the engine opens it, damages the one CSV (columns found by name, fields split outside quotes and kept as published, the file's own line ending kept) and writes a new zip with the original entry name and fixed timestamp, compression and attributes, so the same specification gives the same bytes; a duplicate repeats a whole data line (a repeated `TckrSymb`, `SctySrs`, `TradDt` key) and a unit change multiplies a price column, leaving empty prices empty. Which dbt check catches each injection is established by the runner's sandbox, not here.

**Injectors so far.** `lineageheal.benchmark.faults` holds pure bytes-to-bytes injectors for AMFI reports: `blank-nav` (nulls), `duplicate-row` (duplicates), `rename-column` (schema drift), `wrong-date` (late data: a stale report), and `negative-nav` (invalid values, which is not one of the five classes). A test asserts which bronze check catches each one. `lineageheal dev inject-fault` stores an injected copy as a new version in a local raw zone, for rehearsals and demos, and refuses to run when `RAW_ZONE_BACKEND` is `r2`, so faults cannot reach production data. These five fixed injectors remain as the demo's presets; the specification engine adds parameters, a seed and the unit-change fault (every NAV multiplied by a factor, as paise for rupees would be), which the price and NAV jump checks (LH-028) are there to catch.

**The corpus (LH-068, D-76, D-86, D-93).** `benchmark/cases/` holds 105 specifications, written by `scripts/make_corpus.py` and committed: seven cases for each feed and fault class, over AMFI `navall`, NSE `cm_bhavcopy` and FBIL `reference_rates`, each in all five classes. In each class and feed two cases are the seed split and five the test split, so there are 30 seed and 75 test cases; only the test split is reported and the seed split is what the retrieval index may learn from (FR-BEN-07). Each case varies the column damaged (and, for unit changes, the factor), in every feed four of the seven late-data cases are a withheld file and three a stale date, and the date comes from a hash of the case's slot, spread over 2024-01-02 to 2026-10-23, on a day the feed publishes (the NSE calendar decides for AMFI and NSE; for FBIL see below) and clear of 1 to 15 July 2024, which the held-out replay owns (LH-071). `benchmark/corpus.py` checks the set as a whole (size, every class in both splits, no case on a day without a file, no two identical faults) and a test runs it on the committed files and checks every field is what the generator writes. FBIL's withheld files are seen by its own calendar and expected-file check (LH-108), which warns for a weekday with no rate that is not a bank holiday (LH-132).

- **FBIL's dates (LH-121, D-93, D-103).** The generator reads the 57 weekdays without a rate from `seed_calendar_fbil` (until LH-108 it kept the same list in its own code) and picks only other weekdays with at least ten published days since 1 January 2024 before them, which the runner needs to build a case. Before this any weekday would do, and four committed cases, two of them scored, fell on days without a rate. A case on a day that turns out to have none would still show up as a failed scenario naming the date.
- **Adding a class moves dates.** A feed's dates are spaced by how many cases it has, so adding FBIL's unit-change class moved 27 of its 28 earlier cases (no result had been recorded). AMFI's and NSE's did not change.
- **FBIL's unit changes** multiply a rate by 10, 100 or 1,000, each far beyond the move check's failing limit of 20% (D-92). A rate published too small, such as the yen per 1, needs a division, which a specification cannot express; the check's own scenarios cover it. All seven were run through the real runner on a temporary raw zone holding only FBIL files rebuilt from the LH-087 download: each sandbox raises the failing check, which the Detector's rules class as `unit_change`.

**The runner (LH-069, D-77).** `lineageheal bench run --run-id ID --system NAME` evaluates systems over the corpus. `benchmark/scenario.py` builds each fault once into a throwaway sandbox: it copies the feed's newest 15 stored files up to the fault date (at least 10 before it), the other feeds' files for the same dates and one security master (the newest on or before the fault date, or else the earliest after it, since capture only started in July 2026; D-107) from the source raw zone (`BENCH_SOURCE_RAW_ZONE`, default `RAW_ZONE_DIR`, only ever read), injects the fault into the copy of the fault date's file only (a withheld file is simply absent), stages NSE zips and runs `dbt build` on the `bench` target with a fixed `PATH`, no inherited environment and the fault date as `as_of_date`, as the scheduled pipeline passes its run date (D-112: otherwise the calendar would end at the newest date any judged feed has, and a file withheld on a day no other feed publishes, such as an AMFI report on a Sunday, would never be expected). Artifacts and signals are kept in the sandbox under `runs/bench-<case id>/` exactly as a pipeline run's are. Every system receives that one `Scenario`, so conditions are identical (FR-BEN-03). A system implements `diagnose(scenario) -> Diagnosis` (ranked root-cause nodes, fix location, optional patch and sandbox verdict, seconds, calls, tokens). `benchmark/results.py` stores one JSON file per (fault, system) under `BENCH_DIR/results/<run id>/results/`, atomically, beside a `manifest.json` written once with the lockfile hash, model ids, prompt versions and seeds (NFR-REPRO-01); rerunning a run id skips finished pairs, builds a scenario only for pairs still to do, and a system that crashes or a scenario that cannot be built is stored as that result's status, never an abort. The one exception is a provider outage (D-113, LH-144): when no model provider answered one of a system's calls, because every one was rate-limited or failing, the runner stores nothing for that fault and system and stops with a message naming them, so the same run id resumes there once a provider answers; the LLM client's `usage.unanswered` counts such calls. A fault whose history is not backfilled fails as `scenario_failed` and says which feed to backfill; the runner never downloads. Scenarios are deleted after use. Results move into Postgres tables with the benchmark screen (LH-075). The registered systems are `none` (builds scenarios and answers nothing); the baselines (LH-070) and LineageHeal with its isolated index (LH-106) register next.

**FBIL in the benchmark (LH-118, D-86).** A scenario copies FBIL's recent files with the other feeds' (a staged CSV for each, through the project's table stager), so a project with FBIL models does not raise errors for missing files in every case, which the baselines would read first. FBIL's raw file is an HTML table, so `benchmark/html_table.py` edits one header cell, one value or one row in place and leaves every other byte alone, and the injection engine treats it as one more file format behind the same operations. Real builds confirmed each of the four injected classes is visible to the pipeline: a blank rate and a renamed header fail `not_null` on `usd_inr`, a repeated row fails the uniqueness check, and a stale date fails the date-match check.

**LineageHeal in the benchmark (LH-106, D-79).** The `lineageheal` system (`benchmark/systems/lineageheal.py`) runs the same detect and investigate graph as `lineageheal heal`, with nothing live reachable: its application database is a SQLite copy, made per fault, of the run's isolated index; its tools read the scenario's own raw zone and warehouse; and no model call, GitHub item or write goes outside the scenario. The index (`benchmark/knowledge.py`) is built once per run into `<run>/knowledge.db`, in a `bench` namespace, from the runbooks and one resolved-incident document per seed-split fault (FR-KB-03, FR-BEN-07); each seed fault is built into its own sandbox to learn what its checks looked like, so its document reads as a real past incident would (symptoms, then root cause, fix location and a one-line fix), and `build_index` refuses any case that is not seed. The incident documents are written by `rag/incidents.py`, which the live system's learning step will reuse (LH-097). The system's diagnosis ranks the investigations' root causes by confidence and appends their alternatives, so top-1 and top-3 come from one list; its calls and tokens are the difference in the shared client's cumulative `usage` around the fault, so the Detector's classification call is costed too. For the most confident incident whose fix belongs in dbt, the Fixer then drafts a patch and the sandbox verifies it with the production retries.

**Scoring and the report (LH-072, D-89).** `lineageheal bench report --run-id ID` reads a run's stored results and the specifications for their ground truth and writes `report.json` and `report.md` into the run's folder. `benchmark/metrics.py` is a pure function of those inputs, so a report can be regenerated at any time. Only the test split is scored (FR-BEN-07; seed results are counted and ignored), and per system, overall and per fault class, it reports: top-1 and top-3 root-cause accuracy (a hit is a ranked node in the case's accepted set), fix-location accuracy, patches passing the sandbox over patches produced (and over the faults whose fix belongs in dbt, counting a passing patch only on such a fault), the median and nearest-rank 90th percentile of detection-to-fix time (the system's own seconds plus its sandbox seconds, leaving out building the scenario), and mean LLM calls and tokens per fault. A fault whose sandbox could not be built is out of every denominator, being the same for every system; a system that crashed counts as a miss. Rates carry a Wilson 95% interval. The report also checks the PRD goals (G1 and G3 at 70%, G2 against NFR-PERF-01's 5 and 10 minutes) and, for G4, compares LineageHeal's top-1 with the best baseline in each class, saying whether the gap is beyond chance. Because every system answers the same faults, that judgement is a paired test: for each pair of systems, overall and per class, the report lists the faults both were given, the faults only one of them got right, and the exact McNemar p-value, for top-1, top-3 and patch coverage (a passing patch on a dbt fault, since the pass rate's denominator is each system's own patches); a gap is beyond chance when p < 0.05 (D-116, LH-147). Reports scored before that used non-overlapping intervals and carry no p-value. The held-out replay is a table of cases, not rates. Patches passing on the first attempt, with no revision from sandbox feedback, are reported beside patches passing, so LineageHeal's revisions are not counted against baselines that get one attempt (LH-146). A system's own seconds likewise leave out the time its calls were held back for a provider, which each result keeps as `waited_seconds` and the report shows as the mean quota wait (D-114). The JSON holds everything a chart needs for the benchmark screen (LH-075) and the Markdown is rendered from it. `lineageheal bench paper --run-id ID` (LH-140) writes the paper's results from the same JSON, after checking it against the report schema: the overall table, a per-class table of top-1 accuracy and patch pass rate (a dagger marks a class where LineageHeal's lead over the best baseline is beyond chance) and the abstract's headline sentence, as LaTeX fragments in `paper/results/` that the paper reads with `\IfFileExists`. The `none` system is left out, and the baselines come before LineageHeal.

### 12.3 Baselines

- **Rule-based:** maps each failing test to the nearest upstream source of the failing model and applies templated fixes for known patterns. No LLM.
- **Plain LLM:** the same model as LineageHeal, given only the failing test output and the failing model's SQL. No lineage, tools or retrieval.

**What each sees (LH-070, D-78).** Both receive the same `Scenario` as LineageHeal and see only the run's most serious signal (the summary lists errors first) and the dbt manifest of the sandbox run; neither reads the raw files, the column-level lineage graph or any tool. `benchmark/systems/rule_based.py` walks the manifest's model dependencies upward to the nearest raw source (fewest model hops, ties alphabetical, the `raw_zone` meta source ignored), ranks that source's declared columns by token overlap with the failing column (a multi-word column also counts its initials, so `nav_inr` matches `Net Asset Value`) and returns the top three as `raw.<source>.<dataset>.<column>`, or `raw.<source>.<dataset>.*` when the check names no column. Its fix location is `outside_dbt` for the checks the Detector's rules call late data and `dbt` otherwise. `benchmark/systems/plain_llm.py` renders the versioned prompt `baseline.plain.v1` with the signal (check, model and column, rows failed, message) and the failing model's SQL taken from the manifest, and asks the same client LineageHeal uses (so models, retries, fallback and temperature match) for up to three root causes, a fix location and a reason; feed text goes in through the `untrusted` filter. Both baselines also draft patches (LH-107, D-80): see below.

**Patches (LH-107, D-80).** Any system may return a patch in its `Diagnosis` (`PatchRecord`: the unified diff, the files, the changed lines). The runner verifies every patch that has no verdict with the same sandbox, on the scenario's `bench` warehouse and raw zone, building the root cause's table and everything downstream (`model_for_node`: a model for a model column, `source:raw_<feed>.<dataset>` for a raw column, which fixes a latent selector bug in the live Fixer for raw-rooted causes). A patch passes only if every node that failed before it passes after it and nothing that passed now fails; a sandbox that cannot run counts as a failed patch with its reason stored. A system's own time and the sandbox's are kept apart (`seconds`, `sandbox_seconds`) so detection-to-fix time can sum them. Who drafts what:

- **LineageHeal:** the Fixer on the most confident incident that concludes `dbt`, shown the files nearest the root cause through the lineage graph, with its normal verify loop and retries from the sandbox's failure output (`FIXER_MAX_ATTEMPTS`).
- **Plain LLM:** when its own diagnosis says `dbt`, one more call (`baseline.patch.v1`) shown only the failing model's SQL file, returning edits in the Fixer's schema. The same path allowlist and size limits apply, it may edit only that file, and it has a single attempt with no feedback.
- **Rule-based:** one template. If the newest raw file's header differs from the one before by exactly one removed and one added column, the failing model reads the new name as well as the old (`coalesce("new", "old")`, since older files keep the old layout). It reads those two header lines and nothing else of the raw files, from the staged copy for NSE and FBIL (the zip unzipped, the HTML table as CSV), which is also what dbt reads; anything else gets no patch.

### 12.4 Held-out case

The July 2024 replay configures the pipeline as it would have looked before NSE's change, then feeds the real post-change files. Both the file-naming change (outside dbt) and the column changes (inside dbt) appear, testing both fix paths.

**The pre-change pipeline (LH-071, D-85).** The current project reads UDiFF, so the replay needs a project that still reads the old layout, and old files to run it on. `benchmark/heldout/project.py` exports the dbt directory at `HEAD` into a scratch git repository and overlays an old-format `brz_nse__cm_bhavcopy` model (reading `SYMBOL`, `CLOSE`, `TIMESTAMP` and the rest, emitting the same typed columns, with a null instrument id, name and settlement price) and the old columns on the `raw_nse.cm_bhavcopy` source; silver, gold and the checks are untouched. The Fixer, the sandbox and the baselines take that repository as their root. `benchmark/heldout/legacy.py` makes old-format history from UDiFF files: NSE served old files only to 5 July 2024 and the backfill is UDiFF only (D-20), but the formats hold the same rows, so renaming the columns, trimming price padding, writing `05-JUL-2024` dates, ending lines with a comma and sorting by symbol reproduces the real old file for that day byte for byte (a test compares them). Tests build twelve old-format days with real dbt, where every NSE price check passes, and add the first UDiFF day, which fails the symbol and close price checks as it did in July 2024. The held-out cases themselves (no file arriving after the URL change, and the UDiFF file arriving) and the replay run are LH-117.


**The replay (LH-117, D-88).** `benchmark/heldout/` holds two cases for Monday 8 July 2024, the first day NSE served UDiFF only: `nse-heldout-001` (file naming: the old URL was no longer served, so no file arrived; late data, fixed outside dbt in the loader) and `nse-heldout-002` (column layout: the real UDiFF file reaches the old project, which reads the old column names; fixed in dbt). Twelve old columns vanish at once (only `ISIN` keeps its name), so the second case accepts any of them as the root cause. A scenario carries the repository its project came from (`Scenario.repo_root`), and the Fixer, the sandbox and both baselines work on that one, so a replay's patches are against the project NSE's change broke and verified there. Real dbt runs show both halves are visible: the new file fails `not_null` on `symbol` and the prices, and the missing file raises the expected-file warning. Run them with `lineageheal bench run --cases benchmark/heldout --split heldout`; LineageHeal retrieves from the same isolated index as the main benchmark (the corpus's seed split), whichever folder is run. The replay reads real files from the raw zone: UDiFF for 8 July 2024 and about 15 earlier publishing days. The scenario's dbt run is given 8 July as `as_of_date` (D-112), so the file-naming case is seen by the expected-file check even on a day no other feed has a file.


## 13. Security

- **Secrets:** environment variables locally, GitHub Actions secrets in CI, Render and Cloudflare environment settings in deployment. gitleaks runs in pre-commit and CI.
- **GitHub App permissions:** Contents (read and write), Pull requests (read and write), Issues (read and write), Metadata (read), Actions (write, for workflow dispatch). Nothing else.
- **Feed health and runbooks (LH-098, D-71).** `GET /feeds/health` reports the four datasets the loaders offer (`api/feed_health.py`): each one's newest stored trade date, its latest attempt and, for a failed one, the loader's own words clipped to 200 characters; and the newest run with its error and warning counts. A feed is `failing` when its latest attempt failed, `no_data` with no file yet, `late` when its newest date is more than 3 days behind the newest date any feed has, otherwise `ok`. The reference is the data, never the clock, as in the dbt expected-file check (D-37), and the 3 days tolerate a weekend or a holiday; the exact judgement per trading day stays with dbt. `GET /runbooks` (paginated) and `/runbooks/{slug}` read `RUNBOOKS_DIR` with the knowledge index's own parser (`api/runbook_view.py`), so the screen and the index agree on sections; a slug must match a lowercase pattern and is looked up in the folder's listing, never joined to a path; a file that does not follow the template is left out and logged, and a missing folder gives an empty list. The API image does not yet contain `docs/runbooks`, so a deployment must copy it in.
- **Authentication (LH-059, D-60):** GitHub sign-in through the App's user authorisation flow, written over httpx (`api/github_auth.py`). A random one-time `state` in a short-lived cookie is checked at the callback; the cookie's path is the path of `API_PUBLIC_URL` plus `/auth` (`/api/auth` behind the dashboard's proxy), because a browser sends a cookie only to paths under the one it was set for, and it is deleted with the same path (LH-115, D-84). `/auth/login?next=<path>` also remembers where the visitor was in a second short-lived cookie, and the callback sends the browser back there (LH-104, D-69); the path is accepted only if it has a single leading slash and no backslash, scheme or control character, and is checked again at the callback because the cookie is not signed, so the redirect can never leave the dashboard. A session is a server-side row (`web_session`); the browser holds only a random id in an `HttpOnly` cookie (`Secure` when `API_PUBLIC_URL` is https, `SameSite=Lax` by default, `SESSION_COOKIE_SAMESITE` to change it). The row lives no longer than the GitHub token, at most 8 hours; there is no refresh, so an approver signs in again. State-changing requests need the session's CSRF token in `X-CSRF-Token` (read from `/me`) and, when a browser sends an `Origin`, one of the dashboard's, the API's or `API_CORS_ORIGINS`.
- **Authorisation:** the approver allowlist (`APPROVER_GITHUB_LOGINS`, compared case-insensitively) is checked server-side on every state-changing endpoint through one dependency, `approver_action`: a stranger gets 401, a signed-in non-approver 403 before the CSRF check, then the CSRF check. Everyone else, signed in or not, is read-only. A login can be renamed and reclaimed, so the session also stores the numeric `github_id` for a later move to comparing ids.
- **Branch protection:** `main` requires pull requests and passing CI.
- **Prompt injection:** feed data (such as scheme names) is untrusted. Tool outputs are delimited and truncated, the model never chooses which tools exist or what paths are writable, and patches are validated against the path allowlist outside the model.

## 14. Configuration and observability

- **Configuration:** `LH_ENV` selects `dev`, `ci`, `bench` or `prod`. All settings come from environment variables through `lineageheal.core.settings`.
- **Logging:** structlog JSON with `run_id`, `incident_id` and `component` fields.
- **Tracing:** LangSmith, tagged with incident ID, environment and prompt versions.
- **Metrics:** agent run metrics in Postgres, shown on the dashboard and used by the benchmark report.

## 15. Local development

`docker compose up` starts:

| Service | Purpose | Port |
|---|---|---|
| `postgres` | Postgres 17 with pgvector (replaces Neon locally) | 5432 |
| `dagster-webserver` | Dagster UI | 3000 |
| `dagster-daemon` | Schedules and sensors | — |
| `api` | FastAPI with reload | 8000 |
| `web` | Vite dev server | 5173 |

Local DuckDB files live in `./.data/` (git-ignored).
