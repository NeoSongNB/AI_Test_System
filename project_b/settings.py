"""Project configuration and references to secrets held outside business data."""

import os
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PROJECT_B_", hide_input_in_errors=True,
    )

    data_dir: Path = ROOT / "reports" / "project_b"
    port: int = Field(default=8765, ge=1, le=65535)
    log_level: Literal["debug", "info", "warning", "error", "critical"] = "info"
    http_body_timeout_seconds: float = Field(default=5, gt=0, le=60)
    online_retention_days: int = Field(default=90, ge=7, le=365)
    database_url: SecretStr | None = None
    database_pool_size: int = Field(default=5, ge=1, le=50)
    database_pool_overflow: int = Field(default=5, ge=0, le=50)
    database_pool_timeout_seconds: int = Field(default=5, ge=1, le=60)

    @field_validator("database_url", mode="before")
    @classmethod
    def validate_database_url(cls, value):
        if value is None or value == "":
            return None
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        try:
            url = make_url(raw)
        except (ArgumentError, TypeError, ValueError):
            raise ValueError("数据库 URL 格式无效。") from None
        if url.drivername != "postgresql+psycopg" or not url.database:
            raise ValueError("数据库 URL 须使用 postgresql+psycopg 且包含数据库名称。")
        return value


def load_local_env():
    load_dotenv(ROOT / ".env", encoding="utf-8-sig", override=False, interpolate=False)


def setting(name, default=""):
    return os.getenv(name, default)


def text_setting(name):
    return setting(name).strip()
