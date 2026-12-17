# Tech Stack

> What LineageHeal is built with, why each tool was chosen, what we considered instead, and the free-tier limits we design around. Exact versions are pinned in `uv.lock` and `web/pnpm-lock.yaml`; this document records version lines and reasoning.
>
> **Last verified:** October 2026. Free tiers change often. Re-check the limits below before any large benchmark run.

## Selection principles

1. **Free to run end to end.** Every service has a permanent free tier, not a trial.
2. **Industry-standard.** Tools that data and AI engineering teams actually use, so the skills transfer.
3. **Typed and testable.** Static types in Python and TypeScript, and every layer testable locally.
4. **Local-first.** The whole system runs in Docker Compose on a laptop. Cloud services are swapped in through configuration.
5. **Boring plumbing, novel core.** Proven tools for ingestion, storage and UI, so the effort goes into lineage-aware healing.

## At a glance

| Layer | Choice | Version line |
|---|---|---|
| Language | Python | 3.12 |
| Packaging | uv | latest |
| Command-line interface | Typer | latest |
| Raw storage | Cloudflare R2 (S3-compatible) | — |
| Warehouse | DuckDB (local), MotherDuck (shared) | DuckDB 1.x |
| Transformation | dbt Core + dbt-duckdb | 1.x (latest supported by dbt-duckdb) |
| Data quality | dbt tests, plus project-defined generic tests and anomaly monitors | — |
| Orchestration | Dagster OSS + dagster-dbt | 1.x |
| Lineage | OpenLineage, sqlglot, NetworkX | latest |
| Agents | LangGraph + LangChain core | 1.x |
| LLMs | Gemini (primary), Groq (fallback), OpenRouter (optional third) | see [Models](#models) |
| Retrieval | Postgres + pgvector, fastembed | Postgres 17 |
| App database | SQLAlchemy, psycopg 3, Alembic | 2.x / 3.x / 1.x |
| API | FastAPI, Uvicorn, Pydantic v2 | latest |
| Frontend | React, TypeScript, Vite, Tailwind CSS | React 19, Node 24 LTS |
| Observability | LangSmith, structlog | — |
| CI/CD | GitHub Actions | — |
| Hosting | Render (API), Cloudflare Pages (web), Neon (Postgres) | — |
| Containers | Docker, Docker Compose | Compose v2+ |

## Python platform

| Tool | Purpose |
|---|---|
| **uv** | Dependency management, lockfile, virtual environments, Python version management |
| **uv_build** | Build backend for the `lineageheal` package; versioned in lockstep with uv |
| **ruff** | Linting and formatting (replaces black, isort and flake8) |
| **mypy** | Static type checking, strict mode on `src/` |
| **pytest**, pytest-cov, pytest-asyncio | Test runner, coverage, async tests |
| **respx** | Mocking httpx requests in tests |
| **pre-commit** | Runs ruff, mypy, sqlfluff, gitleaks and commit-message checks before each commit |
| **pydantic v2** + pydantic-settings | Data models, validation, typed configuration from environment variables |
| **structlog** | Structured JSON logging |
| **httpx** + **tenacity** | HTTP client with timeouts, and retries with backoff |
| **Typer** | The `lineageheal` command-line tool (`ingest`, `backfill`, `detect`, `heal`, `index`, `bench`), so GitHub Actions and developers run the same code path |

**Considered:** Poetry (slower; uv has become the default for new projects), black + isort + flake8 (ruff does all three faster), pyright (strong, but mypy is more common in data teams), argparse and Click for the CLI (argparse needs more boilerplate; Typer builds on Click and derives commands from type hints).

## Ingestion and raw storage

Loaders are plain Python modules using httpx. Each one downloads a feed for a trade date and writes the file, unchanged, to **Cloudflare R2** through its S3-compatible API using **boto3**.

A local-directory backend sits behind the same interface for tests and sandboxes. boto3 carries its own timeouts and retries (standard mode, five attempts), since it does not use httpx.

**Why R2:** S3-compatible, no egress fees (DuckDB and MotherDuck read the raw zone repeatedly), and a permanent free tier.

**Considered:** AWS S3 (egress charges, and its free tier expires after 12 months), Backblaze B2 (viable fallback if R2 sign-up is a problem).

## Warehouse and transformation

| Tool | Role |
|---|---|
| **DuckDB** (MIT, declared in `pyproject.toml`) | Local development, CI tests and the benchmark sandbox; the Investigator's data tools read it read-only. Declared directly because code imports it, though dbt-duckdb already brings it |
| **MotherDuck** | Shared, persistent warehouse for the live pipeline |
| **dbt Core** + **dbt-duckdb** | Bronze, silver and gold models; one project, with `dev`, `ci`, `bench` and `prod` targets |
| Project generic tests (`dbt/tests/generic/`) | `non_negative`, `positive`, `unique_combination`, and the monitors `volume_anomaly`, `distribution_anomaly` and `fresh_within` (LH-027). Written in the project instead of adding `dbt_utils` or `dbt_expectations`, because each is a few lines and needs no dependency |
| **sqlfluff** | SQL linting with the dbt templater |

DuckDB reads raw files directly from R2 using its R2 secret type, so no separate loading step is needed between storage and bronze.

**Why dbt 1.x and not dbt 2.0:** dbt 2.0 (Rust engine, built-in DuckDB adapter) was released in September 2026. Dagster's dbt integration, OpenLineage's dbt integration and sqlfluff's templater all target the Python engine, and LineageHeal depends on all three. We will revisit after the build.

**Considered:** BigQuery sandbox (vendor lock-in and sandbox restrictions), Snowflake (trial only), Postgres as the warehouse (row-oriented, not built for analytics).

## Orchestration

**Dagster OSS** with **dagster-dbt** models every loader output and dbt model as a software-defined asset, so the Dagster asset graph mirrors the lakehouse layers. Scheduled runs execute in **GitHub Actions**. Run history is persisted with **dagster-postgres**, so the local Dagster UI can browse scheduled runs.

| Package | Version | Licence | Purpose |
|---|---|---|---|
| `dagster` | 1.13 | Apache-2.0 | Assets, partitions, runs, the schedule daemon |
| `dagster-webserver` | 1.13 | Apache-2.0 | The UI |
| `dagster-dbt` | 0.29 | Apache-2.0 | dbt models as assets (LH-031). Needs `dbt-core>=1.7,<1.13` |
| `dagster-postgres` | — | Apache-2.0, needs `psycopg2-binary` (LGPL) | Not added yet: run history is kept in `dagster_home/` until the cloud accounts exist (D-23) |

Adding the three installed packages brought 74 packages in all (grpcio, protobuf, jinja2, rich and others), every one permissively licensed apart from three under MPL-2.0 (certifi, orjson, tqdm), a file-level licence that does not affect this project. The application image grew from 852 MB to 1.21 GB (measured; it still starts, loads the four assets and runs the CLI).

`dagster-dbt` requires `sqlglot[rs]`, and sqlglot's Rust add-on `sqlglotrs` is now deprecated in favour of `sqlglotc`. It works, and the test warning is silenced. The lineage builder (LH-039) imports sqlglot directly, so it is declared in `pyproject.toml` (MIT) rather than relied on through `dagster-dbt`; the Rust add-on is left as `dagster-dbt` installs it, since lineage on this project takes well under a second.

**Considered:** Airflow (heavier to run, task-centric rather than asset-centric), Prefect (capable, but its asset model is less mature for layered tables), Dagster+ (hosted; paid after a trial).

## Lineage

| Tool | Role |
|---|---|
| **OpenLineage** (Python client, `openlineage-dbt`) | Standard lineage events for loader runs and dbt runs |
| **sqlglot** (MIT, declared in `pyproject.toml`) | Parses compiled dbt SQL to derive column-level lineage. Considered: `sqllineage` (MIT), less accurate on DuckDB SQL |
| **NetworkX** (BSD-3-Clause, declared in `pyproject.toml`) | In-memory graph for upstream and downstream traversal. Considered: a hand-written BFS, which would mean maintaining shortest-path and ancestor logic ourselves. It ships no type hints, so mypy ignores its imports rather than adding a stubs package |

OpenLineage events are stored as JSONB in Postgres, and the column-level graph is rebuilt from events plus the dbt manifest.

**Considered:** Marquez (reference OpenLineage server, but needs an always-on service), dbt manifest alone (table-level only; column-level needs SQL parsing).

## Agents and LLMs

**LangGraph** (MIT, `langgraph` 1.x, added in LH-051; it brings `langchain-core` and `langsmith` as dependencies, and tracing stays off until LH-043) runs the Detector → Investigator → Fixer workflow as a stateful graph. **LangChain core** supplies the model interfaces. Agent outputs are validated as Pydantic models (structured output).

**langgraph-checkpoint-postgres** is not used (D-106). It was planned for a review pause: a run would stop at an interrupt and resume from a saved checkpoint after the decision. Everything a decision affects is already in Postgres, so a run instead ends when its pull requests are open and the next run learns the decision first. That avoids the package, its tables and a second Postgres driver, and a resume that would have needed the embedding model on the API host.

### Models

| Role | Model | Provider |
|---|---|---|
| Investigation and patch writing | Gemini 3.5 Flash | Google AI Studio (free tier) |
| Lightweight steps (classification, summaries) | Gemini 3.1 Flash-Lite | Google AI Studio (free tier) |
| Fallback when Gemini is rate-limited or down | `openai/gpt-oss-120b` | Groq (free tier). The order is `LLM_PROVIDER_ORDER`; timeouts, deadline and cooldown are `LLM_ATTEMPT_TIMEOUT_SECONDS`, `LLM_CALL_DEADLINE_SECONDS` and `LLM_COOLDOWN_SECONDS` (LH-114) |
| Third provider, for quota (optional) | `openai/gpt-oss-120b:free` | OpenRouter (free models). The same model as Groq's, so a call that reaches it is answered by the same model (D-117, LH-149). No package: the adapter reuses Groq's over `httpx`. Alternatives: Cerebras or Mistral's free tiers, which would need adapters of their own and serve different models |

Prompts are rendered with **Jinja2** (BSD-3-Clause, in a sandbox) and their front matter is read with **PyYAML** (MIT); both were already installed through other packages and are now declared directly. Alternatives: stdlib `string.Template` (no filters, no undefined-variable control) and a hand-written front-matter parser. PyYAML ships no type hints, so mypy ignores its import rather than adding a stubs package.

Model IDs live in configuration, never in code. All calls go through `lineageheal.llm`, which handles rate limiting, retries and fallback. The providers are called over plain `httpx` rather than their SDKs (D-41), so the layer adds no dependency; `LangChain core` is used by the agents, not by this layer.

**Considered:** CrewAI and AutoGen (less explicit control over state and branching), OpenAI and Anthropic APIs (no free tier), local models via Ollama (not available in CI runners), LangGraph checkpointers of any kind (D-106).

## Retrieval (RAG)

| Tool | Role |
|---|---|
| **Postgres + pgvector** (Neon) | Vector search over past incidents and runbooks |
| **Postgres full-text search** | Keyword search, combined with vector search using reciprocal rank fusion |
| **fastembed** with `BAAI/bge-small-en-v1.5` | Local 384-dimension embeddings, CPU-only, no API calls. The model is downloaded on first use (about 130 MB, as a quantised ONNX file) into `EMBEDDING_CACHE_DIR`; `EMBEDDING_MODEL` can name another 384-dimension model |
| **pgvector** (Python package) | The `vector` column type for SQLAlchemy; the extension itself comes with the Postgres image |

A cross-encoder reranker (also via fastembed) will be evaluated during the build and kept only if it measurably improves root-cause accuracy.

**Considered:** Pinecone and Qdrant Cloud (an extra service to manage, and idle limits on free clusters), Chroma (a separate store when Postgres already holds the data), Gemini embeddings (rate limits, and results could shift between model versions, hurting benchmark reproducibility).

## Application backend

| Tool | Role |
|---|---|
| **FastAPI** (MIT) + **Uvicorn** (BSD-3-Clause) | REST API with automatic OpenAPI schema, added in LH-058. Alternatives considered: Litestar and Flask (a smaller ecosystem for generated TypeScript clients); Hypercorn (less Render documentation). Tests use FastAPI's `TestClient`, which needs only `httpx` |
| **SQLAlchemy 2.0 style** + **psycopg 3** | Database access. Synchronous, for the CLI, loaders and the API alike: FastAPI runs plain `def` endpoints in a threadpool, so the repositories are shared unchanged (D-59) |
| **Alembic** | Schema migrations |
| **httpx** + **cryptography** (Apache-2.0 or BSD, already installed through `pyjwt[crypto]` and now declared directly) | GitHub sign-in through the GitHub App's user-authorisation flow, and Fernet encryption of the GitHub token kept with a session. Considered: Authlib (BSD-3-Clause), whose Starlette integration brings `itsdangerous` and a second session mechanism for what is two HTTP calls here (D-60) |
| **httpx** + **PyJWT** (`pyjwt[crypto]`) with a **GitHub App** | Branches, pull requests, issues and merges by the LineageHeal bot: PyJWT (MIT, with `cryptography`, Apache-2.0 or BSD) signs the App's RS256 token; the calls go over httpx with timeouts and retries |


**Considered for GitHub:** PyGithub (LGPL-3.0, hides the retry and mocking points the project requires, and depends on PyJWT itself), as the LLM layer chose plain httpx over provider SDKs (D-41).

## Frontend

| Tool | Role |
|---|---|
| **React 19** + **TypeScript** (strict) + **Vite** | Single-page dashboard (LH-062). TypeScript is held at 6.0 because typescript-eslint supports versions below 6.1, and ESLint at 9 because eslint-plugin-jsx-a11y (the accessibility rules, NFR-USAB-01) supports up to 9; Dependabot ignores those majors until the tools catch up |
| **Tailwind CSS** + **shadcn/ui** | Styling and accessible components (built on Radix) |
| **TanStack Query** | Server state, caching, polling |
| **React Router** 8 | Routing. The dev server and production host forward `/api/*` to the API with the prefix removed, so the dashboard and API share one origin and the session cookie stays `SameSite=Lax` (D-60, D-61) |
| **React Flow** (`@xyflow/react`, MIT) + **dagre** (`@dagrejs/dagre`, MIT) | The incident's lineage graph (LH-102): dagre lays the slice out left to right, React Flow draws it with pan, zoom buttons and keyboard-focusable nodes. The mouse wheel is left to scroll the page, and the graph chunk is loaded only when an incident opens (about 100 kB gzipped). React Flow's attribution link is kept. Alternatives considered: elkjs (heavier, EPL-2.0), hand-drawn SVG (no pan, zoom or keyboard handling) |
| **Side-by-side diff (own renderer)** | Patch review (LH-064). Monaco's diff editor needs the complete original and modified files, and the API holds only the unified diff the Fixer produced, so it is not used; a patch is at most 40 changed lines in a few files, so a small renderer for unified diffs (no dependency, tested) fits better than Monaco's several megabytes and worker setup (D-64) |
| **Recharts** | Benchmark and pipeline-health charts |
| **openapi-typescript** + **openapi-fetch** | API types and client generated from FastAPI's OpenAPI schema: `lineageheal dev openapi-schema` writes `web/openapi.json` and `make web-types` generates `src/api/schema.d.ts`; a Python test fails when the committed schema is stale. Both are committed |
| **Vitest**, **React Testing Library** | Unit and component tests; the API is faked by passing a `fetch` to the client. MSW is not added yet (only if a task needs network-level mocking) |
| **Playwright** | End-to-end tests |
| **ESLint** + **Prettier** | Linting and formatting |
| **pnpm** | Package management, pinned in `web/package.json`; install it without `sudo` with corepack or `npm install -g pnpm --prefix ~/.local` |

Shared UI components (button, badge, card, skeleton) are shadcn/ui source copied into `web/src/components/ui/`, with `class-variance-authority`, `clsx`, `tailwind-merge`, `lucide-react` and `@radix-ui/react-slot` as their only packages. React Flow, Monaco, Recharts and Playwright are added by the tasks that use them.

**Considered:** Next.js (server rendering isn't needed when FastAPI is the backend), Streamlit (faster to build, but a weaker frontend engineering signal).

## Observability

- **LangSmith** traces every agent run: prompts, tool calls, tokens, latency.
- **structlog** writes JSON logs from every component.
- **Run metrics** (incident outcome, root-cause correctness, timings) are stored in Postgres, because LangSmith's free plan keeps traces for only 14 days.

## CI/CD and infrastructure

| Workflow | Trigger | Does |
|---|---|---|
| `ci.yml` | Every pull request and push to `main` | Two jobs: Python lint, types and tests, with the dbt scenarios (which include a build of the whole project on fixtures through the `ci` target) inside `make test`; and a secret scan of the new commits. The frontend job is not built yet (LH-099) |
| `pipeline.yml` | Daily cron, manual | Ingest feeds, run dbt on MotherDuck |
| `heal.yml` | Pipeline failure, manual | Learn from decided incidents, then run the agent workflow on the run's incidents |
| `benchmark.yml` | Manual only | Fault-injection benchmark on local DuckDB |

Third-party actions are kept to a minimum and pinned to commit SHAs: `actions/checkout` and `astral-sh/setup-uv` (both MIT). The CI job installs the same uv version that created `uv.lock` and fails if the lockfile is out of date.

The secret scan runs the **gitleaks** command-line tool (MIT). The job downloads the release binary of one pinned version, the same as the pre-commit hook's, and checks its SHA-256 before running it. It reads each new commit, merge commits included, hides any value it finds (a public repository's logs are public), and fails if gitleaks logs an error, because gitleaks reports success when git itself fails. GitHub's secret scanning with push protection stays on; this adds a check on the pull request itself. Dependabot does not update a downloaded binary, so an upgrade changes the hook's `rev`, the job's version and its checksum together.

**Considered:** `gitleaks/gitleaks-action` (its licence has been commercial since v2).

Deployments: Render auto-deploys the API from `main`; Cloudflare Pages builds the dashboard from `main`. Dependabot keeps dependencies current (`.github/dependabot.yml`: weekly, grouped, with the Python base image and uv left to be bumped by hand). Branch protection and merge rules are described in `docs/repository_settings.md`.

### Licences of the database packages

| Package | Licence |
|---|---|
| SQLAlchemy | MIT |
| Alembic | MIT |
| psycopg 3 (with `psycopg-binary`) | LGPL-3.0 |
| pgvector (Python package) | MIT |
| fastembed | Apache-2.0 |

psycopg is the project's only copyleft dependency. The LGPL permits using it as a library from code under another licence, as here, without affecting that code's licence; modifying psycopg itself would carry LGPL obligations.

### Container images

Pinned to exact versions in `docker-compose.yml` and `docker/Dockerfile`, so every machine builds the same thing.

| Image | Used for | Licence |
|---|---|---|
| `pgvector/pgvector:0.8.7-pg17` | Postgres 17 with the pgvector extension, for application state and retrieval | PostgreSQL licence |
| `python:3.12.15-slim-bookworm` | Base of the application image | Python Software Foundation licence |
| `ghcr.io/astral-sh/uv:0.12.21` | Provides uv (copied into the build, not shipped as a service) | MIT or Apache-2.0 |

The application image runs as an unprivileged user, installs exactly what `uv.lock` says, and excludes `.env` and `.data` through `.dockerignore`. Postgres is published on `127.0.0.1:5433` only. Port 5433 avoids a clash with a Postgres already running on the host's 5432.

## Free-tier budget

| Service | Free allowance (Oct 2026) | Expected use | Guardrail |
|---|---|---|---|
| GitHub Actions | Unlimited minutes for public repos on standard runners; 2,000 min/month if private | Daily pipeline + CI | Keep the repo public; scheduled workflows pause after 60 days without repo activity |
| Cloudflare R2 | 10 GB storage plus monthly operation quotas | Under 2 GB of compressed raw files | Raw files stored compressed |
| MotherDuck (Lite) | 10 GB storage, 10 CU-hours/month, 3 users | Daily incremental runs | Benchmark runs on local DuckDB (D-11); usage checked weekly |
| Neon | 100 CU-hours and 0.5 GB per project; scales to zero after 5 min idle | Under 0.3 GB | Separate projects for production and benchmark; retention policy on lineage events |
| Gemini API | Flash and Flash-Lite free; per-project limits shown in AI Studio | Development + about 1,500–2,500 calls for the full benchmark | Client-side rate limiter; only public data is sent |
| Groq | Free with per-model limits (commonly 30 RPM / 1,000 RPD; `openai/gpt-oss-120b` allowed 8,000 tokens per minute, and a single larger request is refused with HTTP 413 (LH-126); the client paces calls to it by tokens per minute, `GROQ_TOKENS_PER_MINUTE` (LH-129)) | Fallback only | Same rate limiter |
| OpenRouter | Free models (IDs ending `:free`): 20 requests a minute per account, 50 a day, or 1,000 a day once $10 of credit has ever been bought; counted per UTC day | Optional, for the benchmark's quota | `OPENROUTER_REQUESTS_PER_MINUTE` (18) paces calls; no attribution headers are sent |
| LangSmith | 1 seat, 5,000 traces/month, 14-day retention | A few hundred traces per month | Each developer uses a personal account; tracing off in unit tests; metrics persisted to Postgres |
| Render | 512 MB web service, spins down after 15 min, ~1 min to wake | Demo API | Warm-up request before demos |
| Cloudflare Pages | Free static hosting with a monthly build quota | Dashboard | Build only from `main` |

## Accounts and credentials

One shared account per service holds production credentials, stored as GitHub Actions secrets. Locally, each developer copies `.env.example` to `.env`.

| Service | Environment variables |
|---|---|
| Cloudflare R2 | `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET` |
| MotherDuck | `MOTHERDUCK_TOKEN` |
| Neon | `DATABASE_URL` |
| Google AI Studio | `GEMINI_API_KEY` |
| Groq | `GROQ_API_KEY` |
| OpenRouter (optional) | `OPENROUTER_API_KEY` |
| LangSmith | `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT` |
| GitHub App (bot actions) | `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY`, `GITHUB_APP_INSTALLATION_ID` |
| GitHub App (dashboard sign-in) | `GITHUB_OAUTH_CLIENT_ID`, `GITHUB_OAUTH_CLIENT_SECRET`, `SESSION_SECRET`, `APPROVER_GITHUB_LOGINS` |

The GitHub App provides both the bot identity and user sign-in; the client ID and secret come from the App's settings page, so no separate OAuth App is needed.

Note: Cloudflare may ask for a payment method before enabling R2, even for free-tier usage. If that is a blocker, Backblaze B2 is the fallback, using the same S3 code path.

## Deliberately not used

| Tool | Why not |
|---|---|
| dbt 2.0 | Too new for the integrations we depend on (see above) |
| Marquez | Needs an always-on server; Postgres covers our lineage storage needs |
| Dagster+ | Paid after a trial |
| Supabase | Free projects pause after inactivity; Neon's scale-to-zero suits intermittent use better |
| Hosted vector databases | An extra service when pgvector already covers the need |
| Kafka or streaming tools | Feeds are daily batch files |
