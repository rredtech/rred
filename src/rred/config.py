from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

DEFAULT_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
)
Strategy = Literal["browser", "solver", "cookies"]


def config_path() -> Path:
    return Path(os.environ.get("RRED_CONFIG", "config.yaml"))


class SubConfig(BaseModel):
    name: str
    sorts: list[str] | None = None
    interval_min: int | None = None


class FetchConfig(BaseModel):
    strategies: list[Strategy] = ["browser", "solver", "cookies"]
    solver_url: str | None = None
    solver_timeout_s: int = 60
    cookies_file: Path | None = None
    # None = derive from the real browser version (keeps UA and client hints consistent).
    user_agent: str | None = None
    # "chrome" = installed Google Chrome; falls back to bundled Chromium.
    channel: str | None = "chrome"
    proxy: str | None = None
    # Docker runs headed under Xvfb by default.
    headless: bool = True
    max_posts: int = 50
    min_delay_s: float = 4.0
    page_timeout_s: int = 30
    strategy_cooldown_min: int = 10
    recycle_after: int = 200


class ScheduleConfig(BaseModel):
    default_sorts: list[str] = ["hot", "new"]
    default_interval_min: int = 30
    jitter_s: int = 60
    max_backoff_min: int = 360
    prune_interval_min: int = 60


class OnDemandConfig(BaseModel):
    enabled: bool = True
    ttl_min: int = 30
    expire_days: float = 7
    max_new_per_hour: int = 20


class CacheConfig(BaseModel):
    retention_days: float = 14
    max_items_per_feed: int = 500
    dedupe_reposts: bool = True


class SearchConfig(BaseModel):
    enabled: bool = True
    # Identical searches within this window are answered from memory.
    ttl_min: int = 15
    # Live searches sent to Reddit per hour, across all clients.
    max_per_hour: int = 60
    # Each extra scroll costs about a second; search clients usually wait 10 to 30 s.
    max_posts: int = 25


class MediaConfig(BaseModel):
    mode: Literal["local", "links"] = "local"
    # Download Reddit's signed preview copy no wider than this (0 = full-size originals).
    max_width: int = 1080
    # Ask the CDN for WebP; preview copies then come back ~10% smaller.
    prefer_webp: bool = True
    download_videos: bool = False
    max_file_mb: int = 50
    max_total_gb: float = 5
    concurrency: int = 3
    retry_failed_after_h: float = 24


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="RRED_", env_nested_delimiter="__", extra="ignore"
    )

    data_dir: Path = Path("./data")
    host: str = "0.0.0.0"
    port: int = 18765
    public_base_url: str | None = None
    api_token: str | None = None
    log_level: str = "INFO"
    include_nsfw: bool = True
    default_limit: int = 50

    fetch: FetchConfig = FetchConfig()
    schedule: ScheduleConfig = ScheduleConfig()
    on_demand: OnDemandConfig = OnDemandConfig()
    search: SearchConfig = SearchConfig()
    cache: CacheConfig = CacheConfig()
    media: MediaConfig = MediaConfig()
    subs: list[SubConfig] = []

    @field_validator("subs", mode="before")
    @classmethod
    def _subs_from_strings(cls, v):
        if isinstance(v, list):
            return [{"name": s} if isinstance(s, str) else s for s in v]
        return v

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ):
        return (
            init_settings,
            env_settings,
            YamlConfigSettingsSource(settings_cls, yaml_file=config_path()),
        )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "rred.db"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    def cookies_path(self) -> Path | None:
        if self.fetch.cookies_file:
            return self.fetch.cookies_file if self.fetch.cookies_file.exists() else None
        for base in (config_path().parent, self.data_dir):
            for name in ("cookies.txt", "cookies.json"):
                p = base / name
                if p.exists():
                    return p
        return None


def load_settings(path: str | Path | None = None) -> Settings:
    if path:
        os.environ["RRED_CONFIG"] = str(path)
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    s.media_dir.mkdir(parents=True, exist_ok=True)
    return s
