"""Backtest setiap setup per pasar — memakai LOGIKA ATURAN YANG SAMA dengan sinyal live
(`trading.indicator_frame` + `trading.evaluate_row`), pembulatan tick & R:R minimum dari risk,
biaya & slippage dari config/evaluation.yaml.

Asumsi (konservatif & tercatat di params):
- sinyal dievaluasi di close bar t; entry di OPEN bar t+1 (default) atau close bar t;
- satu posisi per ticker pada satu waktu; posisi baru hanya setelah posisi lama keluar;
- stop & target dari sinyal (dibulatkan ke tick); jika open t+1 sudah di luar [stop, target] → dilewati;
- R dihitung dari harga entry setelah slippage dan sudah dikurangi biaya.
Data: histori harian provider; bar sesi berjalan tidak dipakai. Tidak ada pengisian data.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta

import pandas as pd
from sqlalchemy.engine import Engine

from aldef.core import schema
from aldef.core.calendars import for_market
from aldef.core.config import AppConfig, SetupDef
from aldef.core.storage import ParquetCache
from aldef.core.timeutil import utcnow
from aldef.evaluation import performance
from aldef.evaluation.simulate import buy_fill, sell_fill, simulate_exit, trade_pnl
from aldef.modules import trading
from aldef.modules.risk import round_to_tick
from aldef.providers.base import ProviderError


@dataclass
class BacktestTrade:
    ticker: str
    signal_date: date
    entry_date: date
    entry_price: float           # setelah slippage
    stop: float
    target: float
    exit_date: date | None
    exit_price: float | None     # setelah slippage
    reason: str | None
    sessions: int
    r_multiple: float | None
    return_pct: float | None

    def as_dict(self) -> dict:
        d = asdict(self)
        for k in ("signal_date", "entry_date", "exit_date"):
            d[k] = d[k].isoformat() if d[k] else None
        for k in ("entry_price", "stop", "target", "exit_price", "r_multiple", "return_pct"):
            d[k] = None if d[k] is None else round(d[k], 6)
        return d


@dataclass
class BacktestResult:
    market: str
    setup: str
    period_start: date | None
    period_end: date | None
    tickers: list[str]
    trades: list[BacktestTrade]
    open_trades: list[BacktestTrade]
    metrics: dict
    benchmark: dict
    params: dict
    skipped: dict = field(default_factory=dict)
    data_issues: dict = field(default_factory=dict)


def backtest_ticker(df: pd.DataFrame, ticker: str, market: str, setup_name: str, setup: SetupDef,
                    cfg: AppConfig, skipped: dict | None = None) -> list[BacktestTrade]:
    bt = cfg.evaluation.backtest
    costs = cfg.evaluation.costs[market]
    bands = cfg.risk.markets[market].tick_size
    min_rr = cfg.risk.rules.min_reward_risk if bt.apply_min_reward_risk else None
    currency = cfg.settings.markets[market].currency
    skipped = skipped if skipped is not None else {}
    frame = trading.indicator_frame(setup, df)
    need = trading.min_bars(setup)
    trades: list[BacktestTrade] = []
    t = need - 1
    n = len(df)
    while t < n:
        vals = trading.row_values(frame, t)
        ctx = trading.RowContext(n_bars=t + 1, source="backtest")
        _, _, triggered, _, entry_sig, stop, target = trading.evaluate_row(setup_name, setup, vals, ctx, currency)
        if not triggered or stop is None or target is None:
            t += 1
            continue
        stop_r = round_to_tick(stop, bands, "down")
        target_r = round_to_tick(target, bands, "down")
        if bt.entry == "next_open":
            if t + 1 >= n:
                break
            entry_idx, entry_raw, first_is_entry = t + 1, float(df["open"].iloc[t + 1]), True
            hold = df.iloc[t + 1:]
        else:
            entry_idx, entry_raw, first_is_entry = t, float(entry_sig), False
            hold = df.iloc[t + 1:]
        entry_raw = round_to_tick(entry_raw, bands, "nearest")
        if not (stop_r < entry_raw < target_r):
            skipped["gap_outside_levels"] = skipped.get("gap_outside_levels", 0) + 1
            t += 1
            continue
        if min_rr is not None and (target_r - entry_raw) / (entry_raw - stop_r) < min_rr:
            skipped["reward_risk_below_min"] = skipped.get("reward_risk_below_min", 0) + 1
            t += 1
            continue
        entry_fill = buy_fill(entry_raw, costs)
        ex = simulate_exit(hold, stop_r, target_r, bt.max_holding_sessions,
                           same_bar_rule=bt.same_bar_rule, first_is_entry_bar=first_is_entry)
        entry_date = df.index[entry_idx].date()
        if ex.reason is None:  # masih terbuka di akhir data
            trades.append(BacktestTrade(ticker, df.index[t].date(), entry_date, entry_fill, stop_r, target_r,
                                        None, None, None, ex.sessions, None, None))
            break
        exit_fill = sell_fill(ex.raw_price, costs)
        pnl = trade_pnl(entry_fill, exit_fill, 1, stop_r, costs)
        trades.append(BacktestTrade(ticker, df.index[t].date(), entry_date, entry_fill, stop_r, target_r,
                                    ex.session, exit_fill, ex.reason, ex.sessions, pnl.r_multiple, pnl.return_pct))
        # `hold` selalu mulai di bar t+1 → indeks absolut bar keluar = t + 1 + ex.index.
        # Sinyal berikutnya hanya dievaluasi SETELAH bar keluar (satu posisi per ticker).
        t = t + 1 + ex.index + 1
    return trades


def history(cfg: AppConfig, md, ticker: str, market: str, years: float, now: datetime) -> pd.DataFrame:
    """Histori panjang untuk backtest (cache Parquet terpisah), hanya sesi yang sudah close."""
    cal = for_market(market if not ticker.startswith("^") else ("IDX" if ticker == "^JKSE" else "NYSE"),
                     cfg.settings)
    last_closed = cal.last_closed_session(now)
    provider = md.prices.name
    cache = ParquetCache(cfg.data_dir / "ohlcv_backtest")
    cached = cache.read(provider, ticker)
    if cached is not None and cached.age(now) <= timedelta(hours=12):
        df = cached.df
    else:
        start = last_closed - timedelta(days=int(years * 365.25) + 400)  # + warm-up indikator (EMA200)
        df = md.prices.daily_bars(ticker, start, now.date() + timedelta(days=1))
        cache.write(provider, ticker, df, now)
    return df[df.index <= pd.Timestamp(last_closed)]


def run_backtest(cfg: AppConfig, md, market: str, *, setup_names: list[str] | None = None,
                 tickers: list[str] | None = None, years: float | None = None, engine: Engine | None = None,
                 events=None, now: datetime | None = None) -> list[BacktestResult]:
    now = now or utcnow()
    years = years or cfg.evaluation.backtest.years
    setups = cfg.setups.for_market(market)
    if setup_names:
        setups = {k: v for k, v in setups.items() if k in setup_names}
    tickers = tickers or cfg.watchlist.for_market(market)
    period_start = (now - timedelta(days=int(years * 365.25))).date()

    data: dict[str, pd.DataFrame] = {}
    issues: dict[str, str] = {}
    for t in tickers:
        try:
            df = history(cfg, md, t, market, years, now)
        except ProviderError as exc:
            issues[t] = f"missing: {exc}"
            continue
        if df.empty:
            issues[t] = "missing: tidak ada data"
            continue
        data[t] = df
    bench_sym = cfg.settings.markets[market].benchmark
    try:
        bench_df = history(cfg, md, bench_sym, market, years, now)
    except ProviderError as exc:
        bench_df, issues[bench_sym] = None, f"missing: {exc}"

    results = []
    for name, setup in setups.items():
        skipped: dict = {}
        all_trades: list[BacktestTrade] = []
        for t, df in data.items():
            trades = backtest_ticker(df, t, market, name, setup, cfg, skipped)
            all_trades += [x for x in trades if x.entry_date >= period_start]
        closed = [x for x in all_trades if x.reason is not None]
        open_ = [x for x in all_trades if x.reason is None]
        ends = [df.index[-1].date() for df in data.values()]
        period_end = max(ends) if ends else None
        m = performance.metrics([{"r_multiple": x.r_multiple, "return_pct": x.return_pct, "exit_date": x.exit_date,
                                  "sessions": x.sessions} for x in closed],
                                cfg.evaluation.backtest.risk_per_trade_pct)
        bench = performance.benchmark(bench_df, bench_sym, period_start, period_end or now.date(), md.prices.name)
        params = {"setup_params": setup.params.model_dump(), "backtest": cfg.evaluation.backtest.model_dump(),
                  "costs": cfg.evaluation.costs[market].model_dump(),
                  "min_reward_risk": cfg.risk.rules.min_reward_risk, "years": years,
                  "provider": md.prices.name, "skipped": skipped, "data_issues": issues}
        res = BacktestResult(market, name, period_start, period_end, sorted(data), closed, open_, m, bench, params,
                             skipped, issues)
        results.append(res)
        if engine is not None:
            with engine.begin() as conn:
                conn.execute(schema.backtest_runs.insert().values(
                    created_at=now, market=market, setup=name, period_start=period_start, period_end=period_end,
                    tickers=sorted(data), params=params, metrics=m, benchmark=bench,
                    trades=[x.as_dict() for x in closed + open_], config_hash=cfg.config_hash))
        if events:
            events.log("backtest_done", market=market, setup=name, trades=m["trades"],
                       win_rate=m["win_rate_pct"], avg_r=m["avg_r"], benchmark=bench.get("return_pct"))
    return results
