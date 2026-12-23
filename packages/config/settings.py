"""Strongly typed application configuration settings."""
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


_DEV_DEFAULT_SECRET = "aegiscode-dev-secret-key-32-chars-minimum-token-protection"
_ROOT_DIR = Path(__file__).resolve().parents[2]


def get_app_version() -> str:
    """Read canonical application version from VERSION file."""
    version_file = _ROOT_DIR / "VERSION"
    try:
        val = version_file.read_text(encoding="utf-8").strip()
        if val:
            return val
    except Exception:
        pass
    return "2.0.0"


def get_deployed_git_sha() -> Optional[str]:
    """Return non-sensitive commit SHA if provided by hosting environment or env."""
    for env_var in ("RENDER_GIT_COMMIT", "VERCEL_GIT_COMMIT_SHA", "GIT_SHA", "COMMIT_SHA"):
        val = os.environ.get(env_var, "").strip()
        if val:
            return val
    return None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application & Environment
    ENVIRONMENT: Literal["development", "test", "production"] = "development"
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    BACKEND_PORT: int = 8000
    FRONTEND_PORT: int = 3000
    BACKEND_URL: str = "http://localhost:8000"
    FRONTEND_URL: str = "http://localhost:3000"
    ALLOWED_ORIGINS: str = ""
    RUN_EMBEDDED_WORKER: bool = False

    # Security & Auth
    SECRET_KEY: str = Field(
        default=_DEV_DEFAULT_SECRET,
        validation_alias=AliasChoices("SECRET_KEY", "API_SECRET_KEY"),
    )
    JWT_SECRET_KEY: Optional[str] = None
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 1440
    ENCRYPTION_KEY: Optional[str] = None
    ENCRYPTION_KEY_PREVIOUS: Optional[str] = None
    ENCRYPTION_FALLBACK_KEYS: str = ""

    # MongoDB Atlas
    MONGODB_URI: str = "mongodb://localhost:27017"
    MONGODB_DATABASE: str = "aegiscode"
    MONGODB_MIN_POOL_SIZE: int = 5
    MONGODB_MAX_POOL_SIZE: int = 50

    # LLM Provider (Primary)
    MODEL_PROVIDER: str = "groq"  # groq | openai | gemini | anthropic | mock
    MODEL_NAME: str = "llama-3.3-70b-versatile"
    MODEL_API_KEY: str = ""
    MODEL_TEMPERATURE: float = 0.0
    MODEL_MAX_TOKENS: int = 4096
    MODEL_TIMEOUT_SECONDS: int = 60
    MODEL_MAX_RETRIES: int = 3
    MODEL_RETRY_DELAY_SECONDS: float = 2.0
    MODEL_MAX_TOKENS_PER_TASK: int = 100000

    # LLM Fallback Provider
    MODEL_FALLBACK_PROVIDER: Optional[str] = None
    MODEL_FALLBACK_API_KEY: Optional[str] = None
    MODEL_FALLBACK_NAME: Optional[str] = None

    # Coding Runtime (ADR-001: OpenHands primary)
    CODER_RUNTIME: Literal["openhands", "model_gateway"] = "openhands"
    CODER_RUNTIME_API_KEY: Optional[str] = None
    CODER_RUNTIME_MODEL: Optional[str] = None
    CODER_RUNTIME_TIMEOUT: int = 300
    CODER_RUNTIME_MAX_RETRIES: int = 3

    # Sandbox Execution
    SANDBOX_PROVIDER: Literal["local_process", "local_docker", "e2b"] = "local_process"
    SANDBOX_API_KEY: Optional[str] = None
    E2B_API_KEY: Optional[str] = None
    E2B_TEMPLATE: str = "base"
    SANDBOX_DOCKER_IMAGE: str = "python:3.12-slim"
    SANDBOX_TIMEOUT_SECONDS: int = 300
    SANDBOX_MAX_MEMORY_MB: int = 2048
    SANDBOX_MAX_CPU_CORES: int = 2
    SANDBOX_ALLOW_NETWORK: bool = Field(
        default=False,
        validation_alias=AliasChoices("SANDBOX_ALLOW_NETWORK", "SANDBOX_ALLOW_INTERNET"),
    )

    # GitHub App & Webhooks
    GITHUB_APP_ID: Optional[str] = None
    GITHUB_APP_SLUG: str = "aegiscode"
    GITHUB_CLIENT_ID: Optional[str] = None
    GITHUB_CLIENT_SECRET: Optional[str] = None
    GITHUB_WEBHOOK_SECRET: Optional[str] = None
    GITHUB_PRIVATE_KEY: Optional[str] = None
    GITHUB_CALLBACK_URL: Optional[str] = None
    GITHUB_WEBHOOK_URL: Optional[str] = None

    # Google OAuth
    GOOGLE_CLIENT_ID: Optional[str] = None
    GOOGLE_CLIENT_SECRET: Optional[str] = None

    # Policies & Guardrails
    REQUIRE_APPROVAL_FOR_COMMITS: bool = True
    REQUIRE_APPROVAL_FOR_PULL_REQUESTS: bool = True
    REQUIRE_APPROVAL_FOR_COMMANDS: bool = True
    MAX_REPAIR_ATTEMPTS: int = 3
    MAX_CRASH_RECOVERIES: int = 3
    MAX_TASK_DURATION_SECONDS: int = 1800

    # MCP Security
    MCP_ALLOWED_SERVERS: str = ""

    # Observability
    ERROR_TRACKING_DSN: Optional[str] = None
    ENABLE_OTEL: bool = False
    OTEL_EXPORTER_ENDPOINT: str = Field(
        default="",
        validation_alias=AliasChoices("OTEL_EXPORTER_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT"),
    )
    OTEL_SERVICE_NAME: str = "aegiscode-engine"

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"

    @property
    def is_test(self) -> bool:
        return self.ENVIRONMENT == "test"

    @property
    def resolved_jwt_secret(self) -> str:
        return self.JWT_SECRET_KEY or self.SECRET_KEY

    @property
    def resolved_sandbox_api_key(self) -> str:
        return (self.SANDBOX_API_KEY or self.E2B_API_KEY or "").strip()

    @property
    def resolved_coder_api_key(self) -> str:
        return (self.CODER_RUNTIME_API_KEY or self.MODEL_API_KEY or "").strip()

    @property
    def cors_origins(self) -> List[str]:
        origins: List[str] = []
        if self.FRONTEND_URL:
            cleaned_fe = self.FRONTEND_URL.strip().rstrip("/")
            if cleaned_fe:
                origins.append(cleaned_fe)
        raw_allowed = (self.ALLOWED_ORIGINS or "").strip()
        if raw_allowed:
            if raw_allowed.startswith("["):
                try:
                    parsed = json.loads(raw_allowed)
                    items = [str(x) for x in parsed] if isinstance(parsed, list) else []
                except Exception:
                    items = raw_allowed.split(",")
            else:
                items = raw_allowed.split(",")
            for item in items:
                cleaned = item.strip().rstrip("/")
                if cleaned == "*" and self.is_production:
                    raise ValueError("Wildcard CORS origin '*' is forbidden in production.")
                if cleaned and cleaned not in origins:
                    origins.append(cleaned)
        if not self.is_production:
            for dev_origin in (
                "http://localhost:3000",
                "http://127.0.0.1:3000",
                "http://localhost:3001",
            ):
                if dev_origin not in origins:
                    origins.append(dev_origin)
        return origins

    def check_production_config(
        self,
        strict_runtime: bool = False,
        require_http_origins: bool = True,
    ) -> Dict[str, Any]:
        """Validate persistence and safety of production configuration without exposing secret values."""
        issues: List[str] = []
        if not self.SECRET_KEY or len(self.SECRET_KEY.strip()) < 32 or self.SECRET_KEY == _DEV_DEFAULT_SECRET:
            issues.append("SECRET_KEY is missing, weak, or using development default.")
        if self.is_production:
            if not self.JWT_SECRET_KEY or len(self.JWT_SECRET_KEY.strip()) < 32:
                issues.append("JWT_SECRET_KEY is not explicitly set (falling back to SECRET_KEY).")
            if not self.ENCRYPTION_KEY or not self.ENCRYPTION_KEY.strip():
                issues.append("ENCRYPTION_KEY is not explicitly set (falling back to HKDF from SECRET_KEY).")
            if self.RUN_EMBEDDED_WORKER:
                issues.append("RUN_EMBEDDED_WORKER must be false in production (API and worker must be separate processes).")
            if require_http_origins:
                if not self.FRONTEND_URL or "localhost" in self.FRONTEND_URL.lower() or "127.0.0.1" in self.FRONTEND_URL:
                    issues.append("FRONTEND_URL should point to the live HTTPS frontend origin in production.")
                if not self.cors_origins:
                    issues.append("At least one explicit trusted CORS origin must be configured in production.")
                if any("*" in o for o in self.cors_origins):
                    issues.append("Wildcard CORS origin is disallowed in production.")
                if any("localhost" in o.lower() or "127.0.0.1" in o for o in self.cors_origins):
                    issues.append("Localhost CORS origins are disallowed in production.")
            if strict_runtime:
                if require_http_origins and (
                    not self.BACKEND_URL or "localhost" in self.BACKEND_URL.lower() or "127.0.0.1" in self.BACKEND_URL
                ):
                    issues.append("BACKEND_URL must point to the live HTTPS backend origin in production.")
                if not self.MONGODB_URI or "localhost" in self.MONGODB_URI.lower() or "127.0.0.1" in self.MONGODB_URI:
                    issues.append("MONGODB_URI must point to the managed MongoDB Atlas cluster in production.")
                if self.SANDBOX_PROVIDER != "e2b" or not self.resolved_sandbox_api_key:
                    issues.append("SANDBOX_PROVIDER=e2b and E2B_API_KEY/SANDBOX_API_KEY are mandatory in production.")
                if not self.MODEL_API_KEY or not self.MODEL_API_KEY.strip():
                    issues.append("MODEL_API_KEY is mandatory in production.")
        return {
            "healthy": len(issues) == 0,
            "environment": self.ENVIRONMENT,
            "jwt_secret_dedicated": bool(self.JWT_SECRET_KEY and len(self.JWT_SECRET_KEY.strip()) >= 32),
            "encryption_key_dedicated": bool(self.ENCRYPTION_KEY and self.ENCRYPTION_KEY.strip()),
            "cors_origins_count": len(self.cors_origins),
            "issues": issues,
        }

    def validate_production_startup(self, require_http_origins: bool = True) -> None:
        """Fail closed at API/worker startup when mandatory production configuration is invalid."""
        if not self.is_production:
            return
        health = self.check_production_config(
            strict_runtime=True,
            require_http_origins=require_http_origins,
        )
        if not health["healthy"]:
            raise RuntimeError("Unsafe or incomplete production configuration: " + "; ".join(health["issues"]))

    @property
    def allowed_mcp_servers(self) -> List[str]:
        if not self.MCP_ALLOWED_SERVERS.strip():
            return []
        return [s.strip() for s in self.MCP_ALLOWED_SERVERS.split(",") if s.strip()]

    @field_validator("SECRET_KEY")
    @classmethod
    def validate_secret_key(cls, v: str, info) -> str:
        if len(v) < 32:
            raise ValueError("SECRET_KEY must be at least 32 characters long for security.")
        env = info.data.get("ENVIRONMENT", "development")
        if env == "production" and v == _DEV_DEFAULT_SECRET:
            raise ValueError("Production deployment must set a strong non-default SECRET_KEY.")
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
