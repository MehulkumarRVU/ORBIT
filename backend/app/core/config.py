from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed environment-based configuration for ORBIT."""

    model_config = SettingsConfigDict(
        env_prefix="ORBIT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "ORBIT"
    app_version: str = "0.2.0"
    env: str = "development"
    host: str = "127.0.0.1"
    port: int = 8000

    # Local SQLite database (zero-cost, user-owned)
    database_url: str = "sqlite:///./data/orbit.db"

    # Local AI (Ollama)
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5-coder:7b"
    ollama_timeout: float = 120.0

    # Local SQLite-backed background job worker.
    job_worker_enabled: bool = True
    job_poll_seconds: float = Field(default=1.0, ge=0.1, le=30.0)
    job_lease_seconds: int = Field(default=120, ge=10, le=3600)
    job_recovery_batch_size: int = Field(default=100, ge=1, le=1000)
    job_execution_timeout_seconds: int = Field(default=900, ge=1, le=86400)
    job_max_attempts: int = Field(default=3, ge=1, le=10)
    job_max_pending: int = Field(default=100, ge=1, le=1000)
    job_retry_base_seconds: float = Field(default=2.0, ge=0.1, le=3600.0)
    job_retry_max_seconds: float = Field(default=60.0, ge=1.0, le=86400.0)
    job_shutdown_timeout_seconds: float = Field(default=30.0, ge=0.1, le=600.0)

    # Optional Cloud AI (strictly opt-in via env vars)
    cloud_provider: str = "none"  # none | gemini | openai_compatible
    cloud_api_key: str = ""
    cloud_model: str = ""
    cloud_base_url: str = ""

    # Optional API authentication token for owner access (non-lockout on loopback when unset)
    api_token: str = ""

    # Language preference: en | hi | hinglish
    default_language: str = "en"

    # Approved base paths for safe file operations (semicolon-separated)
    allowed_paths: str = ""

    # Optional SMTP for explicitly approved email sending
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""

    # Local runtime directory for video renders & generated artifacts
    runtime_dir: str = str(Path(__file__).resolve().parents[3] / "local-runtime")

    @property
    def cors_origins(self) -> list[str]:
        return [
            "http://localhost:1420",
            "http://127.0.0.1:1420",
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "tauri://localhost",
            "http://tauri.localhost",
            "https://tauri.localhost",
        ]

    @property
    def allowed_path_list(self) -> list[Path]:
        if not self.allowed_paths.strip():
            # Keep file tools inside the ORBIT workspace unless explicitly configured otherwise.
            orbit_root = Path(__file__).resolve().parents[3]
            return [orbit_root]
        return [Path(p.strip()).expanduser().resolve() for p in self.allowed_paths.split(";") if p.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
