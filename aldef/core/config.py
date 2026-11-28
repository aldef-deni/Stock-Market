"""Loader konfigurasi YAML → model Pydantic tervalidasi.

Config yang salah ketik / nilai di luar batas langsung gagal saat start,
bukan diam-diam memakai default.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, field_validator

MarketCode = Literal["NASDAQ", "NYSE", "IDX"]
MARKETS: tuple[str, ...] = ("NASDAQ", "NYSE", "IDX")
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- settings.yaml -----------------------------------------------------------
class AppSection(Strict):
    display_timezone: str = "Asia/Jakarta"
    data_dir: str = "data"
    logs_dir: str = "logs"
    reports_dir: str = "reports"
    public_base_url: str | None = None


class DatabaseSection(Strict):
    url_env: str = "DATABASE_URL"


class MarketDef(Strict):
    calendar: Literal["XNYS", "XIDX"]
    currency: Literal["USD", "IDR"]
    ticker_suffix: str = ""
    benchmark: str


class ProvidersSection(Strict):
    prices: str = "yfinance"
    fx: str = "yfinance"
    request_pause_seconds: float = Field(1.0, ge=0)
    batch_size: int = Field(25, ge=1)
    cache_ttl_minutes: int = Field(60, ge=0)
    history_days: int = Field(400, ge=60)


class FreshnessSection(Strict):
    daily_max_sessions_behind: int = Field(0, ge=0)
    intraday_max_minutes: int = Field(30, ge=1)
    fx_max_days: int = Field(3, ge=0)
    news_max_hours: int = Field(72, ge=1)


class PremarketJob(Strict):
    minutes_before_open: int = Field(60, ge=0)


class IntradayJob(Strict):
    enabled: bool = False
    interval_minutes: int = Field(60, ge=5)


class PostcloseJob(Strict):
    minutes_after_close: int = Field(30, ge=0)


class JobsSection(Strict):
    premarket: PremarketJob = PremarketJob()
    intraday: IntradayJob = IntradayJob()
    postclose: PostcloseJob = PostcloseJob()


class Settings(Strict):
    app: AppSection = AppSection()
    database: DatabaseSection = DatabaseSection()
    markets: dict[MarketCode, MarketDef]
    providers: ProvidersSection = ProvidersSection()
    freshness: FreshnessSection = FreshnessSection()
    jobs: JobsSection = JobsSection()

    @field_validator("markets")
    @classmethod
    def _all_markets(cls, v):
        missing = set(MARKETS) - set(v)
        if missing:
            raise ValueError(f"markets wajib mendefinisikan: {sorted(missing)}")
        return v


# --- watchlist.yaml ----------------------------------------------------------
class Watchlist(Strict):
    NASDAQ: list[str] = []
    NYSE: list[str] = []
    IDX: list[str] = []

    @field_validator("IDX")
    @classmethod
    def _idx_suffix(cls, v):
        bad = [t for t in v if not t.endswith(".JK")]
        if bad:
            raise ValueError(f"Ticker IDX wajib berakhiran .JK: {bad}")
        return v

    @field_validator("NASDAQ", "NYSE")
    @classmethod
    def _us_no_suffix(cls, v):
        bad = [t for t in v if t.endswith(".JK")]
        if bad:
            raise ValueError(f"Ticker AS tidak boleh berakhiran .JK: {bad}")
        return v

    def for_market(self, market: str) -> list[str]:
        return list(getattr(self, market))

    def market_of(self, ticker: str) -> str | None:
        for m in MARKETS:
            if ticker in getattr(self, m):
                return m
        return None


# --- gabungan ----------------------------------------------------------------
class AppConfig(Strict):
    root: Path
    settings: Settings
    watchlist: Watchlist
    config_hash: str

    def path(self, rel: str) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else self.root / p

    @property
    def data_dir(self) -> Path:
        return self.path(self.settings.app.data_dir)

    @property
    def logs_dir(self) -> Path:
        return self.path(self.settings.app.logs_dir)

    @property
    def reports_dir(self) -> Path:
        return self.path(self.settings.app.reports_dir)

    def database_url(self) -> str:
        env = self.settings.database.url_env
        url = os.environ.get(env, "").strip()
        if not url:
            raise RuntimeError(
                f"Env var {env} belum di-set. Salin .env.example ke .env dan isi URL MySQL."
            )
        return url


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"File config tidak ditemukan: {path}")
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} harus berisi mapping YAML")
    return data


CONFIG_FILES = ("settings.yaml", "watchlist.yaml")


def load_config(root: Path | str | None = None, *, load_env: bool = True) -> AppConfig:
    root = Path(root) if root else PROJECT_ROOT
    if load_env:
        load_dotenv(root / ".env", override=False)
    cfg_dir = root / "config"
    raw = {name: _read_yaml(cfg_dir / name) for name in CONFIG_FILES}
    h = hashlib.sha256()
    for name in CONFIG_FILES:
        h.update((cfg_dir / name).read_bytes())
    return AppConfig(
        root=root,
        settings=Settings.model_validate(raw["settings.yaml"]),
        watchlist=Watchlist.model_validate(raw["watchlist.yaml"]),
        config_hash=h.hexdigest()[:16],
    )


def market_for_ticker(ticker: str, cfg: AppConfig | None = None) -> str:
    """Tentukan pasar dari ticker. .JK → IDX. Ticker AS dicari di watchlist
    (NASDAQ/NYSE); jika tidak ada, wajib ditentukan lewat daftar simbol."""
    if ticker.upper().endswith(".JK"):
        return "IDX"
    if cfg is not None:
        m = cfg.watchlist.market_of(ticker.upper())
        if m:
            return m
    raise LookupError(
        f"Pasar untuk {ticker} tidak diketahui. Tambahkan ke watchlist atau pakai --market."
    )
