from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Request
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

_BACKEND_DIR = Path(__file__).resolve().parents[2]

# Official DeepSeek OpenAI-compatible endpoint (api-docs.deepseek.com).
# ``deepseek-flash`` is the documented model id served by
# DeepSeek-V4.1-Flash-1017. Both are defaults only: every value can be
# overridden from the environment without code changes.
DEFAULT_AI_PROVIDER = "deepseek"
DEFAULT_AI_BASE_URL = "https://api.deepseek.com"
DEFAULT_AI_MODEL = "deepseek-flash"

# DeepSeek is only allowed when local/test configuration explicitly
# selects it. Staging and production always require explicit OpenAI.
NON_PRODUCTION_ENVIRONMENTS = frozenset(
    {"development", "dev", "test", "testing"}
)
DEFAULT_DATABASE_URL = "sqlite:///./aihub_dev.db"
POSTGRES_DRIVER = "postgresql+psycopg"
OPENAI_PROVIDER_NAME = "openai"
OPENAI_BASE_URL_HOST = "api.openai.com"


class ProductionProviderConfigError(RuntimeError):
    """Production AI configuration does not resolve to OpenAI.

    The message is deliberately fixed: validation must never echo
    environment values, model names, URLs, or API keys into logs.
    """


class DatabaseConfigError(RuntimeError):
    """Database configuration is not valid for the selected environment.

    Messages are deliberately fixed and never include connection strings,
    credentials, hosts, or driver exception details.
    """


def normalize_database_url(value: str) -> str:
    """Return a SQLAlchemy URL with the supported driver applied.

    SQLite is returned unchanged. PostgreSQL URLs without a driver, or
    with the legacy ``postgresql``/``postgres`` names, are normalized to
    psycopg 3 (`postgresql+psycopg`). Unsupported drivers and schemes are
    rejected. Error messages never include the connection string.
    """
    raw = (value or "").strip()
    if not raw:
        raise DatabaseConfigError("DATABASE_URL must not be empty.")
    try:
        parsed = make_url(raw)
    except Exception:
        raise DatabaseConfigError(
            "DATABASE_URL is not a valid SQLAlchemy database URL."
        ) from None

    backend = parsed.get_backend_name()
    if backend == "sqlite":
        return raw
    if backend in {"postgresql", "postgres"}:
        if parsed.drivername in {"postgresql", "postgres"}:
            parsed = parsed.set(drivername=POSTGRES_DRIVER)
        elif parsed.drivername != POSTGRES_DRIVER:
            raise DatabaseConfigError(
                "PostgreSQL DATABASE_URL must use the psycopg 3 driver "
                "(postgresql+psycopg://)."
            )
        return parsed.render_as_string(hide_password=False)

    raise DatabaseConfigError("DATABASE_URL must use SQLite or PostgreSQL.")


class Settings(BaseSettings):
    """Central configuration, loaded from environment variables / .env.

    Works whether the process runs from `backend/` or the repo root:
    both locations are checked for an `.env` file. Paths are anchored
    to this file so loading is independent of the working directory.
    """

    model_config = SettingsConfigDict(
        env_file=(str(_BACKEND_DIR / ".env"), str(_BACKEND_DIR.parent / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    app_name: str = "AI Hub API"
    app_version: str = "0.1.0"
    environment: str = "development"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"
    cors_origins: list[str] = ["http://localhost:3000"]
    log_level: str = "INFO"

    # Database (docs/05_Database_Design.md: PostgreSQL via Supabase).
    # Local development defaults to a gitignored SQLite file; staging and
    # production require an explicit Supabase PostgreSQL URL using the
    # psycopg 3 driver. ``repr=False`` keeps the password out of
    # accidental configuration dumps/logs.
    database_url: str = Field(default=DEFAULT_DATABASE_URL, repr=False)
    # Test/dev-only SQLite transaction mode: explicit BEGIN and reliable
    # SAVEPOINT rollback for concurrency tests. Disabled by default so
    # unrelated domains retain normal pysqlite behaviour. PostgreSQL
    # transaction/row-lock behaviour is unaffected.
    sqlite_explicit_transactions: bool = False

    # Supabase (Authentication + PostgreSQL + Storage) — introduced in
    # Phase 1. All fields are optional: local development works without
    # a Supabase project; protected endpoints simply cannot validate
    # tokens until `supabase_jwt_secret` is configured.
    supabase_url: str = ""
    supabase_anon_key: str = ""
    supabase_jwt_secret: str = Field(default="", repr=False)
    # Optional override for the Supabase JWKS endpoint. Defaults to
    # {supabase_url}/auth/v1/.well-known/jwks.json when unset.
    supabase_jwks_url: str = ""

    # OpenAI-compatible AI provider (shared by every assistant).
    #
    # DeepSeek is the default and the API key is read from the
    # environment only. ``repr=False`` keeps the key out of accidental
    # configuration dumps/logs. Legacy OPENAI_* names remain accepted as
    # fallbacks so existing local `.env` files keep working; the
    # AI_*/DEEPSEEK_* names take precedence.
    ai_provider: str = Field(
        default=DEFAULT_AI_PROVIDER,
        validation_alias=AliasChoices("AI_PROVIDER", "ai_provider"),
    )
    ai_api_key: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices(
            "AI_API_KEY",
            "DEEPSEEK_API_KEY",
            "OPENAI_API_KEY",
            "ai_api_key",
            "deepseek_api_key",
            "openai_api_key",
        ),
    )
    ai_base_url: str = Field(
        default=DEFAULT_AI_BASE_URL,
        validation_alias=AliasChoices(
            "AI_BASE_URL",
            "DEEPSEEK_BASE_URL",
            "OPENAI_BASE_URL",
            "ai_base_url",
            "deepseek_base_url",
            "openai_base_url",
        ),
    )
    ai_model: str = Field(
        default=DEFAULT_AI_MODEL,
        validation_alias=AliasChoices(
            "AI_MODEL",
            "DEEPSEEK_MODEL",
            "OPENAI_MODEL",
            "ai_model",
            "deepseek_model",
            "openai_model",
        ),
    )
    ai_timeout_seconds: float = Field(
        default=60.0,
        validation_alias=AliasChoices(
            "AI_TIMEOUT_SECONDS",
            "OPENAI_TIMEOUT_SECONDS",
            "ai_timeout_seconds",
            "openai_timeout_seconds",
        ),
    )
    # DeepSeek enables thinking mode by default, where ``temperature`` is
    # ignored. ``None`` means "provider default"; an explicit true/false
    # sends ``thinking`` in the request. When unset, thinking is disabled
    # automatically for DeepSeek so per-assistant temperature applies.
    ai_thinking: bool | None = Field(
        default=None,
        validation_alias=AliasChoices("AI_THINKING", "ai_thinking"),
    )
    # Optional DeepSeek reasoning effort (low/high/max); only sent when
    # thinking is enabled.
    ai_reasoning_effort: str = Field(
        default="",
        validation_alias=AliasChoices(
            "AI_REASONING_EFFORT", "ai_reasoning_effort"
        ),
    )
    # Deployment safeguard: when enabled, OpenAI is mandatory regardless
    # of ENVIRONMENT. Local development leaves this disabled.
    ai_deployment: bool = Field(
        default=False,
        validation_alias=AliasChoices("AI_DEPLOYMENT", "ai_deployment"),
    )

    # Optional per-assistant model overrides. Both fall back to AI_MODEL,
    # so changing the provider model is a single environment change.
    resume_ats_model: str = Field(
        default="",
        validation_alias=AliasChoices("RESUME_ATS_MODEL", "resume_ats_model"),
    )
    support_model: str = Field(
        default="",
        validation_alias=AliasChoices("SUPPORT_MODEL", "support_model"),
    )

    # Upload limits (resume_ats domain).
    max_upload_size_mb: int = 5

    # Job discovery (job_discovery domain). All values are optional
    # operational limits; none are secrets. Connectors are not registered
    # in Phase 1, so these settings primarily bound future fetches and
    # manual scans.
    job_discovery_user_agent: str = "AIHubJobDiscovery/1.0"
    job_discovery_http_timeout_seconds: float = Field(
        default=20.0, gt=0, le=120
    )
    job_discovery_dns_timeout_seconds: float = Field(
        default=5.0, gt=0, le=30
    )
    job_discovery_connect_timeout_seconds: float = Field(
        default=10.0, gt=0, le=60
    )
    job_discovery_total_timeout_seconds: float = Field(
        default=60.0, gt=0, le=300
    )
    job_discovery_max_dns_addresses: int = Field(
        default=8, ge=1, le=32
    )
    job_discovery_max_connection_attempts: int = Field(
        default=8, ge=1, le=32
    )
    job_discovery_max_postings_per_source: int = Field(
        default=500, ge=1, le=5000
    )
    job_discovery_max_postings_per_scan: int = Field(
        default=5000, ge=1, le=20000
    )
    job_discovery_max_metadata_entries: int = Field(
        default=100, ge=1, le=1000
    )
    job_discovery_max_metadata_depth: int = Field(
        default=4, ge=1, le=10
    )
    job_discovery_max_metadata_bytes: int = Field(
        default=10000, ge=256, le=10000
    )
    job_discovery_max_raw_description_chars: int = Field(
        default=1_000_000, ge=20000, le=5_000_000
    )
    job_discovery_max_description_chars: int = Field(
        default=20000, ge=1000, le=100000
    )
    job_discovery_manual_scan_cooldown_seconds: int = Field(
        default=300, ge=0, le=86400
    )
    job_discovery_max_sources_per_scan: int = Field(
        default=25, ge=1, le=200
    )
    job_discovery_max_redirects: int = Field(default=3, ge=0, le=10)
    job_discovery_max_response_bytes: int = Field(
        default=5_000_000, ge=1024, le=50_000_000
    )
    job_discovery_max_encoded_response_bytes: int = Field(
        default=5_000_000, ge=1024, le=50_000_000
    )
    job_discovery_max_decoded_response_bytes: int = Field(
        default=5_000_000, ge=1024, le=50_000_000
    )
    job_discovery_scan_budget_seconds: float = Field(
        default=300.0, gt=0, le=3600
    )
    job_discovery_source_budget_seconds: float = Field(
        default=60.0, gt=0, le=600
    )
    job_discovery_provider_requests_per_second: float = Field(
        default=1.0, gt=0, le=100
    )
    job_discovery_provider_burst: int = Field(default=1, ge=1, le=100)
    job_discovery_provider_max_retries: int = Field(
        default=2, ge=0, le=10
    )
    job_discovery_provider_backoff_base_seconds: float = Field(
        default=0.5, ge=0, le=60
    )
    job_discovery_provider_backoff_max_seconds: float = Field(
        default=5.0, ge=0, le=300
    )
    job_discovery_provider_circuit_failure_threshold: int = Field(
        default=5, ge=1, le=100
    )
    job_discovery_provider_circuit_reset_seconds: float = Field(
        default=60.0, gt=0, le=3600
    )

    @property
    def sqlalchemy_database_url(self) -> str:
        """The database URL with the configured driver normalized."""
        return normalize_database_url(self.database_url)

    @property
    def ai_provider_name(self) -> str:
        """Registry name for the configured OpenAI-compatible provider."""
        return (self.ai_provider or "").strip() or DEFAULT_AI_PROVIDER

    @property
    def resume_model(self) -> str:
        return (self.resume_ats_model or self.ai_model).strip() or DEFAULT_AI_MODEL

    @property
    def support_model_name(self) -> str:
        return (self.support_model or self.ai_model).strip() or DEFAULT_AI_MODEL

    @property
    def thinking_mode(self) -> bool | None:
        """Resolved thinking toggle for the configured provider.

        DeepSeek thinking mode is on by default server-side and ignores
        temperature. Auto-disabling it keeps the per-assistant
        temperature settings meaningful while leaving other
        OpenAI-compatible providers untouched.
        """
        if self.ai_thinking is not None:
            return self.ai_thinking
        if (
            self.ai_provider_name.lower() == "deepseek"
            or "deepseek" in self.ai_base_url.lower()
        ):
            return False
        return None

    @property
    def reasoning_effort(self) -> str | None:
        effort = (self.ai_reasoning_effort or "").strip().lower()
        return effort or None

    # Backwards-compatible read-only aliases for older call sites.
    @property
    def openai_api_key(self) -> str:
        return self.ai_api_key

    @property
    def openai_model(self) -> str:
        return self.ai_model

    @property
    def openai_base_url(self) -> str:
        return self.ai_base_url

    @property
    def openai_timeout_seconds(self) -> float:
        return self.ai_timeout_seconds


def _openai_config_is_valid(settings: Settings) -> bool:
    try:
        base_url = urlparse(settings.ai_base_url.strip())
        base_url_port = base_url.port
    except ValueError:
        return False

    return (
        settings.ai_provider_name.strip().lower() == OPENAI_PROVIDER_NAME
        and base_url.scheme == "https"
        and base_url.hostname == OPENAI_BASE_URL_HOST
        and base_url_port in (None, 443)
        and not base_url.username
        and not base_url.password
        and all(
            model.strip() and "deepseek" not in model.strip().lower()
            for model in (
                settings.ai_model,
                settings.resume_model,
                settings.support_model_name,
            )
        )
    )


def validate_production_ai_config(settings: Settings) -> None:
    """Fail fast unless provider configuration is explicit and safe.

    Outside an explicit local/test environment, AI_DEPLOYMENT=true is
    required. Deployment mode always requires OpenAI regardless of
    ENVIRONMENT. An API key also requires AI_PROVIDER, AI_BASE_URL, and
    AI_MODEL to be explicitly configured. There is no implicit DeepSeek
    fallback. Explicit DeepSeek is allowed only in explicit local/test
    environments when AI_DEPLOYMENT is disabled.

    The error messages are fixed and never include configuration values.
    """
    environment = settings.environment.strip().lower()
    environment_is_explicit = "environment" in settings.model_fields_set
    local_environment = (
        environment_is_explicit and environment in NON_PRODUCTION_ENVIRONMENTS
    )

    if not local_environment and not settings.ai_deployment:
        raise ProductionProviderConfigError(
            "AI_DEPLOYMENT=true is required outside explicit local/test "
            "environments."
        )

    if not settings.ai_api_key:
        return

    required_fields = {"ai_provider", "ai_base_url", "ai_model"}
    missing = required_fields - settings.model_fields_set
    values_are_present = all(
        (
            settings.ai_provider.strip(),
            settings.ai_base_url.strip(),
            settings.ai_model.strip(),
        )
    )
    if missing or not values_are_present:
        raise ProductionProviderConfigError(
            "AI provider configuration is incomplete. Set AI_PROVIDER, "
            "AI_BASE_URL, and AI_MODEL explicitly. Local environments may "
            "use explicit DeepSeek or OpenAI configuration; staging and "
            "production must use OpenAI."
        )

    if settings.ai_deployment:
        if not _openai_config_is_valid(settings):
            raise ProductionProviderConfigError(
                "AI_DEPLOYMENT=true requires explicit OpenAI configuration. "
                "Check AI_PROVIDER, AI_BASE_URL, AI_MODEL, "
                "RESUME_ATS_MODEL, and SUPPORT_MODEL."
            )
        return

    if local_environment:
        if (
            settings.ai_provider_name.strip().lower() == OPENAI_PROVIDER_NAME
            and not _openai_config_is_valid(settings)
        ):
            raise ProductionProviderConfigError(
                "OpenAI configuration is invalid. Check AI_BASE_URL, "
                "AI_MODEL, RESUME_ATS_MODEL, and SUPPORT_MODEL."
            )
        return

    if not _openai_config_is_valid(settings):
        raise ProductionProviderConfigError(
            "Staging and production must use OpenAI. Check AI_PROVIDER, "
            "AI_BASE_URL, AI_MODEL, RESUME_ATS_MODEL, and SUPPORT_MODEL."
        )


def validate_database_config(settings: Settings) -> None:
    """Fail fast when a deployment environment is backed by SQLite.

    Explicit local/test environments may use SQLite without deployment
    mode. Deployment mode, staging, production, and an unspecified
    environment require an explicit Supabase PostgreSQL URL using the
    psycopg 3 driver. The error message is fixed and never echoes the
    connection string or credentials.
    """
    url = settings.sqlalchemy_database_url
    environment = settings.environment.strip().lower()
    local_environment = (
        "environment" in settings.model_fields_set
        and environment in NON_PRODUCTION_ENVIRONMENTS
    )
    deployment_like = settings.ai_deployment or not local_environment
    if deployment_like and not url.startswith(f"{POSTGRES_DRIVER}://"):
        raise DatabaseConfigError(
            "Deployment environments require DATABASE_URL to be an explicit "
            "Supabase PostgreSQL URL using the psycopg 3 driver "
            "(postgresql+psycopg://)."
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


def get_app_settings(request: Request) -> Settings:
    """FastAPI dependency: the settings instance bound to the app.

    Returns the exact Settings object the app factory was built with
    (see `app/main.py`), so tests and multi-environment setups get the
    intended configuration instead of a process-wide cached default.
    """
    return request.app.state.settings
