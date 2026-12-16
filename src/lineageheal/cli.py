"""The `lineageheal` command-line tool.

GitHub Actions and developers run the same commands, so there is one code path for
ingestion. Results go to stdout; logs go to stderr (see `core.logging`).
"""

import enum
import json
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated

import typer

from lineageheal.agents.graph import HealDependencies, run_heal_report
from lineageheal.agents.tools.data_access import Warehouse
from lineageheal.agents.wiring import (
    REPO_ROOT,
    Detection,
    build_fixing,
    build_investigator,
    build_learner,
    detect_run,
)
from lineageheal.benchmark.cli import bench_app
from lineageheal.benchmark.faults import AMFI_FAULTS
from lineageheal.core.errors import (
    BenchmarkError,
    ConfigurationError,
    LineageHealError,
    SourceBlockedError,
)
from lineageheal.core.logging import configure_logging
from lineageheal.core.settings import get_settings
from lineageheal.core.signals import Signal
from lineageheal.ingestion import runner
from lineageheal.ingestion.amfi import AmfiNavLoader, report_filename
from lineageheal.ingestion.calendar import (
    BHAVCOPY_DATASET,
    DEFAULT_SEED,
    FBIL_DATASET,
    FBIL_SEED,
    FBIL_SOURCE,
    NSE_SOURCE,
    CalendarEntry,
    ObservationStoppedError,
    fetch_official_holidays,
    merge_entries,
    observe_fbil_closures,
    observe_nse_sessions,
    read_seed,
    write_seed,
)
from lineageheal.ingestion.http import PoliteFetcher
from lineageheal.ingestion.log import AttemptRecorder, attempt_from_injection, open_recorder
from lineageheal.ingestion.nse import NSE_BROWSER_HEADERS
from lineageheal.ingestion.object_stores import LocalObjectStore
from lineageheal.ingestion.raw_zone import RawZone, open_store
from lineageheal.ingestion.types import IngestionOutcome, IngestionResult, Loader
from lineageheal.llm.client import LLMClient
from lineageheal.llm.factory import build_client, build_endpoints
from lineageheal.llm.types import LLMError, LLMRequest, ModelTier
from lineageheal.orchestration.run_artifacts import load_run_summary
from lineageheal.rag.embeddings import build_embedder
from lineageheal.rag.indexer import LIVE_NAMESPACE, RunbookIndexer
from lineageheal.rag.retriever import Retriever
from lineageheal.store.database import create_db_engine
from lineageheal.store.incidents import IncidentRepository
from lineageheal.store.ingestion_log import IngestionAttempt, IngestionLogRepository
from lineageheal.store.investigations import InvestigationRepository
from lineageheal.store.knowledge import KnowledgeRepository
from lineageheal.store.migrate import current_revision, head_revision, upgrade_database
from lineageheal.vcs.factory import build_github_client

# India has no daylight saving, so a fixed offset is exact and avoids needing tzdata.
IST = timezone(timedelta(hours=5, minutes=30), "IST")
DATE_FORMAT = "%Y-%m-%d"

app = typer.Typer(no_args_is_help=True, add_completion=False)
dev_app = typer.Typer(
    no_args_is_help=True, help="Developer tools that only ever touch a local sandbox, never R2."
)
app.add_typer(dev_app, name="dev")
db_app = typer.Typer(no_args_is_help=True, help="The application database (Postgres).")
app.add_typer(db_app, name="db")
calendar_app = typer.Typer(
    no_args_is_help=True,
    help="The NSE and FBIL calendar seeds: the days a file is expected, so a holiday is not a"
    " missing file.",
)
app.add_typer(calendar_app, name="calendar")
app.add_typer(bench_app, name="bench")


class Source(enum.StrEnum):
    """Feeds that can be ingested from the command line."""

    AMFI = "amfi"
    FBIL = "fbil"
    NSE = "nse"


# The datasets each source offers; the first is the default.
EARLIEST_BACKFILL = runner.EARLIEST_BACKFILL

DATASETS: dict[Source, tuple[str, ...]] = {
    Source(source): datasets for source, datasets in runner.DATASETS.items()
}

SourceArgument = Annotated[Source, typer.Argument(help="Data feed: amfi, nse or fbil.")]
DatasetOption = Annotated[
    str | None,
    typer.Option(
        "--dataset",
        help="Dataset to load. NSE: cm_bhavcopy (default), security_master or corporate_actions.",
    ),
]


def _resolve_dataset(source: Source, dataset: str | None) -> str:
    """Return the requested dataset, defaulting to the source's first, or reject an unknown one."""
    choices = DATASETS[source]
    if dataset is None:
        return choices[0]
    if dataset not in choices:
        raise typer.BadParameter(f"{source.value} datasets are: {', '.join(choices)}")
    return dataset


def today_ist(now: datetime | None = None) -> date:
    """Return the current calendar date in Asia/Kolkata, the project's trade-date zone."""
    return (now or datetime.now(tz=IST)).astimezone(IST).date()


@app.callback()
def main() -> None:
    """Self-healing lakehouse pipelines for Indian financial market data."""
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)


@contextmanager
def _open_loader(source: Source, dataset: str) -> Iterator[Loader]:
    """Build the loader for a source's dataset on the configured raw zone, closing it afterwards."""
    with runner.open_loader(get_settings(), source.value, dataset) as loader:
        yield loader


@contextmanager
def _open_recorder() -> Iterator[AttemptRecorder]:
    """Open the ingestion log if a database is configured, closing it afterwards."""
    recorder = open_recorder(get_settings())
    try:
        yield recorder
    finally:
        recorder.close()


def _load_and_record(loader: Loader, recorder: AttemptRecorder, day: date) -> IngestionResult:
    """Run one ingestion and log the attempt, whether it succeeds or fails."""
    return runner.load_and_record(loader, recorder, day)


@contextmanager
def _exit_on_project_errors() -> Iterator[None]:
    """Turn a project error into a one-line message and exit code 1 instead of a traceback."""
    try:
        yield
    except LineageHealError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


def _describe(result: IngestionResult) -> str:
    line = f"{result.trade_date} {result.source}/{result.dataset} {result.outcome.value}"
    if result.stored is not None:
        line += f" {result.stored.size_bytes} bytes {result.stored.key}"
    return line


@app.command()
def ingest(
    source: SourceArgument,
    dataset: DatasetOption = None,
    trade_date: Annotated[
        datetime | None,
        typer.Option(
            "--date",
            formats=[DATE_FORMAT],
            help="Trade date as YYYY-MM-DD in Asia/Kolkata. Defaults to today.",
        ),
    ] = None,
) -> None:
    """Download one day of a feed and store it unchanged in the raw zone."""
    chosen = _resolve_dataset(source, dataset)
    day = trade_date.date() if trade_date else today_ist()
    with (
        _exit_on_project_errors(),
        _open_recorder() as recorder,
        _open_loader(source, chosen) as loader,
    ):
        typer.echo(_describe(_load_and_record(loader, recorder, day)))


@app.command()
def backfill(
    source: SourceArgument,
    start: Annotated[
        datetime,
        typer.Option(
            "--start",
            formats=[DATE_FORMAT],
            help="First trade date, YYYY-MM-DD. Not before 2024-01-01.",
        ),
    ],
    end: Annotated[
        datetime | None,
        typer.Option(
            "--end", formats=[DATE_FORMAT], help="Last trade date, YYYY-MM-DD. Defaults to today."
        ),
    ] = None,
    dataset: DatasetOption = None,
    refresh: Annotated[
        bool,
        typer.Option(
            "--refresh",
            help="Download days that are already stored too, to pick up a republished file.",
        ),
    ] = False,
    skip_weekends: Annotated[
        bool,
        typer.Option(
            "--skip-weekends",
            help=(
                "Do not ask for Saturdays and Sundays. Saves requests for NSE and FBIL, which "
                "publish nothing then, but would miss a special weekend session and AMFI's "
                "weekend reports."
            ),
        ),
    ] = False,
) -> None:
    """Ingest every day in a range. Safe to re-run: days already stored are not asked for again.

    A re-run therefore carries on where an interrupted one stopped and sends the source no
    request for a day it already has; pass --refresh to download them again anyway (AMFI
    republishes corrected reports). A day that fails is reported and skipped so the rest
    still load; the exit code is 1 if any day failed. A source that refuses a request
    outright (a block) stops the run instead, because more requests would only add to it.
    """
    chosen = _resolve_dataset(source, dataset)
    first = start.date()
    last = end.date() if end else today_ist()
    if first < EARLIEST_BACKFILL:
        raise typer.BadParameter(f"--start must be {EARLIEST_BACKFILL} or later")
    if last < first:
        raise typer.BadParameter("--end must not be before --start")

    outcomes: Counter[IngestionOutcome] = Counter()
    failed: list[date] = []
    already_stored = weekend_days = 0
    blocked = False
    with (
        _exit_on_project_errors(),
        _open_recorder() as recorder,
        _open_loader(source, chosen) as loader,
    ):
        zone = RawZone(open_store(get_settings()))
        for offset in range((last - first).days + 1):
            day = first + timedelta(days=offset)
            if skip_weekends and day.weekday() >= 5:
                weekend_days += 1
                continue
            if not refresh and zone.stored_keys(
                source=source.value, dataset=chosen, trade_date=day
            ):
                already_stored += 1
                continue
            try:
                result = _load_and_record(loader, recorder, day)
            except SourceBlockedError as exc:
                failed.append(day)
                blocked = True
                typer.echo(f"{day} {source.value}/{chosen} blocked: {exc}", err=True)
                break
            except LineageHealError as exc:
                failed.append(day)
                typer.echo(f"{day} {source.value}/{chosen} failed: {exc}", err=True)
                continue
            outcomes[result.outcome] += 1
            typer.echo(_describe(result))

    parts = [f"{outcomes[o]} {o.value}" for o in IngestionOutcome]
    if already_stored:
        parts.append(f"{already_stored} already stored")
    if weekend_days:
        parts.append(f"{weekend_days} weekend days skipped")
    parts.append(f"{len(failed)} failed")
    if blocked:
        parts.append("stopped early: the source refused a request")
    typer.echo(f"backfill {source.value}/{chosen} {first}..{last}: {', '.join(parts)}")
    if failed:
        raise typer.Exit(code=1)


@dev_app.command("inject-fault")
def inject_fault(
    source: SourceArgument,
    fault: Annotated[
        str, typer.Option("--fault", help=f"Fault to inject: {', '.join(AMFI_FAULTS)}.")
    ],
    trade_date: Annotated[
        datetime,
        typer.Option(
            "--date",
            formats=[DATE_FORMAT],
            help="Trade date of the stored report to damage, YYYY-MM-DD.",
        ),
    ],
) -> None:
    """Store a damaged copy of an ingested report as a new version, to rehearse a failure.

    The copy is made from the earliest stored version of that day, so repeated
    injections do not stack on each other. Only the local raw zone is written; the
    command refuses to run when RAW_ZONE_BACKEND is r2.
    """
    if source is not Source.AMFI:
        raise typer.BadParameter("fault injectors exist for amfi only")
    if fault not in AMFI_FAULTS:
        raise typer.BadParameter(f"unknown fault, choose one of: {', '.join(AMFI_FAULTS)}")

    day = trade_date.date()
    spec = AMFI_FAULTS[fault]
    with _exit_on_project_errors(), _open_recorder() as recorder:
        started_at = datetime.now(UTC)
        settings = get_settings()
        if settings.raw_zone_backend != "local":
            raise ConfigurationError(
                "Refusing to inject faults into the R2 raw zone; use RAW_ZONE_BACKEND=local"
            )
        store = LocalObjectStore(settings.raw_zone_dir)
        folder = f"raw/source={AmfiNavLoader.source}/dataset={AmfiNavLoader.dataset}"
        keys = store.list_folder(f"{folder}/trade_date={day.isoformat()}")
        if not keys:
            raise BenchmarkError(
                f"No report is stored for {day}; run: lineageheal ingest amfi --date {day}"
            )

        zone = RawZone(store)
        stored = zone.put_if_absent(
            source=AmfiNavLoader.source,
            dataset=AmfiNavLoader.dataset,
            trade_date=day,
            filename=report_filename(day),
            content=spec.apply(zone.read(keys[0])),
        )
        recorder.record(
            attempt_from_injection(
                source=AmfiNavLoader.source,
                dataset=AmfiNavLoader.dataset,
                trade_date=day,
                stored=stored,
                started_at=started_at,
                finished_at=datetime.now(UTC),
            )
        )
        verb = "injected" if stored.created else "already injected"
        typer.echo(f"{verb} {fault} ({spec.fault_class}) into amfi/navall {day}: {stored.key}")


@dev_app.command("llm-smoke")
def llm_smoke() -> None:
    """Make one tiny call per configured provider and tier, to check keys and model IDs.

    Providers are called directly rather than through the client, so a working fallback cannot
    hide a broken primary. Needs at least one of GEMINI_API_KEY, GROQ_API_KEY and
    OPENROUTER_API_KEY; uses a handful of requests.
    """
    # The cap is generous because Gemini counts its thinking tokens against it: a small cap can be
    # spent before any answer text is written.
    request = LLMRequest(prompt="Reply with the single word: ok", max_output_tokens=1024)
    failures = 0
    with _exit_on_project_errors():
        endpoints = build_endpoints(get_settings())
        for endpoint in endpoints:
            for tier in ModelTier:
                try:
                    answer = endpoint.provider.complete(replace(request, tier=tier))
                except LLMError as error:
                    failures += 1
                    typer.echo(f"FAIL {endpoint.provider.name}/{tier.value}: {error}")
                    continue
                typer.echo(
                    f"ok   {answer.provider}/{tier.value} model={answer.model} "
                    f"tokens={answer.input_tokens}+{answer.output_tokens} "
                    f"{answer.latency_seconds:.1f}s"
                )
    if failures:
        raise typer.Exit(code=1)


@dev_app.command("github-smoke")
def github_smoke() -> None:
    """Check the GitHub App's settings by reading the base branch as the App.

    Reads only: it signs in as the App, exchanges for an installation token and looks up the
    base branch's commit. Needs the GITHUB_APP_* variables and GITHUB_REPOSITORY in .env.
    """
    with _exit_on_project_errors():
        settings = get_settings()
        client = build_github_client(settings)
        sha = client.base_branch_sha()
        typer.echo(
            f"ok   {settings.github_repository} {settings.github_base_branch} is at {sha[:10]}"
        )


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Create or update the application database's tables (reads DATABASE_URL)."""
    with _exit_on_project_errors():
        url = get_settings().require_database_url()
        upgrade_database(url)
        typer.echo(f"database is at revision {current_revision(url)}")


@db_app.command("status")
def db_status() -> None:
    """Show which migration the database is at and whether it is up to date."""
    with _exit_on_project_errors():
        url = get_settings().require_database_url()
        current, head = current_revision(url), head_revision()
        if current is None:
            typer.echo(f"no migrations applied; run `lineageheal db upgrade` (latest is {head})")
        elif current == head:
            typer.echo(f"database is at revision {current}, which is up to date")
        else:
            typer.echo(
                f"database is at revision {current}, behind {head}; run `lineageheal db upgrade`"
            )


def _describe_attempt(attempt: IngestionAttempt) -> str:
    when = attempt.finished_at.strftime("%Y-%m-%d %H:%M:%S")
    head = (
        f"{attempt.id:>5}  {when}Z  {attempt.source}/{attempt.dataset}  "
        f"{attempt.trade_date}  {attempt.outcome:<9}"
    )
    if attempt.outcome in ("stored", "unchanged"):
        return f"{head} {attempt.size_bytes} bytes {attempt.object_key}"
    if attempt.outcome == "failed":
        return f"{head} {attempt.error}"
    return f"{head} http {attempt.http_status}"


@app.command("log")
def show_log(
    limit: Annotated[int, typer.Option("--limit", min=1, help="How many attempts to show.")] = 20,
    source: Annotated[str | None, typer.Option("--source", help="Only this source.")] = None,
    dataset: Annotated[str | None, typer.Option("--dataset", help="Only this dataset.")] = None,
    outcome: Annotated[
        str | None,
        typer.Option("--outcome", help="Only this outcome: stored, unchanged, no_data or failed."),
    ] = None,
) -> None:
    """Show recent ingestion attempts, newest first (reads DATABASE_URL)."""
    with _exit_on_project_errors():
        engine = create_db_engine(get_settings().require_database_url())
        try:
            attempts = IngestionLogRepository(engine).recent(
                limit=limit, source=source, dataset=dataset, outcome=outcome
            )
        finally:
            engine.dispose()
    if not attempts:
        typer.echo("no ingestion attempts recorded")
    for attempt in attempts:
        typer.echo(_describe_attempt(attempt))


@app.command("signals")
def show_signals(
    run_id: Annotated[str, typer.Argument(help="The pipeline run, as shown in the Dagster UI.")],
) -> None:
    """Show the failure signals a pipeline run recorded (reads the raw zone's runs/ folder)."""
    with _exit_on_project_errors():
        summary = load_run_summary(open_store(get_settings()), run_id)
    counts = ", ".join(f"{count} {status}" for status, count in sorted(summary.counts.items()))
    typer.echo(f"run {summary.run_id}: {counts or 'dbt wrote no results'}")
    if summary.skipped_models:
        typer.echo(f"skipped because of an upstream failure: {', '.join(summary.skipped_models)}")
    _echo_signals(summary.signals)


def _echo_signals(signals: Sequence[Signal]) -> None:
    if not signals:
        typer.echo("no failure signals")
    for signal in signals:
        where = ".".join(part for part in (signal.model, signal.column) if part)
        found = f" ({signal.failures} rows)" if signal.failures else ""
        message = signal.message.splitlines()[0] if signal.message else ""
        typer.echo(
            f"{signal.severity.value:5s} {signal.kind.value} {signal.check_type} "
            f"{where or signal.name}{found}: {message}"
        )


@app.command("detect")
def detect(
    run_id: Annotated[str, typer.Argument(help="The pipeline run, as shown in the Dagster UI.")],
) -> None:
    """Collect a run's signals and open an incident for each shared cause.

    Reads the run's summary and manifest from the raw zone, records them in the application
    database (DATABASE_URL, `make up`), adds the failed downloads from the ingestion log, groups
    the signals by their shared upstream cause in the lineage graph, and opens or updates one
    incident per group. Safe to run again: nothing is added twice. With a Gemini or Groq key set,
    a model refines each new incident's fault class; without one, rules decide.
    """
    with _exit_on_project_errors():
        settings = get_settings()
        store = open_store(settings)
        engine = create_db_engine(settings.require_database_url())
        try:
            try:
                client: LLMClient | None = build_client(settings)
            except ConfigurationError:
                client = None
            detection = detect_run(
                engine, store, run_id, client, warehouse=Warehouse(settings.warehouse_path)
            )
        finally:
            engine.dispose()
    if client is None:
        typer.echo("no LLM key set: fault classes come from rules only")
    signals, detected = detection.signals, detection.detected
    typer.echo(f"run {run_id}: {len(signals)} signals, {len(detected)} incidents")
    for item in detected:
        incident = item.incident
        typer.echo(
            f"incident {incident.id} {item.outcome.value}: {incident.severity} "
            f"{incident.fault_class} ({incident.confidence or 0:.2f}, {incident.classified_by}) "
            f"root {incident.root_node or 'unknown'}"
        )
        typer.echo(f"  {incident.summary}")
        gold = incident.affected.get("gold_tables") or []
        if gold:
            typer.echo(f"  reaches: {', '.join(gold)}")
    if not signals:
        typer.echo("no failure signals")


@app.command("heal")
def heal(
    run_id: Annotated[str, typer.Argument(help="The pipeline run, as shown in the Dagster UI.")],
    incident: Annotated[
        int | None, typer.Option(help="Handle only this incident, if the run has it.")
    ] = None,
    publish: Annotated[
        bool,
        typer.Option(
            "--publish",
            help="Open the pull request or issue on GitHub as the App. Without it, nothing "
            "leaves this machine: fixes are verified and stored only.",
        ),
    ] = False,
) -> None:
    """Detect a run's incidents, find each root cause and propose a verified fix.

    Does what `detect` does, then for every incident searches the lineage graph, reads the data
    and the knowledge index, and saves the evidence and conclusion. A root cause in dbt then gets
    a patch, built and tested in a sandbox on a copy of the warehouse; one outside dbt gets a
    drafted suggestion. It calls a real model (a Gemini or Groq key in `.env`), a handful of
    free-tier requests per incident. With `--publish` a verified patch becomes a pull request
    and a suggestion a GitHub issue (needs the GITHUB_* settings); nothing is ever merged.
    Incidents already fixed or decided are left alone. Before any of this, incidents an approver
    has decided are added to the knowledge index, as `lineageheal learn` does.
    """
    with _exit_on_project_errors():
        settings = get_settings()
        if publish:
            build_github_client(
                settings
            )  # fail on a missing GITHUB_* setting before any model call
        store = open_store(settings)
        client = build_client(settings)
        engine = create_db_engine(settings.require_database_url())
        embedder = build_embedder(settings)  # loads its model only when something is embedded
        try:
            holder: list[Detection] = []

            def detect_step() -> list[int]:
                holder.append(
                    detect_run(
                        engine,
                        store,
                        run_id,
                        client,
                        warehouse=Warehouse(settings.warehouse_path),
                    )
                )
                return [item.incident.id for item in holder[0].detected]

            deps = HealDependencies(
                detect=detect_step,
                incidents=IncidentRepository(engine),
                investigations=InvestigationRepository(engine),
                make_investigator=lambda: build_investigator(
                    settings, engine, store, holder[0], client, embedder=embedder
                ),
                now=lambda: datetime.now(UTC),
                make_fixing=lambda: build_fixing(
                    settings, engine, holder[0], client, publish=publish
                ),
                learn=build_learner(engine, embedder).learn,
            )
            report = run_heal_report(deps, run_id, only_incident=incident)
        finally:
            engine.dispose()
    if report.learned is not None and report.learned.changed:
        typer.echo(f"learned from {report.learned.changed} decided incidents")
    outcomes = report.outcomes
    if not outcomes:
        typer.echo("no incidents to investigate")
    for outcome in outcomes:
        typer.echo(f"incident {outcome.incident_id} {outcome.kind.value}")
        if outcome.root_cause_node:
            confidence = f" ({outcome.confidence:.2f})" if outcome.confidence is not None else ""
            typer.echo(f"  root cause: {outcome.root_cause_node}{confidence}")
        if outcome.fault_class:
            where = f", fix in {outcome.fix_location}" if outcome.fix_location else ""
            typer.echo(f"  fault class: {outcome.fault_class}{where}")
        if outcome.detail:
            typer.echo(f"  {outcome.detail}")
        if outcome.llm_calls:
            typer.echo(f"  {outcome.evidence_count} findings, {outcome.llm_calls} model calls")
    for fix in report.fixes:
        typer.echo(f"incident {fix.incident_id} fix: {fix.kind.value}")
        if fix.detail:
            typer.echo(f"  {fix.detail}")
        if fix.pull_request_url:
            typer.echo(f"  pull request: {fix.pull_request_url}")
        if fix.issue_url:
            typer.echo(f"  issue: {fix.issue_url}")


@dev_app.command("seed-demo")
def seed_demo(
    manifest: Annotated[
        Path | None,
        typer.Option(help="A compiled dbt manifest; dbt/target/manifest.json by default."),
    ] = None,
    repository: Annotated[
        str | None,
        typer.Option(help="owner/name for the pull request and issue links; GITHUB_REPOSITORY."),
    ] = None,
    first_number: Annotated[
        int, typer.Option(min=1, help="The pull request or issue number of the first incident.")
    ] = 101,
    reset: Annotated[
        bool, typer.Option("--reset", help="Remove the seeded incidents instead of adding them.")
    ] = False,
) -> None:
    """Store three sample incidents so the dashboard has something to show, with no model call.

    Writes only to a database on this machine. Safe to run twice; `--reset` removes exactly what
    this command stored and never touches real incidents.
    """
    from lineageheal.demo import seed as demo_seed
    from lineageheal.lineage.builder import build_lineage

    with _exit_on_project_errors():
        settings = get_settings()
        url = settings.require_database_url()
        demo_seed.require_local_database(url)
        engine = create_db_engine(url)
        if reset:
            incidents, runs = demo_seed.reset(engine)
            typer.echo(f"removed {incidents} seeded incident(s) and {runs} run(s)")
            return
        path = manifest or REPO_ROOT / "dbt" / "target" / "manifest.json"
        if not path.is_file():
            raise ConfigurationError(f"No manifest at {path}; run `dbt compile` first or pass one")
        compiled = json.loads(path.read_text(encoding="utf-8"))
        demo_seed.require_compiled(compiled)
        slug = repository or settings.github_repository
        if slug is None:
            raise ConfigurationError(
                "Set GITHUB_REPOSITORY in .env or pass --repository owner/name"
            )
        result = demo_seed.seed(
            engine,
            graph=build_lineage(compiled),
            manifest=compiled,
            repo_root=REPO_ROOT,
            repository=slug,
            now=datetime.now(UTC),
            first_number=first_number,
        )
    for key, incident_id in result.seeded:
        typer.echo(f"seeded {key} as incident {incident_id}")
    for key in result.skipped:
        typer.echo(f"{key} is already stored")


@dev_app.command("openapi-schema")
def openapi_schema() -> None:
    """Print the API's OpenAPI schema; `make web-types` saves it for the dashboard's client."""
    from lineageheal.api.app import openapi_document

    typer.echo(openapi_document(), nl=False)


@app.command("api")
def serve_api(
    host: Annotated[
        str | None, typer.Option(help="Interface to listen on; API_HOST by default.")
    ] = None,
    port: Annotated[
        int | None, typer.Option(help="Port to listen on; API_PORT by default.")
    ] = None,
    reload: Annotated[bool, typer.Option(help="Restart on code changes (development).")] = False,
) -> None:
    """Serve the HTTP API for the dashboard."""
    import uvicorn  # imported here so the other commands do not pay for the web stack

    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    uvicorn.run(
        "lineageheal.api.app:create_app",
        factory=True,
        host=host or settings.api_host,
        port=port or settings.api_port,
        reload=reload,
    )


@app.command("index")
def index_knowledge(
    runbooks_dir: Annotated[
        Path, typer.Option("--runbooks", help="Folder of runbooks to index.")
    ] = Path("docs/runbooks"),
    namespace: Annotated[
        str, typer.Option(help="Which index to write; benchmark runs use their own.")
    ] = LIVE_NAMESPACE,
) -> None:
    """Index the runbooks so the agents can retrieve them.

    Splits each runbook by section, embeds the sections with a local model (downloaded on first
    use into EMBEDDING_CACHE_DIR, about 130 MB) and stores them in the application database
    (DATABASE_URL, `make up`). Safe to run again: unchanged runbooks are skipped, edited ones
    replaced and deleted ones removed.
    """
    with _exit_on_project_errors():
        settings = get_settings()
        engine = create_db_engine(settings.require_database_url())
        try:
            repository = KnowledgeRepository(engine)
            report = RunbookIndexer(repository, build_embedder(settings)).index(
                runbooks_dir, namespace=namespace
            )
            documents, chunks = repository.counts(namespace)
        finally:
            engine.dispose()
    for slug, outcome in report.outcomes.items():
        typer.echo(f"{outcome.value:9} {slug}")
    for slug in report.removed:
        typer.echo(f"removed   {slug}")
    typer.echo(f"{namespace}: {documents} documents, {chunks} chunks")


@app.command("learn")
def learn() -> None:
    """Add every incident an approver has decided to the knowledge index (FR-REV-04).

    `heal` does this before each run, so this command is only needed to make a decision
    searchable sooner, by `lineageheal search` say. An approval is indexed with its diagnosis,
    a rejection with its reason too; the dashboard's sample incidents are left out. Safe to run
    again: an incident already indexed as it stands is skipped before anything is embedded.
    Needs DATABASE_URL.
    """
    with _exit_on_project_errors():
        settings = get_settings()
        engine = create_db_engine(settings.require_database_url())
        try:
            report = build_learner(engine, build_embedder(settings)).learn()
        finally:
            engine.dispose()
    for slug, outcome in report.outcomes.items():
        typer.echo(f"{outcome.value:9} {slug}")
    for slug, reason in report.skipped.items():
        typer.echo(f"skipped   {slug}: {reason}")
    if not report.outcomes and not report.skipped:
        typer.echo("no decided incidents")


@app.command("search")
def search_knowledge(
    query: Annotated[str, typer.Argument(help="A description of the failure, in plain words.")],
    fault_class: Annotated[
        str | None, typer.Option(help="Only documents about this fault class, e.g. nulls.")
    ] = None,
    source: Annotated[
        str | None, typer.Option(help="Only `runbook` or `incident` documents.")
    ] = None,
    limit: Annotated[int, typer.Option(min=1, max=20, help="The most hits to show.")] = 5,
    namespace: Annotated[str, typer.Option(help="Which index to search.")] = LIVE_NAMESPACE,
) -> None:
    """Search the knowledge index the way the Investigator does: by meaning and by words.

    Each hit shows its fused score and where each search ranked it, which helps when deciding
    whether a runbook is findable. Needs `lineageheal index` to have run.
    """
    with _exit_on_project_errors():
        settings = get_settings()
        engine = create_db_engine(settings.require_database_url())
        try:
            hits = Retriever(
                KnowledgeRepository(engine), build_embedder(settings), namespace=namespace
            ).search(query, fault_class=fault_class, source=source, limit=limit)
        finally:
            engine.dispose()
    if not hits:
        typer.echo("no matches")
    for hit in hits:
        chunk = hit.chunk
        typer.echo(
            f"{hit.score:.4f}  {chunk.source}/{chunk.slug} · {chunk.heading} "
            f"[{chunk.fault_class}]  vector #{hit.vector_rank or '-'}, "
            f"words #{hit.keyword_rank or '-'}"
        )


# --- the NSE and FBIL calendar seeds -------------------------------------------------------

SeedOption = Annotated[
    Path,
    typer.Option("--seed", help="The calendar seed to read and update.", show_default=False),
]


def _merge_into_seed(seed: Path, incoming: list[CalendarEntry]) -> None:
    """Merge entries into the seed, print what changed, and exit 1 if any disagreed."""
    merged = merge_entries(read_seed(seed), incoming)
    if merged.added or merged.updated:
        write_seed(seed, merged.entries)
    typer.echo(
        f"{seed.name}: {merged.added} added, {merged.updated} updated, "
        f"{len(merged.conflicts)} conflicts, {len(merged.entries)} entries"
    )
    for conflict in merged.conflicts:
        typer.echo(f"conflict: {conflict}", err=True)
    if merged.conflicts:
        raise typer.Exit(code=1)


@calendar_app.command("fetch-nse")
def calendar_fetch_nse(seed: SeedOption = DEFAULT_SEED) -> None:
    """Fetch NSE's official holiday list (the current year only) and merge it into the seed."""
    settings = get_settings()
    with _exit_on_project_errors():
        with PoliteFetcher.create(
            min_interval_seconds=settings.ingest_min_interval_seconds, headers=NSE_BROWSER_HEADERS
        ) as fetcher:
            official = fetch_official_holidays(fetcher, recorded_on=today_ist())
        _merge_into_seed(seed, official)


@calendar_app.command("observe-nse")
def calendar_observe_nse(
    start: Annotated[datetime, typer.Option("--start", formats=[DATE_FORMAT])],
    end: Annotated[datetime, typer.Option("--end", formats=[DATE_FORMAT])],
    seed: SeedOption = DEFAULT_SEED,
) -> None:
    """Record, from the raw zone, the weekdays NSE was closed and the weekends it traded.

    Meant for years the official list no longer serves. A weekday with no stored bhavcopy is
    asked for again, and counts as closed only if NSE still has nothing. Run a backfill over
    the range first; days it could not fetch are asked for here and stored if they exist.
    """
    _observe_into_seed(observe_nse_sessions, NSE_SOURCE, BHAVCOPY_DATASET, start, end, seed)


@calendar_app.command("observe-fbil")
def calendar_observe_fbil(
    start: Annotated[datetime, typer.Option("--start", formats=[DATE_FORMAT])],
    end: Annotated[datetime, typer.Option("--end", formats=[DATE_FORMAT])],
    seed: SeedOption = FBIL_SEED,
) -> None:
    """Record, from the raw zone, the weekdays FBIL published no rate (bank holidays).

    FBIL has no holiday list to fetch, so this is how its calendar seed grows. A weekday with no
    stored file is asked of the RBI archive again, one request each, and counts as closed only if
    the archive still has no rate. Run `backfill fbil` over the range first, so only real gaps
    are asked for. If RBI refuses a request, the days found so far are recorded and it stops.
    """
    _observe_into_seed(observe_fbil_closures, FBIL_SOURCE, FBIL_DATASET, start, end, seed)


def _observe_into_seed(
    observer: Callable[..., list[CalendarEntry]],
    source: str,
    dataset: str,
    start: datetime,
    end: datetime,
    seed: Path,
) -> None:
    """Observe a range with the feed's own loader and merge what was found into its seed.

    A refusal part-way through still records the days confirmed before it, then exits 1.
    """
    first, last = start.date(), end.date()
    if first < EARLIEST_BACKFILL or last < first:
        raise typer.BadParameter(f"the range must start on {EARLIEST_BACKFILL} or later")
    with (
        _exit_on_project_errors(),
        _open_recorder() as recorder,
        _open_loader(Source(source), dataset) as loader,
    ):
        zone = RawZone(open_store(get_settings()))
        try:
            observed = observer(
                zone,
                lambda day: _load_and_record(loader, recorder, day),
                start=first,
                end=last,
                recorded_on=today_ist(),
            )
        except ObservationStoppedError as exc:
            _merge_into_seed(seed, exc.entries)
            raise
        _merge_into_seed(seed, observed)
