from datetime import date
from pathlib import Path
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class EtlSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ETL_", env_file=".env", extra="ignore")
    database_dsn: SecretStr
    sync_enabled: bool = True
    source_mode: str = "mock"
    mock_fixture_path: Path | None = None
    allow_live_dune: bool = False
    live_not_before: date = date(2026, 11, 12)
    dune_api_key: SecretStr | None = None
    dune_query_ids: dict[str, int] = Field(default_factory=dict)
    dune_sql_hash: str = ""
    page_size: int = Field(default=100, ge=1, le=1000)
    max_pages: int = Field(default=1000, ge=1, le=10000)
    batch_timeout: int = Field(default=1200, ge=1, le=7200)
    metric_version: str = "mock-metrics-v1"
    feature_version: str = "behavior16-log-z-v1"

    @model_validator(mode="after")
    def mode_valid(self):
        if self.source_mode not in {"mock", "dune"}:
            raise ValueError("source_mode must be mock or dune")
        return self

    def require_live_enabled(self, today: date | None = None):
        # A calendar date is never an automatic switch: an operator must also opt in.
        if (
            not self.allow_live_dune
            or (today or date.today()) < self.live_not_before
            or not self.dune_api_key
            or not self.dune_sql_hash
            or not self.dune_query_ids.get("wallet_metrics")
        ):
            raise ValueError("live Dune is gated; explicit opt-in, date, key, query and SQL hash required")
