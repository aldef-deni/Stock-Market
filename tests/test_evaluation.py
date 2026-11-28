"""Fase 3: simulasi exit, biaya, metrik, konsistensi live vs backtest, mesin backtest."""

from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest
import sqlalchemy as sa

from aldef.core import schema
from aldef.core.config import MarketCosts
from aldef.core.marketdata import Bars
from aldef.core.models import Freshness
from aldef.evaluation import backtest, performance
from aldef.evaluation.simulate import buy_fill, fee, sell_fill, simulate_exit, trade_pnl
from aldef.modules import trading

UTC = timezone.utc
NO_COST = MarketCosts()
IDX_COST = MarketCosts(buy_fee_pct=0.15, sell_fee_pct=0.25, slippage_pct=0.10)


def bars(rows, start="2026-01-05"):
    idx = pd.bdate_range(start, periods=len(rows))
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx, dtype=float)


# --- simulate_exit ----------------------------------------------------------------------
def test_exit_stop():
    ex = simulate_exit(bars([[100, 101, 99, 100], [100, 100.5, 94, 95]]), stop=95, target=110, max_sessions=20)
    assert (ex.reason, ex.raw_price, ex.sessions, ex.index) == ("stop", 95, 2, 1)


def test_exit_target():
    ex = simulate_exit(bars([[100, 111, 99, 110]]), stop=95, target=110, max_sessions=20)
    assert (ex.reason, ex.raw_price) == ("target", 110)


def test_gap_down_exits_at_open_worse_than_stop():
    ex = simulate_exit(bars([[90, 92, 88, 91]]), stop=95, target=110, max_sessions=20)
    assert (ex.reason, ex.raw_price) == ("stop_gap", 90)


def test_gap_up_exits_at_open():
    ex = simulate_exit(bars([[115, 116, 114, 115]]), stop=95, target=110, max_sessions=20)
    assert (ex.reason, ex.raw_price) == ("target_gap", 115)


def test_same_bar_rule():
    b = bars([[100, 112, 94, 100]])
    assert simulate_exit(b, 95, 110, 20).reason == "stop"
    assert simulate_exit(b, 95, 110, 20, same_bar_rule="target_first").reason == "target"


def test_timeout_and_still_open():
    flat = bars([[100, 101, 99, 100.5]] * 5)
    ex = simulate_exit(flat, 95, 110, max_sessions=3)
    assert (ex.reason, ex.sessions, ex.raw_price) == ("timeout", 3, 100.5)
    ex2 = simulate_exit(flat, 95, 110, max_sessions=10)
    assert ex2.reason is None and ex2.sessions == 5


def test_entry_bar_ignores_gap_rule():
    # entry di open bar pertama (di bawah 'stop' palsu bila dihitung sebagai gap) tidak dianggap gap
    ex = simulate_exit(bars([[96, 97, 95.5, 96.5], [96, 97, 94, 95]]), 95.5, 110, 20, first_is_entry_bar=True)
    assert ex.reason == "stop" and ex.index == 0  # low bar pertama menyentuh stop 95.5


# --- biaya & P/L ---------------------------------------------------------------------------
def test_fills_and_fees():
    assert buy_fill(100, IDX_COST) == pytest.approx(100.1)
    assert sell_fill(100, IDX_COST) == pytest.approx(99.9)
    assert buy_fill(100, IDX_COST, slippage=False) == 100
    assert fee(1_000_000, 0.15, 0) == pytest.approx(1_500)
    assert fee(100, 0.15, 5) == 5  # minimal fee
    assert fee(0, 0.15, 5) == 0


def test_trade_pnl_r_multiple():
    p = trade_pnl(100, 110, 100, 95, NO_COST)
    assert p.net == 1000 and p.r_multiple == pytest.approx(2.0) and p.return_pct == pytest.approx(10.0)
    q = trade_pnl(100, 110, 100, 95, IDX_COST)
    fees = 100 * 100 * 0.0015 + 110 * 100 * 0.0025
    assert q.fees == pytest.approx(fees)
    assert q.r_multiple == pytest.approx((1000 - fees) / 500)
    assert trade_pnl(100, 95, 10, 95, NO_COST).r_multiple == pytest.approx(-1.0)


# --- metrik ------------------------------------------------------------------------------------
def _t(r, d, ret=None, s=5):
    return {"r_multiple": r, "return_pct": ret if ret is not None else r * 2, "exit_date": d, "sessions": s}


def test_metrics_known_values():
    tr = [_t(2, date(2026, 1, 1)), _t(-1, date(2026, 1, 2)), _t(-1, date(2026, 1, 3)), _t(3, date(2026, 1, 4))]
    m = performance.metrics(tr, risk_per_trade_pct=1.0)
    assert m["trades"] == 4 and m["win_rate_pct"] == 50.0
    assert m["avg_r"] == 0.75 and m["expectancy_r"] == 0.75 and m["total_r"] == 3.0
    assert m["profit_factor"] == 2.5
    assert m["max_drawdown_r"] == 2.0          # puncak +2R lalu turun ke 0R
    eq = 1.02 * 0.99 * 0.99 * 1.03
    assert m["total_return_pct"] == pytest.approx((eq - 1) * 100, abs=1e-3)
    assert m["max_drawdown_pct"] == pytest.approx((1.02 - 1.02 * 0.99 * 0.99) / 1.02 * 100, abs=1e-3)
    assert m["avg_win_r"] == 2.5 and m["avg_loss_r"] == -1.0


def test_metrics_order_by_exit_date():
    a = performance.metrics([_t(-1, date(2026, 1, 1)), _t(2, date(2026, 1, 2))])
    b = performance.metrics([_t(2, date(2026, 1, 2)), _t(-1, date(2026, 1, 1))])
    assert a["max_drawdown_r"] == b["max_drawdown_r"] == 1.0


def test_metrics_empty():
    m = performance.metrics([])
    assert m["trades"] == 0 and m["win_rate_pct"] is None


def test_benchmark():
    df = bars([[100, 100, 100, 100], [100, 100, 100, 80], [100, 100, 100, 120]])
    b = performance.benchmark(df, "^JKSE", date(2026, 1, 5), date(2026, 1, 7), "fake")
    assert b["return_pct"] == 20.0 and b["max_drawdown_pct"] == 20.0
    assert performance.benchmark(None, "^JKSE", date(2026, 1, 5), date(2026, 1, 7), "fake")["return_pct"] is None


# --- konsistensi live vs backtest ----------------------------------------------------------------
@pytest.mark.parametrize("setup_name", ["breakout_volume", "pullback_ema"])
def test_backtest_rows_match_live_evaluation(cfg, setup_name):
    """indicator_frame pada histori penuh di bar t == evaluate_setup pada histori s/d t (tanpa lookahead)."""
    from tests.test_trading import breakout_frame, pullback_frame
    df = breakout_frame() if setup_name == "breakout_volume" else pullback_frame()
    setup = cfg.setups.setups[setup_name]
    frame = trading.indicator_frame(setup, df)
    rng = np.random.default_rng(0)
    for t in sorted(rng.choice(np.arange(210, len(df)), size=12, replace=False)):
        live = trading.evaluate_setup(setup_name, setup,
                                      Bars("X", "NASDAQ", "fake", df.iloc[:t + 1], None, None, Freshness.OK, 0, ""), "USD")
        ctx = trading.RowContext(n_bars=t + 1)
        rules, _, trig, score, entry, stop, target = trading.evaluate_row(
            setup_name, setup, trading.row_values(frame, t), ctx, "USD")
        assert trig == live.triggered and score == live.score
        assert [r.passed for r in rules] == [r.passed for r in live.rules]
        assert entry == pytest.approx(live.entry) and stop == pytest.approx(live.stop_loss)


# --- mesin backtest ------------------------------------------------------------------------------
def breakout_then_rally():
    from tests.test_trading import breakout_frame
    df = breakout_frame(volume=2_000_000).copy()
    last = df.iloc[-1]
    rows = []
    price = float(last["close"])
    for i in range(15):  # reli kuat setelah breakout → target tersentuh
        o = price * 1.002
        price *= 1.02
        rows.append([o, price * 1.005, o * 0.997, price, 1_000_000.0])
    idx = pd.bdate_range(df.index[-1] + pd.Timedelta(days=1), periods=len(rows))
    return pd.concat([df, pd.DataFrame(rows, columns=df.columns, index=idx)])


def test_backtest_ticker_takes_breakout_and_hits_target(cfg):
    df = breakout_then_rally()
    setup = cfg.setups.setups["breakout_volume"]
    trades = backtest.backtest_ticker(df, "BRKO", "NASDAQ", "breakout_volume", setup, cfg)
    t0 = next(t for t in trades if t.signal_date == breakout_then_rally().index[-16].date())
    costs = cfg.evaluation.costs["NASDAQ"]
    sig_i = df.index.get_loc(pd.Timestamp(t0.signal_date))
    assert t0.entry_date == df.index[sig_i + 1].date()                 # entry di open bar berikutnya
    from aldef.modules.risk import round_to_tick
    raw = round_to_tick(float(df["open"].iloc[sig_i + 1]), cfg.risk.markets["NASDAQ"].tick_size, "nearest")
    assert t0.entry_price == pytest.approx(raw * (1 + costs.slippage_pct / 100))
    assert t0.reason in ("target", "target_gap") and t0.r_multiple > 2.0
    assert t0.stop < t0.entry_price < t0.target


def test_one_position_per_ticker(cfg):
    trades = backtest.backtest_ticker(breakout_then_rally(), "BRKO", "NASDAQ", "breakout_volume",
                                      cfg.setups.setups["breakout_volume"], cfg)
    for a, b in zip(trades, trades[1:]):
        assert b.signal_date > a.exit_date


def test_run_backtest_saves_results(cfg, engine, tmp_path):
    from aldef.core.marketdata import MarketData
    from aldef.core.storage import ParquetCache
    from tests.fakes import FakeFxProvider, FakePriceProvider, make_bars

    app = cfg.model_copy(update={"settings": cfg.settings.model_copy(update={
        "app": cfg.settings.app.model_copy(update={"data_dir": str(tmp_path)})})})
    bench = make_bars("XNYS", date(2021, 1, 4), date(2026, 11, 30), start_price=100, drift=0.0003, vol=0.01)
    md = MarketData(FakePriceProvider({"BRKO": breakout_then_rally(), "^IXIC": bench}), FakeFxProvider(),
                    ParquetCache(tmp_path / "c"), now_fn=lambda: datetime(2026, 12, 31, 22, tzinfo=UTC))
    now = datetime(2026, 12, 31, 22, tzinfo=UTC)
    res = backtest.run_backtest(app, md, "NASDAQ", setup_names=["breakout_volume"], tickers=["BRKO", "MISSING"],
                                years=2, engine=engine, now=now)
    r = res[0]
    assert r.metrics["trades"] >= 1 and r.benchmark["return_pct"] is not None
    assert "MISSING" in r.data_issues
    row = engine.connect().execute(sa.select(schema.backtest_runs)).one()
    assert row.setup == "breakout_volume" and row.metrics["trades"] == r.metrics["trades"]
    assert row.params["costs"]["slippage_pct"] == 0.05 and row.trades
