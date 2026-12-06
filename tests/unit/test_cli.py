"""FR-ING-08 and FR-ORC-05: the ingest and backfill commands."""

import gzip
import zipfile
from datetime import UTC, date, datetime
from io import BytesIO
from pathlib import Path

import httpx
import pytest
import respx
from click.testing import Result
from typer.testing import CliRunner

from lineageheal import cli
from lineageheal.agents import wiring
from lineageheal.benchmark.faults import blank_nav, negative_nav
from lineageheal.cli import app, today_ist
from lineageheal.core.errors import ConfigurationError
from lineageheal.core.settings import Settings
from lineageheal.core.signals import RunSummary, Severity, Signal, SignalKind
from lineageheal.ingestion.amfi import AMFI_REPORT_URL
from lineageheal.ingestion.calendar import HOLIDAY_URL, read_seed
from lineageheal.ingestion.object_stores import LocalObjectStore
from lineageheal.ingestion.raw_zone import RawZone
from lineageheal.llm.client import Endpoint, LLMClient
from lineageheal.llm.fake import FakeProvider
from lineageheal.llm.limiter import TokenBucket
from lineageheal.llm.types import BadRequestError, LLMError
from lineageheal.orchestration.run_artifacts import SUMMARY_FILE, run_prefix
from lineageheal.rag.embeddings import HashingEmbedder
from lineageheal.store.database import create_db_engine
from lineageheal.store.incidents import IncidentRepository
from lineageheal.store.ingestion_log import IngestionAttempt, IngestionLogRepository
from lineageheal.store.investigations import InvestigationRepository
from lineageheal.store.migrate import upgrade_database

FIXTURES = Path(__file__).parents[1] / "fixtures" / "amfi"
REPORT = (FIXTURES / "navall_history_2026-10-15_sample.txt").read_bytes()
NO_DATA_PAGE = (FIXTURES / "navall_no_data_response.html").read_bytes()

NSE_URL = (
    "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20240705_F_0000.csv.zip"
)
NSE_CSV = (FIXTURES.parent / "nse" / "cm_bhavcopy_udiff_2024-07-05_sample.csv").read_bytes()

FBIL_URL = "https://www.rbi.org.in/scripts/ReferenceRateArchive.aspx"
FBIL_SAMPLE = (
    FIXTURES.parent / "fbil" / "reference_rates_2026-11-16_2026-11-20_sample.xls"
).read_bytes()

runner = CliRunner()


def make_nse_zip() -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("BhavCopy_NSE_CM_0_0_0_20240705_F_0000.csv", NSE_CSV)
    return buffer.getvalue()


def report_response(content: bytes = REPORT) -> httpx.Response:
    return httpx.Response(200, content=content, headers={"content-type": "text/plain"})


def no_data_response() -> httpx.Response:
    return httpx.Response(
        200, content=NO_DATA_PAGE, headers={"content-type": "text/html; charset=utf-8"}
    )


@pytest.fixture(autouse=True)
def _local_quiet_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Write to a temp raw zone, never wait between requests, and keep logs out of the way."""
    monkeypatch.setenv("RAW_ZONE_DIR", str(tmp_path / "raw"))
    monkeypatch.setenv("INGEST_MIN_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("LOG_LEVEL", "ERROR")


def stored_files(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "raw").rglob("*__*.txt"))


def test_today_is_the_calendar_date_in_india_not_in_utc() -> None:
    late_evening_utc = datetime(2026, 10, 14, 20, 0, tzinfo=UTC)  # 01:30 next day in India

    assert today_ist(late_evening_utc) == date(2026, 10, 15)


def test_running_with_no_arguments_shows_the_available_commands() -> None:
    result = runner.invoke(app, [])

    assert "ingest" in result.output
    assert "backfill" in result.output


@respx.mock
def test_ingest_stores_the_report_and_prints_one_summary_line(tmp_path: Path) -> None:
    respx.get(AMFI_REPORT_URL).mock(return_value=report_response())

    result = runner.invoke(app, ["ingest", "amfi", "--date", "2026-10-15"])

    assert result.exit_code == 0
    assert result.stdout.startswith("2026-10-15 amfi/navall stored")
    assert "raw/source=amfi/dataset=navall/trade_date=2026-10-15/" in result.stdout
    (stored,) = stored_files(tmp_path)
    assert stored.read_bytes() == REPORT


@respx.mock
def test_ingesting_the_same_day_twice_reports_unchanged(tmp_path: Path) -> None:
    respx.get(AMFI_REPORT_URL).mock(return_value=report_response())

    runner.invoke(app, ["ingest", "amfi", "--date", "2026-10-15"])
    second = runner.invoke(app, ["ingest", "amfi", "--date", "2026-10-15"])

    assert second.exit_code == 0
    assert "unchanged" in second.stdout
    assert len(stored_files(tmp_path)) == 1


@respx.mock
def test_a_date_without_data_is_not_a_failure(tmp_path: Path) -> None:
    respx.get(AMFI_REPORT_URL).mock(return_value=no_data_response())

    result = runner.invoke(app, ["ingest", "amfi", "--date", "2027-12-31"])

    assert result.exit_code == 0
    assert result.stdout.strip() == "2027-12-31 amfi/navall no_data"
    assert stored_files(tmp_path) == []


@respx.mock
def test_ingest_defaults_to_todays_date_in_india(monkeypatch: pytest.MonkeyPatch) -> None:
    route = respx.get(AMFI_REPORT_URL).mock(return_value=report_response())
    monkeypatch.setattr(cli, "today_ist", lambda: date(2026, 10, 15))

    result = runner.invoke(app, ["ingest", "amfi"])

    assert result.exit_code == 0
    assert route.calls.last.request.url.params["frmdt"] == "15-Oct-2026"


@respx.mock
def test_a_source_failure_exits_with_one_clear_line_not_a_traceback() -> None:
    respx.get(AMFI_REPORT_URL).mock(return_value=httpx.Response(403))

    result = runner.invoke(app, ["ingest", "amfi", "--date", "2026-10-15"])

    assert result.exit_code == 1
    assert result.stderr.strip() == "error: AMFI returned HTTP 403 for 2026-10-15"
    assert "Traceback" not in result.output


def test_missing_r2_settings_are_named_in_the_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAW_ZONE_BACKEND", "r2")

    result = runner.invoke(app, ["ingest", "amfi", "--date", "2026-10-15"])

    assert result.exit_code == 1
    assert "R2_BUCKET" in result.stderr


@pytest.mark.parametrize(
    "arguments",
    [
        ["ingest", "amfi", "--date", "15-10-2026"],
        ["ingest", "bse", "--date", "2026-10-15"],
    ],
)
def test_bad_input_is_a_usage_error(arguments: list[str]) -> None:
    assert runner.invoke(app, arguments).exit_code == 2


@respx.mock
def test_nse_ingest_stores_the_bhavcopy_zip_using_browser_headers(tmp_path: Path) -> None:
    published = make_nse_zip()
    route = respx.get(NSE_URL).mock(
        return_value=httpx.Response(
            200, content=published, headers={"content-type": "application/zip"}
        )
    )

    result = runner.invoke(app, ["ingest", "nse", "--date", "2024-07-05"])

    assert result.exit_code == 0
    assert result.stdout.startswith("2024-07-05 nse/cm_bhavcopy stored")
    assert route.calls.last.request.headers["user-agent"].startswith("Mozilla/5.0")
    (stored,) = sorted((tmp_path / "raw").rglob("*.zip"))
    assert stored.read_bytes() == published


@respx.mock
def test_nse_ingest_also_stages_an_unzipped_copy_for_dbt(tmp_path: Path) -> None:
    respx.get(NSE_URL).mock(
        return_value=httpx.Response(
            200, content=make_nse_zip(), headers={"content-type": "application/zip"}
        )
    )

    runner.invoke(app, ["ingest", "nse", "--date", "2024-07-05"])

    (staged,) = sorted((tmp_path / "raw" / "staged").rglob("*.csv"))
    assert staged.read_bytes() == NSE_CSV
    assert "trade_date=2024-07-05" in staged.as_posix()


@respx.mock
def test_nse_404_is_reported_as_no_data_not_a_failure() -> None:
    respx.get(NSE_URL).mock(return_value=httpx.Response(404))

    result = runner.invoke(app, ["ingest", "nse", "--date", "2024-07-05"])

    assert result.exit_code == 0
    assert result.stdout.strip() == "2024-07-05 nse/cm_bhavcopy no_data"


@respx.mock
def test_amfi_requests_keep_the_project_user_agent() -> None:
    route = respx.get(AMFI_REPORT_URL).mock(return_value=report_response())

    runner.invoke(app, ["ingest", "amfi", "--date", "2026-10-15"])

    assert route.calls.last.request.headers["user-agent"].startswith("lineageheal/")


@respx.mock
def test_backfill_loads_every_day_in_the_range_and_summarises(tmp_path: Path) -> None:
    respx.get(AMFI_REPORT_URL).mock(
        side_effect=[
            report_response(REPORT),
            no_data_response(),
            report_response(REPORT + b"extra;row\r\n"),
        ]
    )

    result = runner.invoke(
        app, ["backfill", "amfi", "--start", "2026-10-13", "--end", "2026-10-15"]
    )

    assert result.exit_code == 0
    lines = result.stdout.strip().splitlines()
    assert [line.split()[0] for line in lines[:3]] == ["2026-10-13", "2026-10-14", "2026-10-15"]
    assert (
        lines[-1]
        == "backfill amfi/navall 2026-10-13..2026-10-15: 2 stored, 0 unchanged, 1 no_data, 0 failed"
    )
    assert len(stored_files(tmp_path)) == 2


@respx.mock
def test_backfill_carries_on_past_a_failed_day_and_exits_nonzero(tmp_path: Path) -> None:
    respx.get(AMFI_REPORT_URL).mock(
        side_effect=[
            report_response(REPORT),
            httpx.Response(403),
            report_response(REPORT + b"extra;row\r\n"),
        ]
    )

    result = runner.invoke(
        app, ["backfill", "amfi", "--start", "2026-10-13", "--end", "2026-10-15"]
    )

    assert result.exit_code == 1
    assert "2026-10-14 amfi/navall failed: AMFI returned HTTP 403" in result.stderr
    assert (
        result.stdout.strip()
        .splitlines()[-1]
        .endswith("2 stored, 0 unchanged, 0 no_data, 1 failed")
    )
    assert len(stored_files(tmp_path)) == 2


@respx.mock
def test_a_re_run_does_not_ask_the_source_again_for_days_it_already_has(tmp_path: Path) -> None:
    route = respx.get(AMFI_REPORT_URL).mock(return_value=report_response())
    arguments = ["backfill", "amfi", "--start", "2026-10-15", "--end", "2026-10-15"]

    runner.invoke(app, arguments)
    second = runner.invoke(app, arguments)

    assert route.call_count == 1  # the second run sent no request
    assert second.stdout.strip().endswith(
        "0 stored, 0 unchanged, 0 no_data, 1 already stored, 0 failed"
    )
    assert len(stored_files(tmp_path)) == 1


@respx.mock
def test_refresh_downloads_stored_days_again_and_reports_them_unchanged(tmp_path: Path) -> None:
    route = respx.get(AMFI_REPORT_URL).mock(return_value=report_response())
    arguments = ["backfill", "amfi", "--start", "2026-10-15", "--end", "2026-10-15"]

    runner.invoke(app, arguments)
    second = runner.invoke(app, [*arguments, "--refresh"])

    assert route.call_count == 2
    assert "1 unchanged" in second.stdout
    assert "already stored" not in second.stdout
    assert len(stored_files(tmp_path)) == 1


@respx.mock
def test_refresh_picks_up_a_report_the_source_has_corrected(tmp_path: Path) -> None:
    respx.get(AMFI_REPORT_URL).mock(
        side_effect=[report_response(REPORT), report_response(REPORT + b"corrected;row\r\n")]
    )
    arguments = ["backfill", "amfi", "--start", "2026-10-15", "--end", "2026-10-15"]

    runner.invoke(app, arguments)
    second = runner.invoke(app, [*arguments, "--refresh"])

    assert "1 stored" in second.stdout
    assert len(stored_files(tmp_path)) == 2  # both versions kept, as the raw zone promises


@respx.mock
def test_an_interrupted_backfill_carries_on_with_only_the_missing_days(tmp_path: Path) -> None:
    route = respx.get(AMFI_REPORT_URL).mock(return_value=report_response())
    runner.invoke(app, ["backfill", "amfi", "--start", "2026-10-13", "--end", "2026-10-14"])
    assert route.call_count == 2

    resumed = runner.invoke(
        app, ["backfill", "amfi", "--start", "2026-10-13", "--end", "2026-10-16"]
    )

    assert route.call_count == 4  # only the 15th and the 16th were requested
    assert resumed.stdout.strip().endswith(
        "2 stored, 0 unchanged, 0 no_data, 2 already stored, 0 failed"
    )


@respx.mock
def test_a_day_with_no_file_is_asked_for_again_because_it_may_have_appeared_since() -> None:
    route = respx.get(AMFI_REPORT_URL).mock(return_value=no_data_response())
    arguments = ["backfill", "amfi", "--start", "2026-10-15", "--end", "2026-10-15"]

    runner.invoke(app, arguments)
    second = runner.invoke(app, arguments)

    assert route.call_count == 2
    assert "1 no_data" in second.stdout
    assert "already stored" not in second.stdout


@respx.mock
def test_skip_weekends_asks_for_weekdays_only() -> None:
    route = respx.get(AMFI_REPORT_URL).mock(return_value=report_response())

    # Friday 16 October to Monday 19 October 2026
    result = runner.invoke(
        app, ["backfill", "amfi", "--start", "2026-10-16", "--end", "2026-10-19", "--skip-weekends"]
    )

    assert route.call_count == 2
    assert result.stdout.strip().endswith(
        "2 stored, 0 unchanged, 0 no_data, 2 weekend days skipped, 0 failed"
    )


def test_weekends_are_asked_for_unless_told_otherwise() -> None:
    with respx.mock:
        route = respx.get(AMFI_REPORT_URL).mock(return_value=report_response())

        runner.invoke(app, ["backfill", "amfi", "--start", "2026-10-17", "--end", "2026-10-18"])

    assert route.call_count == 2


def test_backfill_refuses_dates_before_the_supported_window() -> None:
    result = runner.invoke(app, ["backfill", "amfi", "--start", "2023-12-31"])

    assert result.exit_code == 2
    assert "2024-01-01" in result.output


def test_backfill_refuses_an_end_before_the_start() -> None:
    result = runner.invoke(
        app, ["backfill", "amfi", "--start", "2026-10-15", "--end", "2026-10-14"]
    )

    assert result.exit_code == 2
    assert "must not be before" in result.output


def fbil_form() -> httpx.Response:
    page = (
        b'<input type="hidden" name="__VIEWSTATE" value="vs1" />'
        b'<input type="hidden" name="__EVENTVALIDATION" value="ev1" />'
    )
    return httpx.Response(200, content=page)


def fbil_download() -> httpx.Response:
    """One day of rates: the real sample cut to its header and its newest day."""
    end = 0
    for _ in range(2):
        end = FBIL_SAMPLE.index(b"</tr>", end) + len(b"</tr>")
    return httpx.Response(
        200,
        content=FBIL_SAMPLE[:end] + b"\r\n</table>",
        headers={"content-disposition": 'attachment;filename="BankWise.xls"'},
    )


@respx.mock
def test_ingest_stores_fbil_rates_and_stages_a_csv_for_dbt(tmp_path: Path) -> None:
    respx.get(FBIL_URL).mock(return_value=fbil_form())
    respx.post(FBIL_URL).mock(return_value=fbil_download())

    result = runner.invoke(app, ["ingest", "fbil", "--date", "2026-11-20"])

    assert result.exit_code == 0
    assert result.stdout.startswith("2026-11-20 fbil/reference_rates stored")
    (raw,) = (tmp_path / "raw" / "raw").rglob("*__reference_rates_2026-11-20.xls")
    (staged,) = (tmp_path / "raw" / "staged").rglob("*__reference_rates_2026-11-20.csv")
    assert raw.read_bytes().startswith(b"<style>")
    assert staged.read_text().splitlines()[1].startswith("20/11/2026,92.9699")


@respx.mock
def test_backfill_stops_at_once_when_the_source_refuses_a_request(tmp_path: Path) -> None:
    """A block can last, so more requests would only add to it: the days after it are not asked."""
    respx.get(FBIL_URL).mock(return_value=fbil_form())
    post = respx.post(FBIL_URL).mock(side_effect=[fbil_download(), httpx.Response(418)])

    result = runner.invoke(
        app, ["backfill", "fbil", "--start", "2026-11-16", "--end", "2026-11-20"]
    )

    assert result.exit_code == 1
    assert post.call_count == 2  # the 16th stored, the 17th refused, the 18th to 20th never sent
    assert "2026-11-17 fbil/reference_rates blocked:" in result.stderr
    summary = result.stdout.strip().splitlines()[-1]
    assert "1 stored" in summary
    assert "1 failed" in summary
    assert summary.endswith("stopped early: the source refused a request")
    assert len(list((tmp_path / "raw" / "raw").rglob("*.xls"))) == 1


def store_report(tmp_path: Path, content: bytes = REPORT) -> RawZone:
    """Put a report in the temporary raw zone the autouse fixture points the CLI at."""
    zone = RawZone(LocalObjectStore(tmp_path / "raw"))
    zone.put_if_absent(
        source="amfi",
        dataset="navall",
        trade_date=date(2026, 10, 15),
        filename="NAVHistoryReport151026.txt",
        content=content,
    )
    return zone


def inject(fault: str, day: str = "2026-10-15", source: str = "amfi") -> Result:
    return runner.invoke(app, ["dev", "inject-fault", source, "--fault", fault, "--date", day])


def test_the_dev_group_lists_its_commands() -> None:
    result = runner.invoke(app, ["dev"])

    assert "inject-fault" in result.output


def test_inject_fault_stores_a_damaged_copy_as_a_new_version(tmp_path: Path) -> None:
    store_report(tmp_path)

    result = inject("blank-nav")

    assert result.exit_code == 0
    assert result.stdout.startswith("injected blank-nav (nulls) into amfi/navall 2026-10-15")
    contents = [p.read_bytes() for p in stored_files(tmp_path)]
    assert len(contents) == 2
    assert REPORT in contents
    assert blank_nav(REPORT) in contents


def test_injecting_the_same_fault_twice_stores_nothing_new(tmp_path: Path) -> None:
    store_report(tmp_path)
    inject("blank-nav")

    second = inject("blank-nav")

    assert second.stdout.startswith("already injected blank-nav")
    assert len(stored_files(tmp_path)) == 2


def test_each_injection_starts_from_the_genuine_report_not_from_an_earlier_fault(
    tmp_path: Path,
) -> None:
    store_report(tmp_path)
    inject("blank-nav")

    inject("negative-nav")

    contents = [p.read_bytes() for p in stored_files(tmp_path)]
    assert len(contents) == 3
    assert negative_nav(REPORT) in contents  # not blank-then-negative


def test_inject_fault_refuses_to_touch_r2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Injected faults must never reach the production raw zone."""
    store_report(tmp_path)
    monkeypatch.setenv("RAW_ZONE_BACKEND", "r2")

    result = inject("blank-nav")

    assert result.exit_code == 1
    assert "Refusing to inject faults into the R2 raw zone" in result.stderr
    assert len(stored_files(tmp_path)) == 1


def test_inject_fault_explains_how_to_fetch_a_missing_report() -> None:
    result = inject("blank-nav")

    assert result.exit_code == 1
    assert "lineageheal ingest amfi --date 2026-10-15" in result.stderr


@pytest.mark.parametrize(
    "arguments",
    [
        ["dev", "inject-fault", "amfi", "--fault", "no-such-fault", "--date", "2026-10-15"],
        ["dev", "inject-fault", "nse", "--fault", "blank-nav", "--date", "2026-10-15"],
        ["dev", "inject-fault", "amfi", "--fault", "blank-nav"],
    ],
)
def test_inject_fault_rejects_bad_input(arguments: list[str]) -> None:
    assert runner.invoke(app, arguments).exit_code == 2


# --- NSE datasets ------------------------------------------------------------------------

MASTER_URL = "https://nsearchives.nseindia.com/content/cm/NSE_CM_security_05072024.csv.gz"
ACTIONS_URL = "https://www.nseindia.com/api/corporates-corporateActions"


@respx.mock
def test_ingest_nse_security_master_stores_the_gzip(tmp_path: Path) -> None:
    published = gzip.compress(b"FinInstrmId,TckrSymb\n1,TCS\n")
    respx.get(MASTER_URL).mock(return_value=httpx.Response(200, content=published))

    result = runner.invoke(
        app, ["ingest", "nse", "--dataset", "security_master", "--date", "2024-07-05"]
    )

    assert result.exit_code == 0
    assert result.stdout.startswith("2024-07-05 nse/security_master stored")
    (stored,) = sorted((tmp_path / "raw").rglob("*.csv.gz"))
    assert stored.read_bytes() == published
    assert not (tmp_path / "raw" / "staged").exists()  # DuckDB reads gzip natively


@respx.mock
def test_ingest_nse_corporate_actions_stores_the_response() -> None:
    respx.get(ACTIONS_URL).mock(return_value=httpx.Response(200, content=b'[{"symbol": "TCS"}]'))

    result = runner.invoke(
        app, ["ingest", "nse", "--dataset", "corporate_actions", "--date", "2024-07-05"]
    )

    assert result.exit_code == 0
    assert result.stdout.startswith("2024-07-05 nse/corporate_actions stored")


@respx.mock
def test_a_day_without_corporate_actions_is_reported_as_no_data() -> None:
    respx.get(ACTIONS_URL).mock(return_value=httpx.Response(200, content=b"[]"))

    result = runner.invoke(
        app, ["ingest", "nse", "--dataset", "corporate_actions", "--date", "2024-07-06"]
    )

    assert result.exit_code == 0
    assert result.stdout.strip() == "2024-07-06 nse/corporate_actions no_data"


@respx.mock
def test_backfill_accepts_a_dataset_and_names_it_in_the_summary() -> None:
    respx.get(ACTIONS_URL).mock(return_value=httpx.Response(200, content=b"[]"))

    result = runner.invoke(
        app,
        [
            "backfill", "nse", "--dataset", "corporate_actions",
            "--start", "2024-07-05", "--end", "2024-07-06",
        ],
    )  # fmt: skip

    assert result.exit_code == 0
    assert result.stdout.strip().splitlines()[-1] == (
        "backfill nse/corporate_actions 2024-07-05..2024-07-06: "
        "0 stored, 0 unchanged, 2 no_data, 0 failed"
    )


@pytest.mark.parametrize(
    "arguments",
    [
        ["ingest", "amfi", "--dataset", "security_master", "--date", "2024-07-05"],
        ["ingest", "nse", "--dataset", "no_such_dataset", "--date", "2024-07-05"],
        ["backfill", "amfi", "--dataset", "cm_bhavcopy", "--start", "2024-07-05"],
    ],
)
def test_an_unknown_dataset_for_a_source_is_a_usage_error(arguments: list[str]) -> None:
    result = runner.invoke(app, arguments)

    assert result.exit_code == 2
    assert "datasets are" in result.output


def test_the_loader_registry_refuses_a_combination_it_has_no_loader_for() -> None:
    """Defensive: the commands validate the dataset first, so this guards a registry gap."""
    with (
        pytest.raises(ConfigurationError, match="No loader for amfi/nope"),
        cli._open_loader(cli.Source.AMFI, "nope"),
    ):
        pass


# --- the ingestion log -------------------------------------------------------------------


@pytest.fixture
def database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Point the CLI at a migrated SQLite database, as DATABASE_URL would point at Postgres."""
    url = f"sqlite+pysqlite:///{tmp_path / 'log.db'}"
    upgrade_database(url)
    monkeypatch.setenv("DATABASE_URL", url)
    return url


def logged(url: str) -> list[IngestionAttempt]:
    """Every attempt in the database, oldest first."""
    engine = create_db_engine(url)
    try:
        return list(reversed(IngestionLogRepository(engine).recent(limit=100)))
    finally:
        engine.dispose()


def test_db_upgrade_creates_the_tables_and_says_which_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'new.db'}")

    result = runner.invoke(app, ["db", "upgrade"])

    assert result.exit_code == 0
    assert result.stdout.strip() == "database is at revision 0012"


def test_db_status_reports_missing_current_and_outdated_databases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite+pysqlite:///{tmp_path / 'new.db'}"
    monkeypatch.setenv("DATABASE_URL", url)

    assert "no migrations applied" in runner.invoke(app, ["db", "status"]).stdout

    upgrade_database(url)
    assert "up to date" in runner.invoke(app, ["db", "status"]).stdout

    monkeypatch.setattr(cli, "head_revision", lambda: "9999")
    assert "behind 9999" in runner.invoke(app, ["db", "status"]).stdout


@pytest.mark.parametrize("arguments", [["db", "upgrade"], ["db", "status"], ["log"]])
def test_database_commands_name_the_missing_setting(arguments: list[str]) -> None:
    result = runner.invoke(app, arguments)

    assert result.exit_code == 1
    assert "DATABASE_URL" in result.stderr


@respx.mock
def test_every_kind_of_attempt_is_logged(database: str) -> None:
    respx.get(AMFI_REPORT_URL).mock(
        side_effect=[report_response(), report_response(), httpx.Response(403)]
    )
    respx.get(NSE_URL).mock(return_value=httpx.Response(404))
    date_args = ["--date", "2026-10-15"]

    runner.invoke(app, ["ingest", "amfi", *date_args])  # stored
    runner.invoke(app, ["ingest", "amfi", *date_args])  # unchanged
    runner.invoke(app, ["ingest", "nse", "--date", "2024-07-05"])  # no data
    failure = runner.invoke(app, ["ingest", "amfi", *date_args])  # failed

    assert failure.exit_code == 1
    attempts = logged(database)
    assert [a.outcome for a in attempts] == ["stored", "unchanged", "no_data", "failed"]
    stored_attempt, unchanged, no_data, failed = attempts
    assert stored_attempt.object_key is not None
    assert stored_attempt.size_bytes == len(REPORT)
    assert stored_attempt.http_status == 200
    assert unchanged.object_key == stored_attempt.object_key
    assert (no_data.source, no_data.dataset, no_data.http_status) == ("nse", "cm_bhavcopy", 404)
    assert failed.error is not None
    assert "HTTP 403" in failed.error


@respx.mock
def test_a_backfill_logs_each_day_including_the_failed_one(database: str) -> None:
    respx.get(AMFI_REPORT_URL).mock(
        side_effect=[report_response(), httpx.Response(403), no_data_response()]
    )

    runner.invoke(app, ["backfill", "amfi", "--start", "2026-10-13", "--end", "2026-10-15"])

    attempts = logged(database)
    assert [a.trade_date.day for a in attempts] == [13, 14, 15]
    assert [a.outcome for a in attempts] == ["stored", "failed", "no_data"]


def test_an_injected_fault_is_logged_as_a_new_stored_version(tmp_path: Path, database: str) -> None:
    store_report(tmp_path)

    inject("blank-nav")

    (attempt,) = logged(database)
    assert attempt.outcome == "stored"
    assert (attempt.source, attempt.dataset) == ("amfi", "navall")
    assert attempt.http_status is None
    assert attempt.object_key is not None
    assert attempt.object_key.endswith("__NAVHistoryReport151026.txt")


@respx.mock
def test_the_log_command_lists_newest_first_and_can_filter(database: str) -> None:
    respx.get(AMFI_REPORT_URL).mock(side_effect=[report_response(), httpx.Response(403)])
    runner.invoke(app, ["ingest", "amfi", "--date", "2026-10-15"])
    runner.invoke(app, ["ingest", "amfi", "--date", "2026-10-15"])

    everything = runner.invoke(app, ["log"]).stdout.strip().splitlines()
    failures = runner.invoke(app, ["log", "--outcome", "failed"]).stdout.strip().splitlines()
    newest_only = runner.invoke(app, ["log", "--limit", "1"]).stdout.strip().splitlines()

    assert len(everything) == 2
    assert "failed" in everything[0]
    assert "stored" in everything[1]
    assert len(failures) == 1
    assert "HTTP 403" in failures[0]
    assert newest_only == everything[:1]


@respx.mock
def test_the_log_shows_the_status_for_a_day_with_no_data(database: str) -> None:
    respx.get(NSE_URL).mock(return_value=httpx.Response(404))
    runner.invoke(app, ["ingest", "nse", "--date", "2024-07-05"])

    (line,) = runner.invoke(app, ["log"]).stdout.strip().splitlines()

    assert "nse/cm_bhavcopy" in line
    assert "no_data" in line
    assert line.endswith("http 404")


def test_the_log_command_says_so_when_there_is_nothing_to_show(database: str) -> None:
    result = runner.invoke(app, ["log"])

    assert result.exit_code == 0
    assert result.stdout.strip() == "no ingestion attempts recorded"


@respx.mock
def test_a_database_that_cannot_be_written_stops_the_command_with_a_clear_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A gap in the log would hide late data later, so this is an error, not a warning."""
    monkeypatch.setenv("DATABASE_URL", "sqlite+pysqlite:////no/such/folder/log.db")
    respx.get(AMFI_REPORT_URL).mock(return_value=report_response())

    result = runner.invoke(app, ["ingest", "amfi", "--date", "2026-10-15"])

    assert result.exit_code == 1
    assert "Could not write to the ingestion log" in result.stderr


@respx.mock
def test_without_a_database_ingestion_works_and_keeps_no_log() -> None:
    respx.get(AMFI_REPORT_URL).mock(return_value=report_response())

    result = runner.invoke(app, ["ingest", "amfi", "--date", "2026-10-15"])

    assert result.exit_code == 0
    assert "ingestion log" not in result.output


# --- failure signals ----------------------------------------------------------------------

RUN_ID = "5b1f2c3e-1111-4222-8333-444455556666"


def store_summary(
    tmp_path: Path, *, signals: tuple[Signal, ...], skipped: tuple[str, ...] = ()
) -> None:
    summary = RunSummary(
        run_id=RUN_ID,
        generated_at=datetime(2026, 10, 22, 9, 40, tzinfo=UTC),
        counts={"success": 9, "pass": 153, "fail": len(signals), "skipped": len(skipped)},
        skipped_models=skipped,
        signals=signals,
    )
    LocalObjectStore(tmp_path / "raw").put(
        f"{run_prefix(RUN_ID)}/{SUMMARY_FILE}",
        summary.model_dump_json().encode("utf-8"),
        metadata={},
    )
    # An empty project: no model can be placed in the graph, so each signal is its own cause.
    LocalObjectStore(tmp_path / "raw").put(
        f"{run_prefix(RUN_ID)}/manifest.json", b'{"nodes": {}, "sources": {}}', metadata={}
    )


def failing_signal() -> Signal:
    return Signal(
        kind=SignalKind.TEST_FAILED,
        severity=Severity.ERROR,
        run_id=RUN_ID,
        detected_at=datetime(2026, 10, 22, 9, 40, tzinfo=UTC),
        name="not_null_brz_amfi__navall_nav_inr",
        check_type="not_null",
        models=("brz_amfi__navall",),
        model="brz_amfi__navall",
        column="nav_inr",
        failures=1,
        message="Got 1 result, configured to fail if != 0\nmore detail",
    )


def test_signals_lists_what_a_run_recorded(tmp_path: Path) -> None:
    store_summary(tmp_path, signals=(failing_signal(),), skipped=("slv_amfi__nav",))

    result = runner.invoke(app, ["signals", RUN_ID])

    assert result.exit_code == 0
    assert f"run {RUN_ID}: 1 fail, 153 pass, 1 skipped, 9 success" in result.output
    assert "skipped because of an upstream failure: slv_amfi__nav" in result.output
    assert (
        "error test_failed not_null brz_amfi__navall.nav_inr (1 rows): "
        "Got 1 result, configured to fail if != 0"
    ) in result.output
    assert "more detail" not in result.output


def test_signals_says_so_when_a_run_raised_none(tmp_path: Path) -> None:
    store_summary(tmp_path, signals=())

    result = runner.invoke(app, ["signals", RUN_ID])

    assert result.exit_code == 0
    assert "no failure signals" in result.output


def test_signals_for_a_run_that_was_never_recorded_is_a_one_line_error() -> None:
    result = runner.invoke(app, ["signals", RUN_ID])

    assert result.exit_code == 1
    assert result.output.startswith("error:")
    assert "Traceback" not in result.output


def test_signals_refuses_a_run_id_that_is_not_a_plain_identifier() -> None:
    result = runner.invoke(app, ["signals", "../etc"])

    assert result.exit_code == 1
    assert "usable run id" in result.output


def log_failed_download(url: str) -> None:
    """A failed AMFI download that finished before the run's summary was written."""
    finished = datetime(2026, 10, 22, 8, 0, tzinfo=UTC)
    engine = create_db_engine(url)
    try:
        IngestionLogRepository(engine).record(
            IngestionAttempt(
                source="amfi",
                dataset="navall",
                trade_date=date(2026, 10, 21),
                outcome="failed",
                started_at=finished,
                finished_at=finished,
                http_status=403,
                error="blocked",
            )
        )
    finally:
        engine.dispose()


def test_detect_opens_an_incident_for_each_cause_and_lists_the_signals_behind_them(
    tmp_path: Path, database: str
) -> None:
    store_summary(tmp_path, signals=(failing_signal(),))
    log_failed_download(database)

    result = runner.invoke(app, ["detect", RUN_ID])

    assert result.exit_code == 0
    assert "no LLM key set: fault classes come from rules only" in result.output
    assert f"run {RUN_ID}: 2 signals, 2 incidents" in result.output
    assert "incident 1 opened: error late_data (0.80, rules) root unknown" in result.output
    assert "incident 2 opened: error nulls (0.60, rules) root unknown" in result.output
    assert "not_null on brz_amfi__navall.nav_inr (1 rows)" in result.output


def test_detect_can_be_run_again_without_opening_anything_new(
    tmp_path: Path, database: str
) -> None:
    store_summary(tmp_path, signals=(failing_signal(),))
    log_failed_download(database)
    runner.invoke(app, ["detect", RUN_ID])

    second = runner.invoke(app, ["detect", RUN_ID])

    assert second.exit_code == 0
    assert "incident 1 unchanged" in second.output
    assert "incident 2 unchanged" in second.output
    assert "opened" not in second.output


def test_detect_says_so_when_there_is_nothing_to_report(tmp_path: Path, database: str) -> None:
    store_summary(tmp_path, signals=())

    result = runner.invoke(app, ["detect", RUN_ID])

    assert result.exit_code == 0
    assert f"run {RUN_ID}: 0 signals, 0 incidents" in result.output
    assert "no failure signals" in result.output


def test_detect_without_a_database_names_the_missing_setting(tmp_path: Path) -> None:
    store_summary(tmp_path, signals=())

    result = runner.invoke(app, ["detect", RUN_ID])

    assert result.exit_code == 1
    assert "DATABASE_URL" in result.stderr


def test_detect_for_a_run_that_was_never_recorded_is_a_one_line_error(database: str) -> None:
    result = runner.invoke(app, ["detect", RUN_ID])

    assert result.exit_code == 1
    assert result.output.startswith("error:")
    assert "Traceback" not in result.output


def test_detect_for_a_run_with_no_manifest_is_a_one_line_error(
    tmp_path: Path, database: str
) -> None:
    store_summary(tmp_path, signals=())
    (tmp_path / "raw" / run_prefix(RUN_ID) / "manifest.json").unlink()

    result = runner.invoke(app, ["detect", RUN_ID])

    assert result.exit_code == 1
    assert result.output.startswith("error:")
    assert "Traceback" not in result.output


# --- the NSE calendar seed -------------------------------------------------------------------


def holiday_response(*rows: tuple[str, str]) -> httpx.Response:
    cm = [{"tradingDate": day, "description": text, "weekDay": "?"} for day, text in rows]
    return httpx.Response(200, json={"CM": cm})


@respx.mock
def test_fetch_nse_puts_the_official_holidays_into_the_seed(tmp_path: Path) -> None:
    seed = tmp_path / "seed.csv"
    respx.get(HOLIDAY_URL).mock(
        return_value=holiday_response(
            ("20-Oct-2026", "Dussehra"), ("15-Aug-2026", "Independence Day")
        )
    )

    result = runner.invoke(app, ["calendar", "fetch-nse", "--seed", str(seed)])

    assert result.exit_code == 0
    assert result.output.strip() == "seed.csv: 1 added, 0 updated, 0 conflicts, 1 entries"
    # 15 August 2026 is a Saturday, so only Dussehra is an exception
    assert [e.calendar_date for e in read_seed(seed)] == [date(2026, 10, 20)]


@respx.mock
def test_fetching_again_changes_nothing_not_even_the_file(tmp_path: Path) -> None:
    seed = tmp_path / "seed.csv"
    respx.get(HOLIDAY_URL).mock(return_value=holiday_response(("20-Oct-2026", "Dussehra")))
    runner.invoke(app, ["calendar", "fetch-nse", "--seed", str(seed)])
    before = seed.read_bytes()

    second = runner.invoke(app, ["calendar", "fetch-nse", "--seed", str(seed)])

    assert "0 added, 0 updated" in second.output
    assert seed.read_bytes() == before


@respx.mock
def test_fetching_keeps_earlier_years_that_the_official_list_no_longer_serves(
    tmp_path: Path,
) -> None:
    seed = tmp_path / "seed.csv"
    seed.write_text(
        "calendar_date,status,description,source,recorded_on\n"
        "2025-10-02,closed,No bhavcopy published,observed,2026-10-24\n"
    )
    respx.get(HOLIDAY_URL).mock(return_value=holiday_response(("20-Oct-2026", "Dussehra")))

    runner.invoke(app, ["calendar", "fetch-nse", "--seed", str(seed)])

    assert [e.calendar_date for e in read_seed(seed)] == [date(2025, 10, 2), date(2026, 10, 20)]


@respx.mock
def test_a_disagreement_with_the_seed_fails_and_leaves_the_seed_as_it_was(tmp_path: Path) -> None:
    seed = tmp_path / "seed.csv"
    seed.write_text(
        "calendar_date,status,description,source,recorded_on\n"
        "2026-10-20,special_session,Trading session on a weekend,observed,2026-10-24\n"
    )
    before = seed.read_bytes()
    respx.get(HOLIDAY_URL).mock(return_value=holiday_response(("20-Oct-2026", "Dussehra")))

    result = runner.invoke(app, ["calendar", "fetch-nse", "--seed", str(seed)])

    assert result.exit_code == 1
    assert "conflict: 2026-10-20" in result.output
    assert seed.read_bytes() == before


@respx.mock
def test_a_refusal_from_nse_is_a_one_line_error(tmp_path: Path) -> None:
    respx.get(HOLIDAY_URL).mock(return_value=httpx.Response(403))

    result = runner.invoke(app, ["calendar", "fetch-nse", "--seed", str(tmp_path / "seed.csv")])

    assert result.exit_code == 1
    assert result.output.startswith("error:")
    assert not (tmp_path / "seed.csv").exists()


def nse_url(day: date) -> str:
    return f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"


def store_bhavcopies(tmp_path: Path, days: list[date]) -> None:
    zone = RawZone(LocalObjectStore(tmp_path / "raw"))
    for day in days:
        zone.put_if_absent(
            source="nse",
            dataset="cm_bhavcopy",
            trade_date=day,
            filename=f"BhavCopy_{day:%Y%m%d}.csv.zip",
            content=day.isoformat().encode(),
        )


@respx.mock
def test_observe_nse_confirms_a_gap_with_nse_and_notices_a_weekend_session(tmp_path: Path) -> None:
    # Monday 12 to Sunday 18 October 2026: Wednesday has no file, and Saturday does
    store_bhavcopies(tmp_path, [date(2026, 10, d) for d in (12, 13, 15, 16, 17)])
    asked = respx.get(nse_url(date(2026, 10, 14))).mock(return_value=httpx.Response(404))
    seed = tmp_path / "seed.csv"

    result = runner.invoke(
        app,
        [
            "calendar",
            "observe-nse",
            "--start",
            "2026-10-12",
            "--end",
            "2026-10-18",
            "--seed",
            str(seed),
        ],
    )

    assert result.exit_code == 0
    assert asked.call_count == 1  # respx refuses any other request, so nothing else was asked
    assert [(e.calendar_date, e.status.value) for e in read_seed(seed)] == [
        (date(2026, 10, 14), "closed"),
        (date(2026, 10, 17), "special_session"),
    ]
    assert "2 added" in result.output


@respx.mock
def test_observe_nse_does_not_call_a_missing_file_a_holiday(tmp_path: Path) -> None:
    store_bhavcopies(tmp_path, [date(2026, 10, d) for d in (12, 13, 15, 16)])
    respx.get(nse_url(date(2026, 10, 14))).mock(
        return_value=httpx.Response(200, content=make_nse_zip())
    )
    seed = tmp_path / "seed.csv"

    result = runner.invoke(
        app,
        [
            "calendar",
            "observe-nse",
            "--start",
            "2026-10-12",
            "--end",
            "2026-10-16",
            "--seed",
            str(seed),
        ],
    )

    assert result.exit_code == 0
    assert read_seed(seed) == []  # the file exists after all, so Wednesday was not a holiday
    assert len(list((tmp_path / "raw").rglob("*.zip"))) == 5  # and it is now stored


def test_observe_nse_refuses_a_range_before_the_supported_window() -> None:
    result = runner.invoke(
        app, ["calendar", "observe-nse", "--start", "2023-12-31", "--end", "2024-01-05"]
    )

    assert result.exit_code == 2


def fbil_no_rate() -> httpx.Response:
    """The archive's answer for a bank holiday: the table with only its header row (D-82)."""
    end = FBIL_SAMPLE.index(b"</tr>") + len(b"</tr>")
    return httpx.Response(
        200,
        content=FBIL_SAMPLE[:end] + b"\r\n</table>",
        headers={"content-disposition": 'attachment;filename="BankWise.xls"'},
    )


def store_fbil_files(tmp_path: Path, days: list[date]) -> None:
    zone = RawZone(LocalObjectStore(tmp_path / "raw"))
    for day in days:
        zone.put_if_absent(
            source="fbil",
            dataset="reference_rates",
            trade_date=day,
            filename=f"reference_rates_{day.isoformat()}.xls",
            content=day.isoformat().encode(),
        )


def observe_fbil(seed: Path) -> Result:
    return runner.invoke(
        app,
        [
            "calendar",
            "observe-fbil",
            "--start",
            "2026-11-16",
            "--end",
            "2026-11-22",
            "--seed",
            str(seed),
        ],
    )


@respx.mock
def test_observe_fbil_records_a_weekday_the_archive_still_has_no_rate_for(tmp_path: Path) -> None:
    # Monday 16 to Sunday 22 November 2026: only Wednesday has no stored rates.
    store_fbil_files(tmp_path, [date(2026, 11, d) for d in (16, 17, 19, 20)])
    respx.get(FBIL_URL).mock(return_value=fbil_form())
    post = respx.post(FBIL_URL).mock(return_value=fbil_no_rate())
    seed = tmp_path / "seed.csv"

    result = observe_fbil(seed)

    assert result.exit_code == 0
    assert post.call_count == 1  # weekends and stored days are not asked about
    (holiday,) = read_seed(seed)
    assert (holiday.calendar_date, holiday.status.value) == (date(2026, 11, 18), "closed")
    assert holiday.description == "No rate in the RBI archive"


@respx.mock
def test_observe_fbil_keeps_the_days_found_before_rbi_refused(tmp_path: Path) -> None:
    store_fbil_files(tmp_path, [date(2026, 11, d) for d in (16, 18, 20)])
    respx.get(FBIL_URL).mock(return_value=fbil_form())
    post = respx.post(FBIL_URL).mock(side_effect=[fbil_no_rate(), httpx.Response(418)])
    seed = tmp_path / "seed.csv"

    result = observe_fbil(seed)

    assert result.exit_code == 1
    assert post.call_count == 2  # the 17th answered, the 19th refused, nothing after
    assert [e.calendar_date for e in read_seed(seed)] == [date(2026, 11, 17)]
    assert "1 added" in result.output
    assert result.stderr.startswith("error:")


def fake_endpoints(*providers: FakeProvider) -> list[Endpoint]:
    return [Endpoint(p, TokenBucket(6000, capacity=10)) for p in providers]


def test_llm_smoke_calls_each_provider_and_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    gemini = FakeProvider("gemini", ["ok", "ok"])
    groq = FakeProvider("groq", ["ok", "ok"])
    monkeypatch.setattr(cli, "build_endpoints", lambda settings: fake_endpoints(gemini, groq))

    result = runner.invoke(app, ["dev", "llm-smoke"])

    assert result.exit_code == 0
    assert [r.tier.value for r in gemini.requests] == ["standard", "light"]
    assert "ok   gemini/standard" in result.stdout
    assert "ok   groq/light" in result.stdout


def test_llm_smoke_reports_a_broken_provider_even_when_another_works(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = FakeProvider("gemini", [BadRequestError("bad key"), BadRequestError("bad key")])
    working = FakeProvider("groq", ["ok", "ok"])
    monkeypatch.setattr(cli, "build_endpoints", lambda settings: fake_endpoints(broken, working))

    result = runner.invoke(app, ["dev", "llm-smoke"])

    assert result.exit_code == 1
    assert "FAIL gemini/standard: bad key" in result.stdout
    assert "ok   groq/standard" in result.stdout


def test_llm_smoke_without_keys_says_which_variables_to_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None))

    result = runner.invoke(app, ["dev", "llm-smoke"])

    assert result.exit_code == 1
    assert "GEMINI_API_KEY" in result.output


# --- index -----------------------------------------------------------------------------------


def test_index_stores_the_runbooks_and_a_second_run_skips_them(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "build_embedder", lambda _settings: HashingEmbedder())

    first = runner.invoke(app, ["index"])
    second = runner.invoke(app, ["index"])

    assert first.exit_code == 0
    assert "added     nulls" in first.stdout
    assert "live: 5 documents, 20 chunks" in first.stdout
    assert second.exit_code == 0
    assert "unchanged nulls" in second.stdout


def test_index_needs_a_database_and_names_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)

    result = runner.invoke(app, ["index"])

    assert result.exit_code == 1
    assert "DATABASE_URL" in result.output


def test_index_reports_a_folder_without_runbooks(
    database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "build_embedder", lambda _settings: HashingEmbedder())

    result = runner.invoke(app, ["index", "--runbooks", str(tmp_path)])

    assert result.exit_code == 1
    assert "No runbooks" in result.output


def test_search_shows_the_ranked_hits_with_where_each_search_put_them(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "build_embedder", lambda _settings: HashingEmbedder())
    runner.invoke(app, ["index"])

    result = runner.invoke(app, ["search", "prices arrive in paise", "--limit", "2"])

    assert result.exit_code == 0
    first = result.stdout.splitlines()[0]
    assert "runbook/unit-change" in first
    assert "[unit_change]" in first
    assert "vector #" in first
    assert len(result.stdout.splitlines()) == 2


def test_search_filters_and_says_when_nothing_matches(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "build_embedder", lambda _settings: HashingEmbedder())
    runner.invoke(app, ["index"])

    result = runner.invoke(app, ["search", "paise", "--source", "incident"])

    assert result.exit_code == 0
    assert result.stdout.strip() == "no matches"


def test_search_rejects_a_blank_query(database: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "build_embedder", lambda _settings: HashingEmbedder())

    result = runner.invoke(app, ["search", " "])

    assert result.exit_code == 1
    assert "non-empty" in result.output


# --- heal ------------------------------------------------------------------------------------


def unreachable_model(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    """A client whose only provider is down, so every model call fails without any network."""
    provider = FakeProvider("gemini", [LLMError("down")] * 20)
    client = LLMClient(fake_endpoints(provider), attempts=1, sleep=lambda _: None)
    monkeypatch.setattr(cli, "build_client", lambda settings: client)
    monkeypatch.setattr(wiring, "build_embedder", lambda settings: HashingEmbedder())
    return provider


def test_heal_without_a_model_key_says_so_and_changes_nothing(
    tmp_path: Path, database: str
) -> None:
    store_summary(tmp_path, signals=(failing_signal(),))

    result = runner.invoke(app, ["heal", RUN_ID])

    assert result.exit_code == 1
    assert result.output.startswith("error:")
    assert "Traceback" not in result.output


def test_heal_investigates_each_incident_and_reports_a_stopped_search(
    tmp_path: Path, database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_summary(tmp_path, signals=(failing_signal(),))
    unreachable_model(monkeypatch)

    result = runner.invoke(app, ["heal", RUN_ID])

    assert result.exit_code == 0
    assert "incident 1 budget_exhausted" in result.output
    assert "could not be reached" in result.output
    engine = create_db_engine(database)
    try:
        stored = InvestigationRepository(engine).latest_for(1)
        incident = IncidentRepository(engine).get(1)
    finally:
        engine.dispose()
    assert stored is not None
    assert stored.status == "budget_exhausted"
    assert incident is not None
    assert incident.status == "unresolved"


def test_heal_can_be_limited_to_one_incident(
    tmp_path: Path, database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_summary(tmp_path, signals=(failing_signal(),))
    log_failed_download(database)
    unreachable_model(monkeypatch)

    result = runner.invoke(app, ["heal", RUN_ID, "--incident", "2"])

    assert result.exit_code == 0
    assert "incident 2 budget_exhausted" in result.output
    assert "incident 1" not in result.output


def test_heal_says_so_when_the_run_has_no_incident(
    tmp_path: Path, database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_summary(tmp_path, signals=())
    unreachable_model(monkeypatch)

    result = runner.invoke(app, ["heal", RUN_ID])

    assert result.exit_code == 0
    assert "no incidents to investigate" in result.output


def test_heal_publish_without_github_settings_stops_before_any_work(
    tmp_path: Path, database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_summary(tmp_path, signals=(failing_signal(),))
    unreachable_model(monkeypatch)
    for name in ("GITHUB_APP_ID", "GITHUB_REPOSITORY"):
        monkeypatch.delenv(name, raising=False)

    result = runner.invoke(app, ["heal", RUN_ID, "--publish"])

    assert result.exit_code == 1
    assert "GITHUB_APP_ID" in result.output
    engine = create_db_engine(database)
    try:
        assert InvestigationRepository(engine).latest_for(1) is None
    finally:
        engine.dispose()


def test_heal_reports_the_fix_for_a_concluded_incident(
    tmp_path: Path, database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lineageheal.agents.graph import FixKind, FixOutcome, HealReport, IncidentOutcome
    from lineageheal.agents.graph import OutcomeKind as Kind

    store_summary(tmp_path, signals=(failing_signal(),))
    unreachable_model(monkeypatch)
    report = HealReport(
        [IncidentOutcome(1, Kind.CONCLUDED, "why", root_cause_node="a.b", fix_location="dbt")],
        [
            FixOutcome(
                1,
                FixKind.PATCH_PUBLISHED,
                "fixed 1 failing node(s)",
                1,
                pull_request_url="https://github.com/a/b/pull/7",
            )
        ],
    )
    monkeypatch.setattr(cli, "run_heal_report", lambda *args, **kwargs: report)

    result = runner.invoke(app, ["heal", RUN_ID])

    assert result.exit_code == 0
    assert "incident 1 fix: patch_published" in result.output
    assert "pull request: https://github.com/a/b/pull/7" in result.output


# --- learn -----------------------------------------------------------------------------------


def test_learn_indexes_decided_incidents_and_a_second_run_skips_them(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from decided_incidents import decide, proposed_incident

    engine = create_db_engine(database)
    try:
        decide(engine, proposed_incident(engine, "a"), "approved")
    finally:
        engine.dispose()
    monkeypatch.setattr(cli, "build_embedder", lambda _settings: HashingEmbedder())

    first = runner.invoke(app, ["learn"])
    second = runner.invoke(app, ["learn"])

    assert first.exit_code == 0
    assert "added     incident-1" in first.stdout
    assert "unchanged incident-1" in second.stdout


def test_learn_says_so_when_nothing_is_decided(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "build_embedder", lambda _settings: HashingEmbedder())

    result = runner.invoke(app, ["learn"])

    assert result.exit_code == 0
    assert "no decided incidents" in result.stdout


def test_heal_learns_from_decided_incidents_first(
    tmp_path: Path, database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from decided_incidents import decide, proposed_incident

    engine = create_db_engine(database)
    try:
        decide(engine, proposed_incident(engine, "a"), "approved")
    finally:
        engine.dispose()
    store_summary(tmp_path, signals=())
    unreachable_model(monkeypatch)
    monkeypatch.setattr(cli, "build_embedder", lambda _settings: HashingEmbedder())

    result = runner.invoke(app, ["heal", RUN_ID])

    assert result.exit_code == 0, result.output
    assert "learned from 1 decided incidents" in result.output


# --- github-smoke ----------------------------------------------------------------------------


def test_github_smoke_without_settings_says_which_variables_to_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("GITHUB_APP_ID", "GITHUB_REPOSITORY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None))

    result = runner.invoke(app, ["dev", "github-smoke"])

    assert result.exit_code == 1
    assert "GITHUB_APP_ID" in result.output


def test_github_smoke_reports_the_base_branch_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    class Fake:
        def base_branch_sha(self) -> str:
            return "0123456789abcdef"

    monkeypatch.setattr(
        cli, "get_settings", lambda: Settings(_env_file=None, github_repository="acme/pipeline")
    )
    monkeypatch.setattr(cli, "build_github_client", lambda settings: Fake())

    result = runner.invoke(app, ["dev", "github-smoke"])

    assert result.exit_code == 0
    assert "acme/pipeline main is at 0123456789" in result.stdout


def test_the_api_command_starts_uvicorn_with_the_app_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uvicorn

    started: dict[str, object] = {}
    monkeypatch.setattr(
        uvicorn, "run", lambda target, **options: started.update(target=target, **options)
    )
    monkeypatch.setenv("API_PORT", "9001")

    result = runner.invoke(app, ["api"])

    assert result.exit_code == 0, result.output
    assert started == {
        "target": "lineageheal.api.app:create_app",
        "factory": True,
        "host": "127.0.0.1",
        "port": 9001,
        "reload": False,
    }


def test_the_openapi_schema_command_prints_the_documented_api() -> None:
    import json

    result = runner.invoke(app, ["dev", "openapi-schema"])

    assert result.exit_code == 0, result.output
    assert "/me" in json.loads(result.stdout)["paths"]
