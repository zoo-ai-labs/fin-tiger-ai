from urllib.parse import urlsplit
from typing import Literal
from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENT_",
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
    )
    environment: str = "dev"
    question_locale: Literal["en", "zh"] = "en"
    demo_mode: bool = False
    input_guard_enabled: bool = True
    unknown_fallback_enabled: bool = True
    reader_dsn: SecretStr
    session_dsn: SecretStr
    api_keys: dict[str, str] = Field(default_factory=lambda: {"dev-local-key-change-me": "demo"})
    ready_key: SecretStr = SecretStr("dev-ready-key-change-me")
    model_mode: str = "mock"
    router_protocol: Literal["typesafe", "openai"] = "typesafe"
    router_trust_env: bool = False
    router_base_url: str = ""
    reasoner_base_url: str = ""
    router_model_id: str = ""
    reasoner_model_id: str = ""
    router_api_key: SecretStr = SecretStr("")
    reasoner_api_key: SecretStr = SecretStr("")
    model_allowed_hosts: list[str] = Field(default_factory=list)
    reasoner_reasoning_effort: Literal["low", "high", "max"] = "low"
    router_max_tokens: int = Field(default=2048, ge=128, le=16384)
    reasoner_max_tokens: int = Field(default=2048, ge=128, le=16384)
    request_timeout: float = Field(default=45, gt=0, le=120)
    model_timeout: float = Field(default=12, gt=0, le=30)
    router_timeout: float = Field(default=3, gt=0, le=10)
    network_retries: int = Field(default=2, ge=0, le=2)
    json_retries: int = Field(default=2, ge=0, le=2)
    sql_timeout_ms: int = Field(default=3000, ge=100, le=10000)
    data_max_age_hours: int = Field(default=24, ge=1, le=72)
    # Only controls expiry; missing, revoked and future snapshots remain invalid.
    snapshot_freshness_check_enabled: bool = True
    max_tool_calls: int = Field(default=4, ge=1, le=4)
    principal_rate_per_minute: int = Field(default=120, ge=1)
    ip_rate_per_minute: int = Field(default=60, ge=1)
    minimum_closes: int = Field(default=20, ge=1, le=1000)
    # The boolean switch is authoritative when provided. Keep RAG_MODE as a
    # compatible alias for existing evaluation/deployment configurations.
    rag_optimization_enabled: bool | None = None
    rag_mode: Literal["baseline", "optimized"] = "baseline"
    rag_candidate_limit: int = Field(default=20, ge=5, le=100)
    rag_min_style_similarity: float = Field(default=0.35, ge=0, le=1, allow_inf_nan=False)
    rag_min_cosine_similarity: float = Field(default=-1, ge=-1, le=1, allow_inf_nan=False)
    log_dir: str = "logs"
    langfuse_enabled: bool = False
    langfuse_capture_content: bool = False
    langfuse_experiments_enabled: bool = False
    langfuse_comparison_group: str = Field(default="manual", min_length=1, max_length=100)
    langfuse_content_max_chars: int = Field(default=200000, ge=1000, le=1000000)
    langfuse_host: str = Field(
        default="https://cloud.langfuse.com",
        validation_alias=AliasChoices(
            "AGENT_LANGFUSE_HOST", "AGENT_LANGFUSE_BASE_URL", "LANGFUSE_BASE_URL", "LANGFUSE_HOST"
        ),
    )
    langfuse_public_key: str = Field(
        default="", validation_alias=AliasChoices("AGENT_LANGFUSE_PUBLIC_KEY", "LANGFUSE_PUBLIC_KEY")
    )
    langfuse_secret_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("AGENT_LANGFUSE_SECRET_KEY", "LANGFUSE_SECRET_KEY"),
    )

    @model_validator(mode="after")
    def validate_deployment(self):
        if self.rag_optimization_enabled is None:
            self.rag_optimization_enabled = self.rag_mode == "optimized"
        self.rag_mode = "optimized" if self.rag_optimization_enabled else "baseline"
        # Switching the input guard back on must restore the protected unknown
        # path, even if a previous demo left UNKNOWN_FALLBACK_ENABLED=false in .env.
        if self.input_guard_enabled:
            self.unknown_fallback_enabled = True
        if not self.unknown_fallback_enabled and not (
            self.environment == "dev" and self.demo_mode and not self.input_guard_enabled
        ):
            raise ValueError(
                "disabling unknown fallback requires dev, demo_mode=true and input_guard_enabled=false"
            )
        if self.demo_mode and self.environment != "dev":
            raise ValueError("demo_mode is only allowed in the dev environment")
        if not self.input_guard_enabled and not (self.demo_mode and self.environment == "dev"):
            raise ValueError("disabling InputGuard requires environment=dev and demo_mode=true")
        if self.langfuse_enabled:
            if not self.langfuse_public_key or not self.langfuse_secret_key.get_secret_value():
                raise ValueError("enabled Langfuse requires public and secret keys")
            endpoint = urlsplit(self.langfuse_host)
            if (
                endpoint.scheme not in {"https", "http"}
                or not endpoint.hostname
                or endpoint.username
                or endpoint.password
                or endpoint.query
                or endpoint.fragment
            ):
                raise ValueError("Langfuse requires a valid HTTP(S) base URL without credentials")
        if self.langfuse_experiments_enabled and not (self.langfuse_enabled and self.langfuse_capture_content):
            raise ValueError("Langfuse experiments require enabled tracing and content capture")
        if self.model_mode not in {"mock", "live"}:
            raise ValueError("model_mode must be mock or live")
        if self.router_model_id.lower().rsplit("/", 1)[-1].startswith("glm-5.3"):
            raise ValueError("GLM-5.3 is interpretation-only; configure Jev for route and plan decisions")
        if self.model_mode == "live":
            for base, model, key in [
                (self.router_base_url, self.router_model_id, self.router_api_key),
                (self.reasoner_base_url, self.reasoner_model_id, self.reasoner_api_key),
            ]:
                u = urlsplit(base)
                if (
                    u.scheme != "https"
                    or u.hostname not in self.model_allowed_hosts
                    or u.username
                    or u.query
                    or u.fragment
                ):
                    raise ValueError("model endpoint must be an explicitly approved HTTPS host")
                if not model or not key.get_secret_value():
                    raise ValueError("live model identity and credentials required")
        if not self.api_keys or any(not key or not principal for key, principal in self.api_keys.items()):
            raise ValueError("API identity mapping required")
        if self.environment == "prod":
            if self.model_mode != "live" or any(k.startswith("dev-") for k in self.api_keys):
                raise ValueError("production cannot use mock models or default credentials")
            users = [urlsplit(d.get_secret_value()).username for d in [self.reader_dsn, self.session_dsn]]
            if len(set(users)) != 2 or None in users:
                raise ValueError("production requires separate runtime database logins")
        return self
