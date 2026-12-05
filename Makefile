# Makefile
# Short names for the commands in CLAUDE.md, so developers and CI run the same thing.
# Targets for Docker, dbt and the frontend are added by the tasks that introduce them.

.DEFAULT_GOAL := help
.PHONY: help setup up down dagster api web web-types web-check fmt lint typecheck test test-integration check clean

help: ## List available targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

setup: ## Install dependencies and git hooks
	uv sync --all-extras
	uv run pre-commit install --hook-type pre-commit --hook-type commit-msg

up: ## Start local services (Postgres with pgvector) and wait until healthy
	docker compose up -d --wait postgres

down: ## Stop local services (data stays in the pgdata volume)
	docker compose down

# DAGSTER_HOME holds the instance settings (dagster_home/dagster.yaml). Dagster is started from
# there because `dagster dev` copies a .env in its working folder over the shell's variables;
# that folder has none, so the settings read the repository's .env themselves and a variable
# exported in the shell wins, as it does on the command line (D-105).
dagster: ## Start the Dagster UI and daemon at http://localhost:3000
	cd dagster_home && DAGSTER_HOME=$(CURDIR)/dagster_home uv run dagster dev -m lineageheal.orchestration.definitions -d $(CURDIR)

api: ## Start the HTTP API at http://localhost:8000 (OpenAPI docs at /docs)
	uv run lineageheal api --reload

web: ## Start the dashboard at http://localhost:5173 (proxies /api to the API; run `make api` too)
	pnpm --dir web dev

web-types: ## Regenerate the dashboard's API schema and TypeScript types from the API
	uv run lineageheal dev openapi-schema > web/openapi.json
	pnpm --dir web generate

web-check: ## Run the dashboard's lint, type check and tests
	pnpm --dir web lint && pnpm --dir web typecheck && pnpm --dir web test

fmt: ## Format code
	uv run ruff format .

lint: ## Lint without changing files
	uv run ruff format --check .
	uv run ruff check .

typecheck: ## Static type check (strict)
	uv run mypy src

# The dbt scenarios exercise SQL, not our Python (that is covered by the tests next to it), and
# coverage tracing doubles their run time, so they run as a second step without it.
test: ## Run unit tests: Python with coverage, then the dbt scenarios
	uv run pytest --cov -m "unit and not dbt"
	uv run pytest -m "unit and dbt"

test-integration: ## Run tests that need the local Postgres (start it with make up first)
	uv run pytest -m integration

check: lint typecheck ## Formatting, linting and type checks

clean: ## Remove tool caches and build output
	rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov dist build
