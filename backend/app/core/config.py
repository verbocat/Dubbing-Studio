"""Settings from environment variables (names only in .env.example)."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore", env_ignore_empty=True)

    database_url: str = ""  # blank = SQLite file inside data_dir
    data_dir: Path = ROOT / "data"
    secret_key: str = "dev-only-change-me"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    max_upload_bytes: int = 2 * 1024**3
    upload_chunk_bytes: int = 8 * 1024 * 1024
    signed_url_ttl_s: int = 900
    session_ttl_s: int = 60 * 60 * 12
    lockout_attempts: int = 5
    lockout_window_s: int = 300
    min_free_disk_bytes: int = 200 * 1024**2
    connectors_file: Path = ROOT / "connectors.yaml"
    daily_budget_usd: float = 25.0
    project_budget_usd: float = 10.0
    kill_switch: bool = False
    separation_chunk_s: int = 30
    cookie_secure: bool = False
    workspace_consent: bool = True  # per-workspace flag: media may be sent to Google/ElevenLabs
    worker_poll_s: float = 0.5
    lease_s: int = 60
    max_clones_per_project: int = 8
    environment: str = Field(default="dev")

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


def _load_env_file(path: Path) -> None:
    """Put non-empty values from backend/.env into the process environment so connectors can read their keys
    (ELEVENLABS_API_KEY, CENTROID_API_KEY, ...). Real environment variables win; blank lines are ignored."""
    if not path.is_file():
        return
    from dotenv import dotenv_values

    for k, v in dotenv_values(path).items():
        if v and k not in os.environ:
            os.environ[k] = v


@lru_cache
def get_settings() -> Settings:
    _load_env_file(ROOT / ".env")
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    if not s.database_url:
        s.database_url = f"sqlite:///{(s.data_dir / 'dubbing.db').as_posix()}"
    s.media_dir.mkdir(parents=True, exist_ok=True)
    s.tmp_dir.mkdir(parents=True, exist_ok=True)
    return s


def load_connector_config(path: Path | None = None) -> dict:
    p = path or get_settings().connectors_file
    if not p.exists():
        return {}
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
