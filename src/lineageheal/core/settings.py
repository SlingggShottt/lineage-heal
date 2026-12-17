"""Typed application settings.

This is the only module that reads configuration from the environment. Everything
else receives a `Settings` object (or a value taken from one), which keeps secrets
out of call sites and makes configuration easy to fake in tests.

A variable exported in the shell wins over the same one in `.env` (D-105). The `.env` file and
every relative path are taken from the repository root, not from the folder a command runs in,
so the command line and Dagster (which `make dagster` starts in `dagster_home/`) always mean the
same files.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from lineageheal.core.errors import ConfigurationError

# The checkout, or /app in the container: src/lineageheal/core/ is three levels below it.
REPO_ROOT = Path(__file__).resolve().parents[3]


class R2Credentials(BaseModel):
    """Everything needed to talk to the Cloudflare R2 raw zone."""

    model_config = ConfigDict(frozen=True)

    account_id: str
    access_key_id: SecretStr
    secret_access_key: SecretStr
    bucket: str

    @property
    def endpoint_url(self) -> str:
        """The S3-compatible endpoint for this account."""
        return f"https://{self.account_id}.r2.cloudflarestorage.com"


class Settings(BaseSettings):
    """Configuration loaded from environment variables and an optional `.env` file.

    Credentials are optional here because each command needs only some of them; use
    the accessor for the service you need (for example `r2_credentials`) to fail
    with a clear message when something is missing.
    """

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        extra="ignore",  # .env also holds variables for services not built yet
        # .env.example ships blank values; treat them as unset rather than as "".
        env_ignore_empty=True,
    )

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # Console output is readable while developing; JSON is for CI logs.
    log_format: Literal["console", "json"] = "console"

    # "local" is the safe default so nothing reaches the shared bucket by accident;
    # the scheduled pipeline and the demo set "r2" explicitly.
    raw_zone_backend: Literal["local", "r2"] = "local"
    raw_zone_dir: Path = Path(".data/raw")

    # Where dbt's dev and bench DuckDB files live (DBT_DATA_DIR in dbt/profiles.yml). Dagster
    # passes it to dbt, so a demo that exports its own folder builds its own warehouse.
    dbt_data_dir: Path = Path(".data")

    # The DuckDB file the Investigator's data tools read, always read-only. By default the dev
    # target's file in DBT_DATA_DIR, so the agents read the warehouse dbt built; the benchmark
    # points it at the sandbox it is replaying in.
    warehouse_path: Path = Field(
        default_factory=lambda data: Path(data["dbt_data_dir"]) / "dev.duckdb"
    )

    # Where the API reads runbooks from for the dashboard's runbooks screen. A folder that is
    # missing makes the list empty instead of failing, since the API host may not ship docs.
    runbooks_dir: Path = Path("docs/runbooks")

    # The benchmark's results and scratch sandboxes, and where it reads clean raw files from
    # (read only; the raw zone itself is never written, FR-BEN-02). The source defaults to
    # RAW_ZONE_DIR.
    bench_dir: Path = Path(".data/bench")
    bench_source_raw_zone: Path | None = None

    # Gap between requests to a source site (FR-ING-10). Raise it if a source pushes back.
    ingest_min_interval_seconds: float = Field(default=3.0, ge=0)

    # Postgres for application state. Optional: without it ingestion still runs and simply
    # keeps no log. A secret, because the URL carries the password.
    database_url: SecretStr | None = None

    # LLM providers. Keys are secrets and optional here, so
    # commands that never call a model run without them. Model IDs are configuration, not code:
    # a retired model is fixed in .env, not by a release. Per-minute rates sit below the free
    # tiers' documented limits (docs/techstack.md) so the client limiter, not a 429, paces calls.
    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.5-flash"
    gemini_light_model: str = "gemini-3.1-flash-lite"
    groq_model: str = "openai/gpt-oss-120b"
    # The free variant of the model Groq serves, so a call that falls back to OpenRouter is
    # answered by the same model (D-117).
    openrouter_model: str = "openai/gpt-oss-120b:free"
    gemini_requests_per_minute: float = Field(default=10.0, gt=0)
    groq_requests_per_minute: float = Field(default=20.0, gt=0)
    # OpenRouter's free models allow 20 a minute per account, and 50 a day (1,000 once $10 of
    # credit has ever been bought), counted per UTC day.
    openrouter_requests_per_minute: float = Field(default=18.0, gt=0)
    # Tokens a provider allows per minute, which the client paces calls by (LH-129); 0 means no
    # pacing. Groq's free tier allowed 8,000 for openai/gpt-oss-120b. Gemini's limits differ by
    # project and are shown in AI Studio, so it is not paced unless set.
    gemini_tokens_per_minute: int = Field(default=0, ge=0)
    groq_tokens_per_minute: int = Field(default=8000, ge=0)
    openrouter_tokens_per_minute: int = Field(default=0, ge=0)
    # Which provider to try first. A provider with no key is left out, so one key is enough.
    llm_provider_order: str = "gemini,groq,openrouter"
    # How long a struggling provider may hold a call up before the next one is tried (LH-114): one
    # request may wait this long for an answer, a provider is retried for at most the deadline,
    # and one that failed all its attempts is passed over for the cooldown.
    llm_attempt_timeout_seconds: float = Field(default=30.0, gt=0)
    llm_call_deadline_seconds: float = Field(default=60.0, gt=0)
    llm_cooldown_seconds: float = Field(default=60.0, ge=0)

    # What one investigation may spend (FR-INV-05). The call limit includes the final answer;
    # twelve fits a few minutes of the free tiers' per-minute limits. The seconds leave out time
    # the client waits for a provider's quota (LH-145).
    investigator_max_llm_calls: int = Field(default=12, ge=2)
    investigator_max_seconds: float = Field(default=240.0, gt=0)
    investigator_confidence_threshold: float = Field(default=0.8, gt=0, le=1)

    # What one proposed patch may be (FR-FIX-01). The call limit is the first answer plus the
    # corrections a rejected answer is sent back for; sandbox retries are counted separately.
    fixer_max_llm_calls: int = Field(default=2, ge=1)
    fixer_max_files: int = Field(default=4, ge=1)
    fixer_max_changed_lines: int = Field(default=120, ge=1)
    # The largest Fixer prompt, in estimated tokens (LH-126). Groq's free tier refuses any single
    # request above 8,000 tokens a minute, and this leaves room under that for the reply.
    fixer_max_prompt_tokens: int = Field(default=6000, ge=500)
    # Patches tried in the sandbox before giving up (FR-FIX-03); a failed one's output goes back
    # to the model. One `dbt build` may run this long before it is stopped.
    fixer_max_attempts: int = Field(default=2, ge=1)
    sandbox_timeout_seconds: float = Field(default=600.0, gt=0)

    # Embeddings run locally (D-06). The stored vectors are only comparable with ones from the
    # same model, so the name is recorded with each chunk and a changed setting re-indexes.
    # The knowledge tables hold 384-dimension vectors, so the model must produce that many.
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    # fastembed would otherwise download the model into the system temp folder on every reboot.
    embedding_cache_dir: Path = Path(".data/models")

    r2_account_id: str | None = None
    r2_access_key_id: SecretStr | None = None
    r2_secret_access_key: SecretStr | None = None
    r2_bucket: str | None = None

    # The LineageHeal GitHub App: the bot that opens branches, pull requests and issues. The
    # private key is a PEM, which a .env file holds on one line with `\n` for each newline.
    github_app_id: str | None = None
    github_app_private_key: SecretStr | None = None
    github_app_installation_id: str | None = None
    # The repository the bot works in, as `owner/name`, and the branch fixes are proposed against.
    github_repository: str | None = Field(default=None, pattern=r"^[\w.-]+/[\w.-]+$")
    github_base_branch: str = "main"

    # The HTTP API. Origins are comma-separated and need to list the dashboard's own origin,
    # because sign-in uses a cookie and a wildcard cannot be combined with one.
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    api_cors_origins: str = "http://localhost:5173"
    # Where the API is reached from a browser and where the dashboard lives. The first fixes the
    # sign-in callback URL (it must equal the one registered on the GitHub App) and whether the
    # session cookie is marked Secure; the second is where sign-in sends the browser afterwards.
    api_public_url: str = "http://localhost:8000"
    dashboard_url: str = "http://localhost:5173"
    # Lax suits a dashboard and API served from one origin (a dev proxy locally, a proxy on the
    # dashboard host in production). "none" is for two sites and many browsers block it.
    session_cookie_samesite: Literal["lax", "strict", "none"] = "lax"

    # Dashboard sign-in through the GitHub App's user authorisation (FR-API-02). The secret
    # encrypts stored GitHub tokens, so it must be long and random: `openssl rand -hex 32`.
    github_oauth_client_id: str | None = None
    github_oauth_client_secret: SecretStr | None = None
    session_secret: SecretStr | None = None
    # Comma-separated GitHub logins that may approve, reject and trigger actions (FR-REV-03).
    approver_github_logins: str = ""

    @property
    def approver_logins(self) -> frozenset[str]:
        """The approver logins, lower-cased because GitHub treats logins case-insensitively."""
        return frozenset(
            login.strip().lower()
            for login in self.approver_github_logins.split(",")
            if login.strip()
        )

    @model_validator(mode="after")
    def _anchor_relative_paths(self) -> Self:
        """Make every relative path relative to the repository root rather than to the cwd."""
        for name in type(self).model_fields:
            value = getattr(self, name)
            if isinstance(value, Path) and not value.is_absolute():
                setattr(self, name, REPO_ROOT / value)
        return self

    def require_database_url(self) -> str:
        """Return the database URL, or explain that it is not set.

        Raises:
            ConfigurationError: DATABASE_URL is not set. The message names the variable.
        """
        if self.database_url is None:
            raise ConfigurationError(
                "DATABASE_URL is not set; start Postgres with `make up` and set it in .env"
            )
        return self.database_url.get_secret_value()

    def r2_credentials(self) -> R2Credentials:
        """Return the R2 credentials, or explain exactly which variables are missing.

        Returns:
            The validated credentials.

        Raises:
            ConfigurationError: One or more R2 variables are unset. The message names
                the variables, never their values.
        """
        account_id = self.r2_account_id
        access_key_id = self.r2_access_key_id
        secret_access_key = self.r2_secret_access_key
        bucket = self.r2_bucket

        if (
            account_id is None
            or access_key_id is None
            or secret_access_key is None
            or bucket is None
        ):
            named = {
                "R2_ACCOUNT_ID": account_id,
                "R2_ACCESS_KEY_ID": access_key_id,
                "R2_SECRET_ACCESS_KEY": secret_access_key,
                "R2_BUCKET": bucket,
            }
            missing = [name for name, value in named.items() if value is None]
            raise ConfigurationError(f"Missing R2 settings: {', '.join(missing)}")

        return R2Credentials(
            account_id=account_id,
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
            bucket=bucket,
        )


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings, read once on first use."""
    return Settings()
