# LineageHeal

**Self-healing lakehouse pipelines for Indian financial market data, powered by lineage-aware LLM agents.**

[![CI](https://github.com/SlingggShottt/lineage-heal/actions/workflows/ci.yml/badge.svg)](https://github.com/SlingggShottt/lineage-heal/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12-blue)
![dbt](https://img.shields.io/badge/dbt-DuckDB%20%7C%20MotherDuck-orange)
![Ruff](https://img.shields.io/badge/code%20style-ruff-261230)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

> **Status:** under active development. Benchmark figures below are targets until the evaluation is complete.

---

## The problem

Brokers, fintech apps and research platforms depend on daily public feeds such as the NSE bhavcopy, AMFI mutual fund NAVs and FBIL reference rates. These pipelines break often. An industry survey of 200 data professionals reported around 67 data incidents per month, each taking about 15 hours to resolve (Monte Carlo, 2023). When NSE moved to the UDiFF bhavcopy format in July 2024, file names, columns and date formats changed overnight.

Monitoring tools can tell you *that* something broke. Working out *why* (which upstream column, which transformation, which source change) is still manual work for an engineer.

## What LineageHeal does

When a data-quality check fails, LineageHeal:

1. **Detects** the failure from dbt tests and anomaly monitors, and opens an incident.
2. **Investigates** by walking a column-level lineage graph upstream from the failing column to the most likely root cause, using retrieval over past incidents and runbooks.
3. **Fixes** by writing a dbt patch, verifying it in a sandbox, and opening a GitHub pull request that explains the root cause, the evidence and the fix.
4. **Waits for a human.** Every fix is approved or rejected from the dashboard. Nothing merges automatically.

Every agent step is traced, and every resolved incident is stored so that future investigations can learn from it.

## Demo

_Coming soon: a corrupted NSE file → root cause traced through lineage → patch approved from the dashboard._

What works today, rehearsed end to end (ingest real files, build the warehouse layer, inject a fault, watch a check fail): [docs/demo.md](docs/demo.md).

## Architecture

```mermaid
flowchart LR
    subgraph SRC["Public feeds"]
        NSE["NSE bhavcopy<br/>+ reference data"]
        AMFI["AMFI NAVAll"]
        FBIL["FBIL reference rates"]
    end

    SRC --> LOAD["Python loaders"]
    LOAD --> R2[("Cloudflare R2<br/>raw files")]

    subgraph WH["dbt on MotherDuck"]
        BRONZE["Bronze"] --> SILVER["Silver"] --> GOLD["Gold"]
    end

    R2 --> BRONZE
    DAG["Dagster"] -. orchestrates .-> LOAD
    DAG -. orchestrates .-> WH

    subgraph AGENTS["LangGraph agents"]
        DET["Detector"] --> INV["Investigator"] --> FIX["Fixer"]
    end

    WH -- "failed tests,<br/>anomalies" --> DET
    LIN["Column-level lineage<br/>OpenLineage + sqlglot"] --> INV
    KB[("Postgres + pgvector<br/>incidents, runbooks")] --> INV
    FIX --> PR["GitHub pull request<br/>with dbt patch"]
    PR --> UI["React dashboard"]
    UI --> HUMAN{"Human review"}
    HUMAN -- approve --> MERGE["Merge"]
    HUMAN -- reject --> KB
```

See [`docs/design_architecture.md`](docs/design_architecture.md) for the full design.

## Features

- **Lakehouse on free infrastructure**: raw files in Cloudflare R2, bronze/silver/gold models in dbt on MotherDuck, orchestrated with Dagster.
- **Column-level lineage**: built from OpenLineage events and sqlglot parsing of dbt SQL.
- **Root-cause localisation**: agents reason over lineage paths instead of guessing from error messages alone.
- **Incident memory**: hybrid retrieval (vector + full-text) over past incidents and runbooks.
- **Verified patches**: every proposed fix passes `dbt build` in a sandbox before a pull request is opened.
- **Human-in-the-loop**: a dashboard showing the incident, the lineage path, the patch diff and the agent's reasoning, with approve and reject actions.
- **Observability**: every agent run is traced end to end in LangSmith.
- **Reproducible evaluation**: a fault-injection benchmark that runs in GitHub Actions.

## Data sources

| Feed | Publisher | Contents | Frequency |
|---|---|---|---|
| CM-UDiFF bhavcopy | NSE | End-of-day equity prices and volumes | Trading days |
| Security master and corporate actions | NSE | Instrument reference data, splits, dividends and other corporate actions | As published |
| NAVAll | AMFI | Net asset values for all mutual fund schemes | Daily |
| Reference rates | FBIL | Rupee reference rates for major currencies | Business days |

All data is publicly available and used for research and educational purposes. It is not redistributed through this repository. Please review each publisher's terms of use before running the loaders.

## Evaluation

LineageHeal is evaluated on a benchmark of about 100 faults injected into NSE, AMFI and FBIL data from 2024 onwards, covering five fault classes: **schema drift, nulls, duplicates, unit changes and late data**. NSE's real July 2024 format change is held out as a natural test case. Results are compared against a rule-based baseline and a plain-LLM baseline that has no access to lineage.

| Metric | Target | Result |
|---|---|---|
| Root-cause accuracy | ≥ 70–80% | _pending_ |
| Median time from detection to pull request | < 5–10 min | _pending_ |
| Patches passing dbt tests without edits | ≥ 70% | _pending_ |

## Tech stack

| Layer | Tools |
|---|---|
| Ingestion | Python 3.12, httpx |
| Storage | Cloudflare R2 |
| Transformation and testing | dbt, DuckDB, MotherDuck |
| Orchestration | Dagster, GitHub Actions |
| Lineage | OpenLineage, sqlglot |
| Agents | LangGraph, LangChain |
| LLMs | Google Gemini (primary), Groq (fallback) |
| Retrieval | Postgres + pgvector (Neon), fastembed |
| Observability | LangSmith, structlog |
| Backend | FastAPI, SQLAlchemy, Alembic |
| Frontend | React, TypeScript, Vite |
| Tooling | uv, ruff, mypy, pytest, pre-commit, Docker |

Versions, alternatives considered and free-tier limits are documented in [`docs/techstack.md`](docs/techstack.md).

## Getting started

### Prerequisites

- Linux or macOS (developed on Ubuntu)
- Docker with Docker Compose
- [uv](https://docs.astral.sh/uv/)
- Node.js 22 or newer and pnpm (`corepack enable pnpm --install-directory ~/.local/bin`, or `npm install -g pnpm --prefix ~/.local`, when a global install needs `sudo`)
- Free-tier accounts: Cloudflare R2, MotherDuck, Neon, Google AI Studio (Gemini API), Groq, LangSmith, and a GitHub token for opening pull requests

### Setup

```bash
git clone https://github.com/SlingggShottt/lineage-heal.git
cd lineage-heal
cp .env.example .env      # add your credentials; a variable exported in the shell wins over .env
make setup                # Python and frontend dependencies, pre-commit hooks
make up                   # Postgres with pgvector (more services as they are built)
```

| Service | URL |
|---|---|
| Dashboard | http://localhost:5173 |
| API docs | http://localhost:8000/docs |
| Dagster UI | http://localhost:3000 |

### Common tasks

| Command | What it does |
|---|---|
| `make check` | Formatting, linting, type checks |
| `make test` | Python, dbt and frontend tests |
| `uv run lineageheal ingest amfi --date 2026-10-15` | Download one day of AMFI NAVs into the raw zone |
| `uv run lineageheal ingest nse --date 2026-10-15` | Download one day of the NSE UDiFF bhavcopy into the raw zone, and unzip a copy into the staged area dbt reads |
| `uv run lineageheal ingest nse --dataset security_master --date 2026-10-15` | Load another NSE dataset (`security_master` or `corporate_actions`; the default is `cm_bhavcopy`) |
| `uv run lineageheal ingest fbil --date 2026-11-20` | Download one day of FBIL's reference rates (USD, GBP, EUR and JPY against the rupee, the yen per 100). FBIL offers no file of its own, so the rates come from the RBI Reference Rate Archive, which republishes them (D-81). The download is an HTML table, stored unchanged and written as CSV into the staged area dbt reads. A bank holiday comes back as `no_data`. One request per date after one to read the form; if RBI refuses a request (HTTP 403 or 418) it is reported as blocked and not retried |
| `uv run lineageheal backfill amfi --start 2026-10-01` | Load a date range (from 2024-01-01). A re-run carries on where an interrupted one stopped and sends no request for days it already has; `--refresh` downloads them again (AMFI republishes corrected reports), `--skip-weekends` saves requests on the NSE feeds |
| `uv run lineageheal backfill fbil --start 2024-01-01 --skip-weekends` | Load FBIL's rates from the start of the window, about 755 requests and 40 minutes at the default spacing. It resumes like the others, and it stops at once, exit code 1, if RBI refuses a request, so a block is not made worse. Do not run it over and over: RBI says it may block an address |
| `uv run dbt build --project-dir dbt --profiles-dir dbt --target dev` | Build the warehouse layers from the raw zone and run their quality tests. Every feed needs at least one stored day, so on a fresh checkout ingest a day of each first (AMFI, the three NSE datasets and FBIL) |
| `make dagster` | Start the Dagster UI and daemon (http://localhost:3000). Pick a raw asset and a date partition to ingest it with the same loaders and ingestion log as `lineageheal ingest` (a date the source published nothing for is a success marked `no_data`), or materialise the dbt models, which run `dbt build` with every test as a check |
| `make api` | Start the HTTP API (http://localhost:8000, interactive docs at `/docs`). `/health` always answers; `/health/ready` needs `make up` and `lineageheal db upgrade`. Allowed browser origins come from `API_CORS_ORIGINS`. Dashboard sign-in needs the GitHub App's OAuth settings (`docs/repository_settings.md` §5): open `/auth/login`, then `/me` shows who you are |
| `make web` | Start the dashboard (http://localhost:5173). It calls the API under `/api`, which the dev server proxies to `localhost:8000`, so run `make api` as well. For sign-in through the dashboard set `API_PUBLIC_URL=http://localhost:5173/api` (`docs/repository_settings.md` §5) |
| `make web-types` | Regenerate `web/openapi.json` and the TypeScript types after the API changes; a test fails if they are stale |
| `make web-check` | The dashboard's lint, type check and tests |
| `uv run lineageheal dev inject-fault amfi --fault blank-nav --date 2026-10-16` | Store a damaged copy of an ingested report in the local raw zone, to rehearse a failure (refuses to run against R2) |
| `uv run lineageheal index` | Split the runbooks in `docs/runbooks/` by section, embed them with a local model (about 130 MB, downloaded once) and store them in Postgres for the agents to retrieve. Needs `DATABASE_URL` and `make up`; safe to run again: unchanged runbooks are skipped, edited ones replaced, deleted ones removed |
| `uv run lineageheal search "prices arrive in paise"` | Search the knowledge index as the Investigator does, by meaning and by words, with optional `--fault-class` and `--source` filters. Shows each hit's fused score and where each search ranked it. Needs `lineageheal index` to have run |
| `uv run lineageheal learn` | Add every incident an approver has decided to the knowledge index, with the decision and a rejection's reason, so later investigations can find it. `heal` does this before each run; this is for making a decision searchable sooner. Needs `DATABASE_URL` |
| `uv run lineageheal dev github-smoke` | Sign in as the LineageHeal GitHub App and read the base branch, to check `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY`, `GITHUB_APP_INSTALLATION_ID` and `GITHUB_REPOSITORY` (read only) |
| `uv run lineageheal dev seed-demo` | Store three sample incidents (a schema change with a published patch, a unit change with a rejected then a passing patch, a missing file with a suggestion) in the local database so the dashboard has something to show, with no model call. It refuses a database that is not on this machine, builds from your own compiled dbt manifest (`dbt compile` first), and `--reset` removes exactly what it stored |
| `uv run lineageheal dev llm-smoke` | Make one tiny call per provider and model tier, to check your `GEMINI_API_KEY` and `GROQ_API_KEY` and the configured model IDs (about four requests) |
| `uv run lineageheal db upgrade` | Create or update the Postgres tables (needs `DATABASE_URL` and `make up`) |
| `uv run lineageheal calendar fetch-nse` | Fetch NSE's official holiday list for the current year into the calendar seed (`dbt/seeds/seed_calendar_nse.csv`); run it each January |
| `uv run lineageheal calendar observe-nse --start 2024-01-01 --end 2025-12-31` | Record, from the raw zone, the weekdays NSE was closed and the weekends it traded, for years the official list no longer serves. Run a backfill over the range first |
| `uv run lineageheal calendar observe-fbil --start 2026-11-01 --end 2026-11-30` | Record FBIL's bank holidays into `dbt/seeds/seed_calendar_fbil.csv`: each weekday in the range with no stored file is asked for once more from the RBI archive and recorded as closed only if it still has no rate. Run a backfill over the range first. If RBI refuses a request, the days already confirmed are kept and the command stops with an error |
| `uv run python scripts/observe_nav_splits.py` | After a backfill and a `dbt build`, add the mutual fund unit splits seen in AMFI's history to `dbt/seeds/seed_amfi_nav_splits.csv`, which the NAV jump check excuses. Prints every other large move for a person to look at |
| `uv run python scripts/observe_price_splits.py` | After a backfill and a `dbt build`, add the ETF and SME unit splits seen in NSE's price history, which its corporate actions do not list, to `dbt/seeds/seed_nse_price_splits.csv`, which the price checks excuse. Prints every other large move for a person to look at |
| `uv run lineageheal log` | Show recent ingestion attempts, newest first (`--outcome failed`, `--limit 5`) |
| `uv run lineageheal detect RUN_ID` | Collect a run's signals (dbt's results plus unanswered download failures), group them by shared upstream cause in the lineage graph and open one incident per cause, with its affected models, gold tables, severity and fault class. A Gemini or Groq key lets a model refine the class; without one, rules decide. Needs `DATABASE_URL` and `make up`; safe to run again, and a cause that already has an open incident opens nothing new |
| `uv run lineageheal heal RUN_ID` | Index incidents approvers have decided (as `learn` does), do what `detect` does, then investigate each incident (search the lineage graph, read the raw files, warehouse and knowledge index) and propose a fix: a dbt patch built and tested in a sandbox on a copy of the warehouse, or for a cause outside dbt a drafted suggestion. Results are stored; nothing leaves your machine unless you add `--publish`, which opens the pull request or issue as the GitHub App (needs the `GITHUB_*` settings). Nothing is ever merged. `--incident ID` for just one incident |
| `uv run lineageheal signals RUN_ID` | Show the failure signals a pipeline run recorded: the failed checks with their model and column, and the models skipped because of them. The run id is in the Dagster UI |
| `make test-integration` | Run the tests that need the local Postgres |
| `make up` and `make down` | Start and stop the local Postgres (port 5433, localhost only) |
| `docker compose run --rm app ingest amfi --date 2026-10-15` | Run any `lineageheal` command in a container (the first run builds the image) |
| `make pipeline` | Run the ingestion and transformation pipeline |
| `make bench` | Run the fault-injection benchmark |

Ingestion writes to `.data/raw` by default. Set `RAW_ZONE_BACKEND=r2` and the four `R2_*` values in `.env` to write to Cloudflare R2 instead. AMFI publishes a day's NAVs in the evening, so ingest an earlier date if today's comes back as `no_data`.

## Project structure

```
lineage-heal/
├── src/lineageheal/   # Python package: ingestion, lineage, agents, API, benchmark
├── dbt/               # dbt project: bronze, silver and gold models
├── web/               # React dashboard
├── tests/             # Unit, integration and end-to-end tests
├── docs/              # Product, requirements and design documentation
├── paper/             # Research paper draft (IEEE LaTeX) and its review rounds
└── .github/workflows/ # CI, scheduled pipeline, healing and benchmark workflows
```

## Documentation

| Document | Purpose |
|---|---|
| [Context](docs/context.md) | Background, decisions, constraints and current status |
| [PRD](docs/PRD.md) | Product goals, users and scope |
| [SRS](docs/SRS.md) | Detailed software requirements |
| [Design & architecture](docs/design_architecture.md) | Components, data flow and agent design |
| [Tech stack](docs/techstack.md) | Tools, versions and rationale |
| [Style guide](docs/style_guide.md) | Code and documentation conventions |
| [Backlog](backlog.md) | Planned and completed work |

## How we use AI tools

LineageHeal uses AI in two distinct ways, and we want to be transparent about both.

**In the product:** LLMs (Gemini and Groq) power the Detector, Investigator and Fixer agents at runtime. This is the subject of the project and is evaluated against non-LLM baselines.

**In development:** we use Claude Code as a coding assistant. The architecture, scope and design decisions are ours. The documents in `docs/` and `CLAUDE.md` act as the specification we give the assistant: they were drafted with AI assistance from our synopsis and decisions, then reviewed and edited by us. Under the rules in `CLAUDE.md`, the assistant must ask before adding dependencies, writes tests alongside code, and never commits or pushes. Every change is reviewed, tested and committed by us.

## Roadmap

Planned and completed work is tracked in [`backlog.md`](backlog.md).

## Contributing

This is an academic project, but issues and suggestions are welcome. Contributions should follow the conventions in [`docs/style_guide.md`](docs/style_guide.md) and use [Conventional Commits](https://www.conventionalcommits.org/).

## License

Released under the [MIT License](LICENSE).

## Acknowledgements

Developed as a minor project for the Master of Computer Applications programme at RV College of Engineering, Bengaluru, under the guidance of Prof. Savita Sheelavant.

Market data is published by the National Stock Exchange of India (NSE), the Association of Mutual Funds in India (AMFI) and Financial Benchmarks India Pvt. Ltd. (FBIL). This project is not affiliated with or endorsed by any of them, and nothing here is investment advice.
