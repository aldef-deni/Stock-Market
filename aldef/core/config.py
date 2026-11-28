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
SOURCE_ROOT = Path(__file__).resolve().parents[2]


def find_project_root() -> Path:
    """Folder project (berisi config/ dan .env), urutan pencarian:
    1. env ALDEF_HOME   2. folder kerja saat ini (atau induknya)   3. folder kode sumber.
    Penting saat paket di-install non-editable (kode berada di site-packages)."""
    env = os.environ.get("ALDEF_HOME", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    cwd = Path.cwd().resolve()
    for p in (cwd, *cwd.parents):
        if (p / "config" / "settings.yaml").exists():
            return p
    return SOURCE_ROOT


PROJECT_ROOT = SOURCE_ROOT  # dipakai test (konfigurasi bawaan repo)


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


class SchedulerSection(Strict):
    markets: list[MarketCode] = list(MARKETS)
    postclose_grace_hours: float = Field(12, gt=0)
    stale_running_hours: float = Field(3, gt=0)
    loop_interval_seconds: int = Field(300, ge=30)


class TelegramSection(Strict):
    enabled: bool = True
    notify_actions: list[Literal["BUY", "SELL", "WATCH", "HOLD"]] = ["BUY", "SELL", "WATCH"]
    send_run_summary: bool = True
    max_messages_per_run: int = Field(15, ge=1, le=50)


class NotificationsSection(Strict):
    telegram: TelegramSection = TelegramSection()


class DashboardSection(Strict):
    session_hours: float = Field(12, gt=0)
    login_max_attempts: int = Field(5, ge=1)
    login_lock_minutes: float = Field(15, gt=0)


class Settings(Strict):
    app: AppSection = AppSection()
    database: DatabaseSection = DatabaseSection()
    markets: dict[MarketCode, MarketDef]
    providers: ProvidersSection = ProvidersSection()
    freshness: FreshnessSection = FreshnessSection()
    jobs: JobsSection = JobsSection()
    scheduler: SchedulerSection = SchedulerSection()
    notifications: NotificationsSection = NotificationsSection()
    dashboard: DashboardSection = DashboardSection()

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


# --- setups.yaml -------------------------------------------------------------
class MinValueTraded(Strict):
    USD: float = Field(ge=0)
    IDR: float = Field(ge=0)

    def for_currency(self, ccy: str) -> float:
        return getattr(self, ccy)


class BreakoutVolumeParams(Strict):
    breakout_lookback: int = Field(20, ge=5)
    volume_lookback: int = Field(20, ge=5)
    min_volume_ratio: float = Field(1.5, gt=0)
    trend_ema: int = Field(50, ge=5)
    rsi_period: int = Field(14, ge=2)
    rsi_max: float = Field(78, gt=0, le=100)
    atr_period: int = Field(14, ge=2)
    stop_atr_mult: float = Field(2.0, gt=0)
    target_r_multiple: float = Field(2.5, gt=0)
    liquidity_lookback: int = Field(20, ge=1)
    min_avg_value_traded: MinValueTraded


class PullbackEmaParams(Strict):
    fast_ema: int = Field(20, ge=2)
    trend_ema: int = Field(50, ge=5)
    long_ema: int = Field(200, ge=20)
    max_distance_atr: float = Field(1.0, gt=0)
    rsi_period: int = Field(14, ge=2)
    rsi_min: float = Field(40, ge=0, le=100)
    rsi_max: float = Field(60, ge=0, le=100)
    macd_fast: int = Field(12, ge=2)
    macd_slow: int = Field(26, ge=3)
    macd_signal: int = Field(9, ge=2)
    atr_period: int = Field(14, ge=2)
    stop_atr_mult: float = Field(1.5, gt=0)
    target_r_multiple: float = Field(2.0, gt=0)
    liquidity_lookback: int = Field(20, ge=1)
    min_avg_value_traded: MinValueTraded


SETUP_PARAM_MODELS: dict[str, type[Strict]] = {
    "breakout_volume": BreakoutVolumeParams,
    "pullback_ema": PullbackEmaParams,
}


class SetupDef(Strict):
    type: Literal["breakout_volume", "pullback_ema"]
    enabled: bool = True
    markets: list[MarketCode] = list(MARKETS)
    description: str = ""
    params: BreakoutVolumeParams | PullbackEmaParams

    @field_validator("params", mode="before")
    @classmethod
    def _params_by_type(cls, v, info):
        t = info.data.get("type")
        model = SETUP_PARAM_MODELS.get(t)
        if model is None:
            raise ValueError(f"type setup tidak dikenal: {t}")
        return model.model_validate(v) if isinstance(v, dict) else v


class Setups(Strict):
    setups: dict[str, SetupDef]
    watch_min_score: float = Field(70, ge=0, le=100)

    def for_market(self, market: str) -> dict[str, SetupDef]:
        return {k: s for k, s in self.setups.items() if s.enabled and market in s.markets}


# --- market.yaml -------------------------------------------------------------
class MarketRegimeDef(Strict):
    indices: list[str] = Field(min_length=1)
    use_vix: bool = True
    use_us10y: bool = False
    use_usdidr: bool = False


class VixDef(Strict):
    symbol: str = "^VIX"
    caution_above: float = 20
    risk_off_above: float = 30


class Us10yDef(Strict):
    symbol: str = "^TNX"
    lookback: int = Field(20, ge=1)
    max_rise_bps: float = 50


class UsdIdrDef(Strict):
    lookback: int = Field(20, ge=1)
    max_rise_pct: float = 3.0


class RegimeThresholds(Strict):
    risk_on_min_score: float = Field(65, ge=0, le=100)
    risk_off_max_score: float = Field(40, ge=0, le=100)


class MacroUS(Strict):
    fed_funds: str = "FEDFUNDS"
    cpi: str = "CPIAUCSL"
    unemployment: str = "UNRATE"
    lookback_months: int = Field(6, ge=1)
    max_rate_rise_bps: float = 25
    max_cpi_yoy: float = 4.0
    sahm_threshold: float = 0.5


class MacroID(Strict):
    manual_file: str = "data/macro_id.csv"
    lookback_months: int = Field(6, ge=1)
    max_rate_rise_bps: float = 25
    inflation_band: tuple[float, float] = (1.5, 3.5)


class MacroDef(Strict):
    enabled: bool = True
    stale_days: int = Field(75, ge=1)
    us: MacroUS = MacroUS()
    id: MacroID = MacroID()


class MarketConfig(Strict):
    ma_fast: int = Field(50, ge=2)
    ma_slow: int = Field(200, ge=5)
    markets: dict[MarketCode, MarketRegimeDef]
    vix: VixDef = VixDef()
    us10y: Us10yDef = Us10yDef()
    usdidr: UsdIdrDef = UsdIdrDef()
    thresholds: RegimeThresholds = RegimeThresholds()
    macro: MacroDef = MacroDef()


# --- risk.yaml ---------------------------------------------------------------
class PerCurrencyCapital(Strict):
    USD: float = Field(ge=0)
    IDR: float = Field(ge=0)


class CapitalDef(Strict):
    mode: Literal["per_currency", "total_idr"] = "per_currency"
    per_currency: PerCurrencyCapital
    total_idr: float = Field(0, ge=0)
    allocation_pct: dict[Literal["US", "ID"], float] = {"US": 50, "ID": 50}

    @field_validator("allocation_pct")
    @classmethod
    def _sum_100(cls, v):
        if abs(sum(v.values()) - 100) > 1e-6:
            raise ValueError("allocation_pct harus berjumlah 100")
        return v


class RiskRules(Strict):
    max_open_positions: int = Field(5, ge=1)
    max_exposure_per_sector_pct: float = Field(25, gt=0, le=100)
    max_exposure_per_market_pct: float = Field(60, gt=0, le=100)
    min_reward_risk: float = Field(2.0, gt=0)
    block_on_regime: list[Literal["RISK_ON", "NEUTRAL", "RISK_OFF", "UNKNOWN"]] = ["RISK_OFF", "UNKNOWN"]
    earnings_block_days: int = Field(5, ge=0)
    earnings_unknown_blocks: bool = False
    block_on_suspension: bool = True
    block_on_stale_data: bool = True
    max_position_pct: float = Field(20, gt=0, le=100)
    block_on_bearish: list[Literal["BEARISH", "WASPADA"]] = ["BEARISH"]   # level peringatan bearish


class PriceBand(Strict):
    min_price: float = Field(ge=0)
    tick: float = Field(gt=0)


class AutoRejectionBand(Strict):
    min_price: float = Field(ge=0)
    ara_pct: float = Field(gt=0)
    arb_pct: float = Field(gt=0)


class MarketRisk(Strict):
    max_loss_per_trade_pct: float = Field(gt=0, le=100)
    unit: Literal["share", "lot"]
    lot_size: int = Field(ge=1)
    min_price: float = Field(0, ge=0)
    tick_size: list[PriceBand] = Field(min_length=1)
    auto_rejection: list[AutoRejectionBand] = []
    enforce_stop_within_arb: bool = False

    @field_validator("tick_size", "auto_rejection")
    @classmethod
    def _sorted(cls, v):
        prices = [b.min_price for b in v]
        if prices != sorted(prices) or len(set(prices)) != len(prices):
            raise ValueError("band harga harus urut naik berdasarkan min_price tanpa duplikat")
        if v and v[0].min_price > 0 and isinstance(v[0], PriceBand):
            raise ValueError("band tick pertama harus mulai dari min_price 0")
        return v


class RiskConfig(Strict):
    capital: CapitalDef
    rules: RiskRules = RiskRules()
    markets: dict[MarketCode, MarketRisk]

    @field_validator("markets")
    @classmethod
    def _all(cls, v):
        missing = set(MARKETS) - set(v)
        if missing:
            raise ValueError(f"risk.markets wajib mendefinisikan: {sorted(missing)}")
        return v


# --- news.yaml ---------------------------------------------------------------
class FeedDef(Strict):
    name: str
    url: str


class EdgarDef(Strict):
    enabled: bool = True
    forms: list[str] = ["8-K"]
    lookback_days: int = Field(7, ge=1)
    request_pause_seconds: float = Field(0.2, ge=0.1)
    item_tags: dict[str, list[str]] = {}


class IdxDisclosureDef(Strict):
    enabled: bool = True
    manual_file: str = "data/idx_disclosures.csv"


class NewsScore(Strict):
    neutral: float = Field(50, ge=0, le=100)
    per_point: float = Field(5, ge=0)
    official_suspension: float = Field(0, ge=0, le=100)


class Sentiment(Strict):
    positive: list[str] = []
    negative: list[str] = []


class NewsConfig(Strict):
    enabled: bool = True
    lookback_hours: int = Field(72, ge=1)
    sentiment_enabled: bool = True
    relevance_filter: bool = True
    feeds: dict[Literal["US", "ID"], list[FeedDef]] = {}
    edgar: EdgarDef = EdgarDef()
    idx_disclosure: IdxDisclosureDef = IdxDisclosureDef()
    tags: dict[str, list[str]] = {}
    sentiment: Sentiment = Sentiment()
    score: NewsScore = NewsScore()


# --- portfolio.yaml ----------------------------------------------------------
class ExitRules(Strict):
    stop_hit: bool = True
    target_hit: bool = True
    trend_break_ema: int | None = Field(50, ge=2)


class PortfolioScore(Strict):
    unknown_sector: float = Field(50, ge=0, le=100)


class PortfolioConfig(Strict):
    file: str = "data/portfolio.json"
    exit_rules: ExitRules = ExitRules()
    dividend_lookahead_days: int = Field(30, ge=1)
    score: PortfolioScore = PortfolioScore()


# --- scoring.yaml ------------------------------------------------------------
class ScoreWeights(Strict):
    market: float = Field(ge=0)
    trading: float = Field(ge=0)
    news: float = Field(ge=0)
    portfolio: float = Field(ge=0)
    valuation: float = Field(0.0, ge=0)   # modul valuasi; default 0 = informasi saja

    @field_validator("valuation")
    @classmethod
    def _nonzero(cls, v, info):
        if v + sum(info.data.values()) <= 0:
            raise ValueError("jumlah bobot harus > 0")
        return v


class ScoreThresholds(Strict):
    buy_min_total: float = Field(65, ge=0, le=100)
    watch_min_total: float = Field(55, ge=0, le=100)


class ScoringConfig(Strict):
    weights: ScoreWeights
    thresholds: ScoreThresholds = ScoreThresholds()


# --- evaluation.yaml ---------------------------------------------------------
class MarketCosts(Strict):
    buy_fee_pct: float = Field(0, ge=0, le=5)
    sell_fee_pct: float = Field(0, ge=0, le=5)
    min_fee: float = Field(0, ge=0)
    slippage_pct: float = Field(0, ge=0, le=5)


class BacktestDef(Strict):
    years: float = Field(5, gt=0, le=30)
    entry: Literal["next_open", "signal_close"] = "next_open"
    max_holding_sessions: int = Field(20, ge=1)
    same_bar_rule: Literal["stop_first", "target_first"] = "stop_first"
    risk_per_trade_pct: float = Field(1.0, gt=0, le=10)
    apply_min_reward_risk: bool = True


class PaperDef(Strict):
    max_holding_sessions: int = Field(20, ge=1)
    apply_slippage: bool = False
    apply_fees: bool = True


class EvaluationConfig(Strict):
    costs: dict[MarketCode, MarketCosts]
    backtest: BacktestDef = BacktestDef()
    paper: PaperDef = PaperDef()


# --- valuation.yaml ----------------------------------------------------------
class MinMarketCap(Strict):
    USD: float = Field(0, ge=0)
    IDR: float = Field(0, ge=0)


class ValuationConfig(Strict):
    enabled: bool = True
    cache_days: int = Field(7, ge=1)
    max_pe: float = Field(40, gt=0)
    pe_vs_sector_mult: float = Field(1.5, gt=0)
    min_sector_peers: int = Field(3, ge=1)
    max_pb: float = Field(6, gt=0)
    min_roe: float = 0.08
    max_debt_to_equity: float = Field(200, gt=0)
    min_market_cap: MinMarketCap = MinMarketCap()


# --- bearish.yaml ------------------------------------------------------------
class BearishLevels(Strict):
    waspada_min: float = Field(40, ge=0, le=100)
    bearish_min: float = Field(60, ge=0, le=100)

    @field_validator("bearish_min")
    @classmethod
    def _order(cls, v, info):
        if v < info.data.get("waspada_min", 0):
            raise ValueError("bearish_min harus >= waspada_min")
        return v


class BearishConfig(Strict):
    enabled: bool = True
    fast_ema: int = Field(50, ge=2)
    long_ema: int = Field(200, ge=3)
    slope_lookback: int = Field(20, ge=1)
    swing_lookback: int = Field(120, ge=20)
    swing_window: int = Field(3, ge=1)
    drawdown_lookback: int = Field(252, ge=20)
    max_drawdown_pct: float = Field(20, gt=0, lt=100)
    rsi_period: int = Field(14, ge=2)
    rsi_weak: float = Field(40, gt=0, lt=100)
    macd_fast: int = Field(12, ge=2)
    macd_slow: int = Field(26, ge=3)
    macd_signal: int = Field(9, ge=2)
    cross_recent_sessions: int = Field(20, ge=1)
    levels: BearishLevels = BearishLevels()
    portfolio_exit: bool = True

    @field_validator("long_ema")
    @classmethod
    def _ema_order(cls, v, info):
        if v <= info.data.get("fast_ema", 0):
            raise ValueError("long_ema harus > fast_ema")
        return v

    @property
    def min_bars(self) -> int:
        return self.long_ema + self.slope_lookback


# --- options.yaml ------------------------------------------------------------
class OptionsConfig(Strict):
    enabled: bool = True
    markets: list[Literal["NASDAQ", "NYSE"]] = ["NASDAQ", "NYSE"]
    contract_size: int = Field(100, ge=1)
    target_dte: int = Field(35, ge=1)
    min_dte: int = Field(21, ge=0)
    max_dte: int = Field(60, ge=1)
    prefer_monthly: bool = True
    short_strike_sd: float = Field(0.75, gt=0, le=4)
    wing_width_pct: float = Field(5.0, gt=0, le=50)
    min_open_interest: int = Field(100, ge=0)
    max_spread_pct: float = Field(25, gt=0, le=200)
    min_credit_to_width: float = Field(0.10, ge=0, lt=1)          # bear call spread (satu sisi)
    min_condor_credit_to_width: float = Field(0.20, ge=0, lt=1)   # iron condor (kredit dua sisi)
    max_debit_to_width: float = Field(0.50, gt=0, le=1)
    earnings_check: bool = True
    cache_minutes: int = Field(30, ge=0)

    @field_validator("max_dte")
    @classmethod
    def _dte(cls, v, info):
        lo, tgt = info.data.get("min_dte", 0), info.data.get("target_dte", 0)
        if not (lo <= tgt <= v):
            raise ValueError("harus min_dte <= target_dte <= max_dte")
        return v


# --- gabungan ----------------------------------------------------------------
class AppConfig(Strict):
    root: Path
    settings: Settings
    watchlist: Watchlist
    setups: Setups
    market: MarketConfig
    risk: RiskConfig
    news: NewsConfig
    portfolio: PortfolioConfig
    scoring: ScoringConfig
    evaluation: EvaluationConfig
    valuation: ValuationConfig
    bearish: BearishConfig
    options: OptionsConfig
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


CONFIG_FILES = ("settings.yaml", "watchlist.yaml", "setups.yaml", "market.yaml", "risk.yaml", "news.yaml",
                "portfolio.yaml", "scoring.yaml", "evaluation.yaml", "valuation.yaml",
                "bearish.yaml", "options.yaml")


def load_config(root: Path | str | None = None, *, load_env: bool = True) -> AppConfig:
    root = Path(root) if root else find_project_root()
    if load_env:
        load_dotenv(root / ".env", override=False)
    cfg_dir = root / "config"
    raw = {name: _read_yaml(cfg_dir / name) for name in CONFIG_FILES}
    h = hashlib.sha256()
    for name in CONFIG_FILES:
        h.update((cfg_dir / name).read_bytes())
    cfg = AppConfig(
        root=root,
        settings=Settings.model_validate(raw["settings.yaml"]),
        watchlist=Watchlist.model_validate(raw["watchlist.yaml"]),
        setups=Setups.model_validate(raw["setups.yaml"]),
        market=MarketConfig.model_validate(raw["market.yaml"]),
        risk=RiskConfig.model_validate(raw["risk.yaml"]),
        news=NewsConfig.model_validate(raw["news.yaml"]),
        portfolio=PortfolioConfig.model_validate(raw["portfolio.yaml"]),
        scoring=ScoringConfig.model_validate(raw["scoring.yaml"]),
        evaluation=EvaluationConfig.model_validate(raw["evaluation.yaml"]),
        valuation=ValuationConfig.model_validate(raw["valuation.yaml"]),
        bearish=BearishConfig.model_validate(raw["bearish.yaml"]),
        options=OptionsConfig.model_validate(raw["options.yaml"]),
        config_hash=h.hexdigest()[:16],
    )
    validate_cross(cfg)
    return cfg


class ConfigError(ValueError):
    pass


def validate_cross(cfg: AppConfig) -> None:
    """Validasi antar-file config."""
    rr_min = cfg.risk.rules.min_reward_risk
    for name, s in cfg.setups.setups.items():
        if s.params.target_r_multiple < rr_min:
            raise ConfigError(f"setups.{name}.target_r_multiple ({s.params.target_r_multiple}) < "
                              f"risk.rules.min_reward_risk ({rr_min}): setup ini akan selalu BLOCK")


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
