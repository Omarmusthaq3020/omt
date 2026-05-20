"""Centralised application configuration.

All runtime configuration is loaded once at startup via Pydantic Settings
and accessed by the rest of the app through `get_settings()`. Anything that
might differ between environments must live here, not in module-level
constants scattered across the codebase.
"""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


REPO_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_DIR = REPO_ROOT / "runtime"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_host: str = "0.0.0.0"
    app_port: int = 8000
    log_level: str = "INFO"

    cors_allow_origins: Annotated[List[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )

    session_ttl_seconds: int = 24 * 60 * 60

    azure_public_client_id: str = "04b07795-8ddb-461a-bbee-02f9e1bf7b46"
    arm_scope: str = "https://management.azure.com/.default"

    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = ""
    azure_openai_deployment_name: str = "gpt-4.1"
    azure_openai_api_version: str = "2024-08-01-preview"

    skip_ai_for_low_risk: bool = True
    enable_iam_analysis: bool = True
    enable_quota_analysis: bool = True

    move_support_cache_file_path: Path = RUNTIME_DIR / "move_support_cache.json"
    move_support_cache_duration_days: int = 7
    non_movable_json_file_path: Path = RUNTIME_DIR / "non_movable_resources.json"
    non_movable_auto_update_enabled: bool = True

    gcp_oauth_client_id: str = "REPLACE_WITH_GCP_OAUTH_CLIENT_ID"
    gcp_oauth_client_secret: str = "REPLACE_WITH_GCP_OAUTH_CLIENT_SECRET"
    gcp_oauth_redirect_uri: str = "http://localhost:8000/api/tools/assessment/auth/gcp/callback"

    @field_validator("cors_allow_origins", mode="before")
    @classmethod
    def _split_csv(cls, value):
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    return settings
