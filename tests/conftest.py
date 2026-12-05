"""Shared pytest configuration.

Tests are marked by the directory they live in, so the markers in the style guide
(unit, integration, e2e, and dbt for the tests that run real dbt builds) never depend on
someone remembering to add a decorator.
"""

from collections.abc import Iterator

import pytest
import structlog

from lineageheal.core.settings import Settings, get_settings

_LAYERS = ("unit", "integration", "e2e")

# Every environment variable Settings reads. Cleared for each test so results never
# depend on what a developer has exported in their shell.
_SETTINGS_VARIABLES = (
    "LOG_LEVEL",
    "LOG_FORMAT",
    "RAW_ZONE_BACKEND",
    "RAW_ZONE_DIR",
    "INGEST_MIN_INTERVAL_SECONDS",
    "DATABASE_URL",
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "GEMINI_MODEL",
    "GEMINI_LIGHT_MODEL",
    "GROQ_MODEL",
    "GEMINI_REQUESTS_PER_MINUTE",
    "GROQ_REQUESTS_PER_MINUTE",
    "R2_ACCOUNT_ID",
    "R2_ACCESS_KEY_ID",
    "R2_SECRET_ACCESS_KEY",
    "R2_BUCKET",
    "API_HOST",
    "API_PORT",
    "API_CORS_ORIGINS",
    "API_PUBLIC_URL",
    "DASHBOARD_URL",
    "SESSION_COOKIE_SAMESITE",
    "GITHUB_OAUTH_CLIENT_ID",
    "GITHUB_OAUTH_CLIENT_SECRET",
    "SESSION_SECRET",
    "APPROVER_GITHUB_LOGINS",
    # GitHub Actions sets GITHUB_REPOSITORY itself, so a test must never inherit it.
    "GITHUB_REPOSITORY",
    "GITHUB_BASE_BRANCH",
    "GITHUB_APP_ID",
    "GITHUB_APP_PRIVATE_KEY",
    "GITHUB_APP_INSTALLATION_ID",
)


@pytest.fixture(autouse=True)
def _reset_structlog() -> Iterator[None]:
    """Undo any logging configuration a test applied.

    configure_logging binds structlog to the current stderr. Under pytest that is a
    temporary capture object, closed after the test, which would break later tests
    that log.
    """
    yield
    structlog.reset_defaults()


@pytest.fixture(autouse=True)
def _clean_settings_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove all settings variables from the process environment for this test."""
    # Every field, not only the listed ones: importing dbt loads the .env in the working folder
    # into the process, so a setting missing from the list would reach tests from a real .env.
    for name in {*_SETTINGS_VARIABLES, *(field.upper() for field in Settings.model_fields)}:
        monkeypatch.delenv(name, raising=False)
    # A developer's own .env sets real values (a database URL, API keys). Tests that run from
    # the repository root would read it and could act on the real services it points at.
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    get_settings.cache_clear()  # tests of code using get_settings() must see fresh values


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Apply the layer marker that matches each test's top-level directory under tests/."""
    for item in items:
        parts = item.path.parts
        for layer in _LAYERS:
            if layer in parts:
                item.add_marker(getattr(pytest.mark, layer))
                break
        if "dbt" in parts:
            item.add_marker(pytest.mark.dbt)
