"""Halaman detail saham: pencarian ticker, data halaman, dan data chart (JSON).

Semua angka berasal dari provider + modul yang sama dengan pipeline (rule-based, tanpa AI).
Data stale/missing ditandai, tidak diisi.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta

import pandas as pd
import sqlalchemy as sa

from aldef.core import repo, schema
from aldef.core.calendars import for_market
from aldef.core.config import MARKETS
from aldef.core.timeutil import iso_utc, utcnow
from aldef.evaluation import performance
from aldef.modules import indicators as ind
from aldef.modules import trading
from aldef.modules.risk import round_to_tick
from aldef.providers.base import ProviderError

TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-^]{0,14}$")


class TickerNotFound(LookupError):
    def __init__(self, query: str, suggestions: list[dict]):
        super().__init__(query)
        self.query = query
        self.suggestions = suggestions


@dataclass
class Resolved:
    ticker: str
    market: str


# --- pencarian -------------------------------------------------------------------------------
def _symbol_universe(svc) -> list[dict]:
    """Daftar simbol lokal: watchlist, emiten IDX (CSV), tabel instruments, cache Nasdaq Trader."""
    cfg = svc.cfg
    out: dict[str, dict] = {}
    for m in MARKETS:
        for t in cfg.watchlist.for_market(m):
            out[t] = {"ticker": t, "market": m, "name": None}
    try:
        from aldef.providers.idx_symbols import IdxCsvSymbols

        for r in IdxCsvSymbols(cfg.data_dir / "idx_emiten.csv").symbols("IDX").itertuples():
            out[r.ticker] = {"ticker": r.ticker, "market": "IDX", "name": r.name or None}
    except Exception:
        pass
    if svc.engine is not None:
        i = schema.instruments
        with svc.engine.connect() as conn:
            for r in conn.execute(sa.select(i.c.ticker, i.c.market, i.c.name)):
                out.setdefault(r.ticker, {"ticker": r.ticker, "market": r.market, "name": r.name})
                if r.name and not out[r.ticker]["name"]:
                    out[r.ticker]["name"] = r.name
    for m in ("NASDAQ", "NYSE"):
        for r in _us_symbols(svc, m):
            out.setdefault(r["ticker"], r)
    return list(out.values())


def _us_symbols(svc, market: str) -> list[dict]:
    """Daftar resmi Nasdaq Trader, di-cache 24 jam di data/cache/ (tidak ikut repo)."""
    path = svc.cfg.data_dir / "cache" / f"symbols_{market}.csv"
    now = utcnow()
    if path.exists() and (now.timestamp() - path.stat().st_mtime) < 86400:
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
    else:
        try:
            from aldef.providers.nasdaqtrader import NasdaqTraderSymbols

            df = NasdaqTraderSymbols().symbols(market)
            path.parent.mkdir(parents=True, exist_ok=True)
            df.to_csv(path, index=False)
        except Exception:
            if not path.exists():
                return []
            df = pd.read_csv(path, dtype=str, keep_default_na=False)
    return [{"ticker": r.ticker, "market": market, "name": r.name} for r in df.itertuples()]


def resolve(svc, query: str) -> Resolved:
    q = re.sub(r"\s+", "", (query or "").upper())
    if not q or not TICKER_RE.match(q):
        raise TickerNotFound(query, [])
    if q.endswith(".JK"):
        return Resolved(q, "IDX")
    universe = _symbol_universe(svc)
    by_ticker = {u["ticker"]: u for u in universe}
    if q in by_ticker:
        return Resolved(q, by_ticker[q]["market"])
    if f"{q}.JK" in by_ticker:
        return Resolved(f"{q}.JK", "IDX")
    # Bukan AS & tidak ada di daftar lokal → coba sebagai emiten IDX langsung ke provider.
    try:
        df = svc.md.prices.daily_bars(f"{q}.JK", utcnow().date() - timedelta(days=14), utcnow().date())
        if not df.empty:
            return Resolved(f"{q}.JK", "IDX")
    except ProviderError:
        pass
    raise TickerNotFound(query, suggest(universe, q))


def suggest(universe: list[dict], q: str, limit: int = 12) -> list[dict]:
    q = q.upper()
    starts = [u for u in universe if u["ticker"].removesuffix(".JK").startswith(q)]
    named = [u for u in universe if u not in starts and u.get("name") and q in str(u["name"]).upper()]
    ranked = sorted(starts, key=lambda u: (len(u["ticker"]), u["ticker"])) + named
    return ranked[:limit]


# --- data halaman ------------------------------------------------------------------------------
def _f(v):
    return None if v is None or (isinstance(v, float) and pd.isna(v)) else float(v)


def _long_history(svc, ticker: str, market: str) -> pd.DataFrame | None:
    from aldef.evaluation.backtest import history

    try:
        return history(svc.cfg, svc.md, ticker, market, 5, svc.now_fn())
    except ProviderError:
        return None


def _bars(svc, ticker: str, market: str):
    return svc.md.daily(ticker, market, for_market(market, svc.cfg.settings))


def page_context(svc, ticker: str, market: str) -> dict:
    cfg = svc.cfg
    ccy = cfg.settings.markets[market].currency
    bars = _bars(svc, ticker, market)
    df = bars.df
    long = _long_history(svc, ticker, market)
    hist = long if long is not None and len(long) >= len(df) else df
    sector, sector_src, name = svc.instrument(ticker, market)
    if not name:  # fallback: daftar resmi (Nasdaq Trader / CSV emiten IDX)
        pool = _us_symbols(svc, market) if market in ("NASDAQ", "NYSE") else _symbol_universe(svc)
        name = next((u["name"] for u in pool if u["ticker"] == ticker and u.get("name")), None)

    summary = None
    if not df.empty:
        close = df["close"]
        last, prev = float(close.iloc[-1]), float(close.iloc[-2]) if len(close) > 1 else None
        y = hist.iloc[-252:]
        atr = _f(ind.atr(df, 14).iloc[-1])
        lv = ind.swing_levels(df, lookback=120, window=3)
        e20, e50, e200 = (_f(ind.ema(close, n).iloc[-1]) for n in (20, 50, 200))
        m = ind.macd(close)
        summary = {
            "last": last, "prev": prev,
            "change": last - prev if prev else None, "change_pct": (last / prev - 1) * 100 if prev else None,
            "open": float(df["open"].iloc[-1]), "high": float(df["high"].iloc[-1]), "low": float(df["low"].iloc[-1]),
            "volume": float(df["volume"].iloc[-1]),
            "high_52w": float(y["high"].max()), "low_52w": float(y["low"].min()),
            "avg_volume_20": _f(df["volume"].iloc[-20:].mean()),
            "avg_value_20": _f(ind.avg_value_traded(df, 20).iloc[-1]),
            "rel_volume": _f(ind.relative_volume(df["volume"], 20).iloc[-1]),
            "rsi": _f(ind.rsi(close, 14).iloc[-1]),
            "macd": _f(m.macd.iloc[-1]), "macd_signal": _f(m.signal.iloc[-1]), "macd_hist": _f(m.hist.iloc[-1]),
            "atr": atr, "atr_pct": atr / last * 100 if atr else None,
            "ema20": e20, "ema50": e50, "ema200": e200,
            "dist_ema": {k: ((last / v - 1) * 100 if v else None) for k, v in (("EMA20", e20), ("EMA50", e50), ("EMA200", e200))},
            "support": lv.nearest_support(last), "resistance": lv.nearest_resistance(last),
            "ret_1m": _ret(hist, 21), "ret_3m": _ret(hist, 63), "ret_1y": _ret(hist, 252),
        }

    bands = cfg.risk.markets[market].tick_size
    setups = []
    for s in trading.evaluate(bars, ccy, cfg.setups.for_market(market)):
        levels = None
        if s.entry and s.stop_loss and s.target:
            e, st, tg = (round_to_tick(s.entry, bands, "nearest"), round_to_tick(s.stop_loss, bands, "down"),
                         round_to_tick(s.target, bands, "down"))
            levels = {"entry": e, "stop": st, "target": tg,
                      "rr": (tg - e) / (e - st) if e > st else None,
                      "stop_pct": (st / e - 1) * 100, "target_pct": (tg / e - 1) * 100}
        need = trading.min_bars(cfg.setups.setups[s.setup])
        short = len(df) < need
        setups.append({"signal": s, "levels": levels,
                       "description": cfg.setups.setups[s.setup].description,
                       "passed": len(s.rules_passed), "total": len(s.rules),
                       # histori belum cukup (mis. saham baru IPO): indikator belum bisa dihitung
                       "history_short": short, "need": need, "have": len(df),
                       "sessions_left": max(need - len(df), 0),
                       "months_left": round(max(need - len(df), 0) / 21, 1)})

    regime = next((r for r in repo.latest_regimes(svc.engine) if r["market"] == market), None) \
        if svc.engine is not None else None
    news, recs, paper_rows, bt = [], [], [], []
    if svc.engine is not None:
        n = schema.news_items
        with svc.engine.connect() as conn:
            news = [dict(r._mapping) for r in conn.execute(
                sa.select(n).where(n.c.ticker == ticker).order_by(n.c.published_at.desc()).limit(15))]
        recs = repo.list_recommendations(svc.engine, ticker=ticker, limit=20)
        p = schema.paper_trades
        paper_rows = repo.fetch_all(svc.engine, sa.select(p).where(p.c.ticker == ticker).order_by(p.c.entry_at.desc()))
        bt = backtest_for_ticker(svc.engine, ticker, market, cfg.evaluation.backtest.risk_per_trade_pct)

    try:
        val = svc.valuation(ticker, market)
    except Exception:  # valuasi bersifat informasi; jangan gagalkan halaman
        val = None
    from aldef.modules import bearish as bearish_mod

    bear = bearish_mod.assess(bars, cfg.bearish, ticker) if cfg.bearish.enabled else None
    ipo = None
    if svc.engine is not None:
        ip = schema.ipos
        with svc.engine.connect() as conn:
            row = conn.execute(sa.select(ip).where(ip.c.ticker == ticker)).first()
        ipo = dict(row._mapping) if row else None
    first_session = hist.index[0].date() if hist is not None and not hist.empty else None

    return {"ticker": ticker, "market": market, "currency": ccy, "name": name, "sector": sector,
            "sessions": len(hist) if hist is not None else 0, "first_session": first_session, "ipo": ipo,
            "valuation": val, "bearish": bear,
            "options_available": cfg.options.enabled and market in cfg.options.markets,
            "new_listing": hist is not None and 0 < len(hist) < 60,
            "sector_source": sector_src, "bars": bars, "summary": summary, "setups": setups, "regime": regime,
            "news": news, "recs": recs, "paper": paper_rows, "backtests": bt,
            "lot_size": cfg.risk.markets[market].lot_size, "unit": cfg.risk.markets[market].unit,
            "benchmark": cfg.settings.markets[market].benchmark}


def _ret(df: pd.DataFrame, n: int):
    if df is None or len(df) <= n:
        return None
    return (float(df["close"].iloc[-1]) / float(df["close"].iloc[-1 - n]) - 1) * 100


def backtest_for_ticker(engine, ticker: str, market: str, risk_pct: float) -> list[dict]:
    from aldef.evaluation.report import latest_backtests

    out = []
    for b in latest_backtests(engine):
        if b["market"] != market:
            continue
        t = schema.backtest_runs
        with engine.connect() as conn:
            trades = conn.execute(sa.select(t.c.trades).where(t.c.id == b["id"])).scalar() or []
        mine = [x for x in trades if x["ticker"] == ticker]
        closed = [x for x in mine if x.get("reason")]
        m = performance.metrics([{"r_multiple": x["r_multiple"], "return_pct": x["return_pct"],
                                  "exit_date": x["exit_date"], "sessions": x["sessions"]} for x in closed], risk_pct)
        out.append({"setup": b["setup"], "period_start": b["period_start"], "period_end": b["period_end"],
                    "created_at": b["created_at"], "metrics": m, "trades": mine})
    return out


# --- data chart (JSON) -------------------------------------------------------------------------
def _series(s: pd.Series, decimals: int = 6) -> list[dict]:
    return [{"time": ts.strftime("%Y-%m-%d"), "value": round(float(v), decimals)}
            for ts, v in s.items() if v is not None and not pd.isna(v)]


def chart_payload(svc, ticker: str, market: str) -> dict:
    bars = _bars(svc, ticker, market)
    long = _long_history(svc, ticker, market)
    df = long if long is not None and len(long) >= len(bars.df) else bars.df
    if df.empty:
        return {"ticker": ticker, "market": market, "candles": [], "freshness": bars.freshness.value,
                "note": bars.note or "tidak ada data"}
    close = df["close"]
    m = ind.macd(close)
    candles = [{"time": ts.strftime("%Y-%m-%d"), "open": round(float(r.open), 6), "high": round(float(r.high), 6),
                "low": round(float(r.low), 6), "close": round(float(r.close), 6)} for ts, r in df.iterrows()]
    volume = [{"time": ts.strftime("%Y-%m-%d"), "value": float(r.volume), "up": bool(r.close >= r.open)}
              for ts, r in df.iterrows()]
    markers, levels = [], []
    if svc.engine is not None:
        for r in repo.list_recommendations(svc.engine, ticker=ticker, limit=50):
            day = (r.get("data_as_of") or r["created_at"]).date().isoformat()
            markers.append({"time": day, "kind": "rec", "action": r["action"], "status": r["status"],
                            "text": f"{r['action']} {r['status']}"})
        p = schema.paper_trades
        for t in repo.fetch_all(svc.engine, sa.select(p).where(p.c.ticker == ticker)):
            markers.append({"time": t["entry_at"].date().isoformat(), "kind": "paper_entry", "text": "Paper buy"})
            if t["exit_at"]:
                markers.append({"time": t["exit_at"].date().isoformat(), "kind": "paper_exit",
                                "text": f"Paper exit {t['exit_reason']} {t['r_multiple']:+.2f}R"
                                if t["r_multiple"] is not None else "Paper exit", "r": t["r_multiple"]})
            elif t["status"] == "open":
                levels += [{"kind": "stop", "price": t["stop_loss"], "title": "Stop (paper)"},
                           {"kind": "target", "price": t["target"], "title": "Target (paper)"},
                           {"kind": "entry", "price": t["entry_price"], "title": "Entry (paper)"}]
        for b in backtest_for_ticker(svc.engine, ticker, market, svc.cfg.evaluation.backtest.risk_per_trade_pct):
            for t in b["trades"]:
                markers.append({"time": t["entry_date"], "kind": "bt_entry", "setup": b["setup"], "text": ""})
                if t.get("exit_date"):
                    markers.append({"time": t["exit_date"], "kind": "bt_exit", "setup": b["setup"],
                                    "r": t["r_multiple"], "text": f"{t['r_multiple']:+.1f}R" if t["r_multiple"] is not None else ""})
    ccy = svc.cfg.settings.markets[market].currency
    bands = svc.cfg.risk.markets[market].tick_size
    for s in trading.evaluate(bars, ccy, svc.cfg.setups.for_market(market)):
        if s.triggered and s.entry and s.stop_loss and s.target:
            levels += [{"kind": "entry", "price": round_to_tick(s.entry, bands, "nearest"), "title": f"Entry {s.setup}"},
                       {"kind": "stop", "price": round_to_tick(s.stop_loss, bands, "down"), "title": f"Stop {s.setup}"},
                       {"kind": "target", "price": round_to_tick(s.target, bands, "down"), "title": f"Target {s.setup}"}]
    return {
        "ticker": ticker, "market": market, "currency": ccy,
        "freshness": bars.freshness.value, "as_of": iso_utc(bars.as_of), "provider": bars.provider, "note": bars.note,
        "candles": candles, "volume": volume,
        "ema20": _series(ind.ema(close, 20)), "ema50": _series(ind.ema(close, 50)), "ema200": _series(ind.ema(close, 200)),
        "rsi": _series(ind.rsi(close, 14), 2),
        "macd": _series(m.macd), "macd_signal": _series(m.signal), "macd_hist": _series(m.hist),
        "markers": sorted(markers, key=lambda x: x["time"]), "levels": levels,
        "price_decimals": 0 if ccy == "IDR" else 2,
    }


# --- ringkasan hasil "Analisa sekarang" (disimpan di sesi, ditampilkan sekali) ------------------
def _fmt(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, bool):
        return "ya" if v else "tidak"
    if isinstance(v, (int, float)):
        a = abs(v)
        if a >= 1e9:
            return f"{v / 1e9:,.2f} M"
        if a >= 1e6:
            return f"{v / 1e6:,.2f} jt"
        return f"{v:,.2f}"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_fmt(x) for x in v) + "]"
    return str(v)[:40]


def _rule_line(r) -> str:
    rule = r.rule.split(".", 1)[-1]
    if r.op and r.op != "is":
        return f"{rule}: {_fmt(r.value)} {r.op} {_fmt(r.threshold)}"
    return f"{rule}: {_fmt(r.value)}" + (f" — {r.message[:60]}" if r.message else "")


def analysis_summary(run, cfg) -> dict:
    """Ringkasan kompak (aman untuk cookie sesi) dari run `analyze` satu ticker."""
    t = run.tickers[0] if run.tickers else None
    out: dict = {"at": iso_utc(run.started_at), "ticker": t.ticker if t else None, "market": run.market,
                 "run_id": run.run_id, "outcome": "none", "headline": "", "reasons": [], "risk_failed": [],
                 "best": None, "rec": None, "report": None, "news": None, "data": None,
                 "regime": ({"value": run.regime.regime.value, "score": run.regime.score} if run.regime else None)}
    html_reports = [p for p in run.report_paths if p.endswith(".html") and "_analyze" in p]
    if html_reports:
        out["report"] = html_reports[0].replace("\\", "/").rsplit("/", 1)[-1]
    if t is None:
        out.update(outcome="error", headline="Analisa tidak menghasilkan data")
        return out
    if t.error:
        out.update(outcome="error", headline="Analisa gagal untuk saham ini", reasons=[t.error[:150]])
        return out
    if t.bars is not None:
        out["data"] = {"freshness": t.bars.freshness.value, "as_of": iso_utc(t.bars.as_of), "rows": len(t.bars.df)}
    if t.news is not None:
        out["news"] = {"count": len(t.news.items), "errors": len(t.news.errors), "score": t.news.score,
                       "tags": t.news.tags[:6]}
    if t.best is not None:
        out["best"] = {"setup": t.best.setup, "score": t.best.score, "triggered": t.best.triggered,
                       "failed": [_rule_line(r) for r in t.best.rules_failed][:6]}
    r = t.recommendation
    if r is not None:
        out["rec"] = {"id": t.stored_id or r.id, "created": t.created, "action": r.action.value,
                      "status": r.status.value, "total": r.scores.total, "entry": r.entry, "stop": r.stop_loss,
                      "target": r.target, "quantity": r.quantity, "unit": r.unit, "currency": r.currency}
        out["risk_failed"] = [_rule_line(x) for x in r.risk_reasons if not x.passed][:6]
        out["outcome"] = "rec"
        if r.status.value == "BLOCKED":
            out["headline"] = f"{r.action.value} — BLOCKED oleh aturan risk (tidak bisa di-approve)"
        else:
            out["headline"] = f"{r.action.value} — rekomendasi PENDING menunggu keputusan Anda"
        if not t.created:
            out["reasons"].append("Rekomendasi untuk sesi data yang sama sudah ada sebelumnya — tidak dibuat ulang.")
        return out
    if t.exit is not None:
        out.update(outcome="exit", headline=f"Saham ini ada di portfolio Anda → {t.exit.action.value}")
        out["reasons"] = [_rule_line(x) for x in t.exit.triggered_rules] or ["Tidak ada aturan keluar yang terpenuhi."]
        return out
    out["headline"] = "Tidak ada rekomendasi untuk saat ini"
    sc = cfg.scoring.thresholds
    if t.bars is not None and t.bars.freshness.value != "ok":
        out["reasons"].append(f"Data harga {t.bars.freshness.value} — sinyal tidak dibuat dari data yang tidak fresh.")
    if t.best is None:
        out["reasons"].append("Tidak ada setup yang aktif untuk pasar ini.")
    elif not t.best.triggered:
        need = trading.min_bars(cfg.setups.setups[t.best.setup])
        if t.bars is not None and len(t.bars.df) < need:
            out["reasons"].append(f"Histori baru {len(t.bars.df)} sesi; setup {t.best.setup} butuh minimal {need} sesi.")
        else:
            out["reasons"].append(f"Setup terbaik ({t.best.setup}) belum terpicu: skor trading {t.best.score:.0f} — "
                                  f"WATCH butuh ≥ {cfg.setups.watch_min_score:.0f} dan skor total ≥ {sc.watch_min_total:.0f}.")
    else:
        out["reasons"].append(f"Setup terpicu, tetapi skor total di bawah ambang BUY ({sc.buy_min_total:.0f}).")
    return out


# --- analisa opsi (condor / bear spread) ---------------------------------------------------------
def options_context(svc, ticker: str, market: str) -> dict:
    """Konteks halaman /saham/<t>/opsi. Hanya analisa — tidak ada order."""
    from aldef.modules import bearish as bearish_mod
    from aldef.modules import options as opt_mod
    from aldef.pipeline.runner import _earnings

    cfg = svc.cfg
    oc = cfg.options
    ctx = {"ticker": ticker, "market": market, "cfg": oc, "analysis": None, "error": None, "bearish": None,
           "available": oc.enabled and market in oc.markets}
    if not ctx["available"]:
        ctx["error"] = ("Pasar opsi saham hanya tersedia untuk saham AS (NASDAQ/NYSE)." if market == "IDX"
                        else "Analisa opsi dinonaktifkan di config/options.yaml.")
        return ctx
    bars = _bars(svc, ticker, market)
    spot = float(bars.df["close"].iloc[-1]) if bars is not None and not bars.df.empty else None
    bear = bearish_mod.assess(bars, cfg.bearish, ticker) if cfg.bearish.enabled else None
    ctx["bearish"], ctx["spot_as_of"] = bear, bars.as_of if bars is not None else None
    try:
        chain = svc.option_chain(ticker)
    except Exception as exc:  # provider gagal → tampilkan pesan, jangan 500
        ctx["error"] = f"Option chain gagal diambil ({exc.__class__.__name__}). Coba lagi nanti."
        return ctx
    earnings = _earnings(svc.corporate_events(ticker)) if oc.earnings_check else None
    ctx["analysis"] = opt_mod.analyze(chain, spot, svc.now_fn().date(), oc, earnings_dates=earnings,
                                      bearish_level=bear.level if bear else None)
    return ctx
