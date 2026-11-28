"""Orchestrator / pipeline runner (pengganti "Chief Agent") — sepenuhnya rule-based.

Per pasar & job:
1. market  → regime
2. kurs USD/IDR
3. portfolio → valuasi + eksposur
4. per ticker (watchlist ∪ posisi): trading → news → portfolio score → scoring → risk
5. rekomendasi (PENDING / BLOCKED) → database (dedupe per sesi data)
6. IPO (premarket), dividen, laporan Markdown + HTML

Tidak ada pemanggilan LLM/AI dan tidak ada koneksi broker.
"""

from __future__ import annotations

import traceback
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable

from sqlalchemy.engine import Engine

from aldef.core import repo
from aldef.core.calendars import for_market
from aldef.core.config import AppConfig
from aldef.core.events import EventLogger
from aldef.core.marketdata import Bars, MarketData
from aldef.core.models import (
    Action, DataFreshness, DataPoint, Freshness, Recommendation, RiskVerdict, RuleResult, Source,
)
from aldef.core.timeutil import to_display, utcnow
from aldef.modules import bearish as bearish_mod
from aldef.modules import ipo as ipo_mod
from aldef.modules import market as market_mod
from aldef.modules import news as news_mod
from aldef.modules import portfolio as pf_mod
from aldef.modules import risk as risk_mod
from aldef.modules import trading
from aldef.pipeline import scoring
from aldef.providers.base import CorporateEvent, NewsProvider

JOBS = ("premarket", "intraday", "postclose", "analyze", "manual")  # manual = tombol Refresh dashboard


# --- layanan yang bisa diganti (untuk test) ---------------------------------------------
@dataclass
class Services:
    cfg: AppConfig
    md: MarketData
    events: EventLogger
    engine: Engine | None = None
    news_providers: Callable[[str], list[NewsProvider]] | None = None
    sector_fn: Callable[[str, str], tuple[str | None, str | None]] | None = None
    corporate_events_fn: Callable[[str], list[CorporateEvent]] | None = None
    ipo_records_fn: Callable[[str], list] | None = None
    macro_fn: Callable[[str], object] | None = None          # None = FRED / CSV BI sungguhan
    fundamentals_fn: Callable[[str, str], dict | None] | None = None   # None = provider sungguhan
    options_fn: Callable[[str], object] | None = None        # ticker -> modules.options.OptionChain | None
    now_fn: Callable[[], datetime] = utcnow

    def __post_init__(self):
        self._news_cache: dict[str, list[NewsProvider]] = {}
        self._idx_sectors: dict[str, str] | None = None
        self._options_cache: dict[str, tuple[datetime, object]] = {}

    # --- default implementations ---
    def providers_for(self, market: str) -> list[NewsProvider]:
        if self.news_providers is not None:
            return self.news_providers(market)
        if market not in self._news_cache:
            self._news_cache[market] = news_mod.build_providers(self.cfg.news, market, self.cfg.root)
        return self._news_cache[market]

    def instrument(self, ticker: str, market: str) -> tuple[str | None, str | None, str | None]:
        """(sektor, sumber, nama perusahaan)."""
        if self.sector_fn is not None:
            out = tuple(self.sector_fn(ticker, market))
            return (out + (None,))[:3] if len(out) == 2 else out
        if market == "IDX":
            if self._idx_sectors is None:
                from aldef.providers.idx_symbols import IdxCsvSymbols

                try:
                    df = IdxCsvSymbols(self.cfg.data_dir / "idx_emiten.csv").symbols("IDX")
                    self._idx_sectors = {r.ticker: ((r.sector or None), (r.name or None)) for r in df.itertuples()}
                except Exception:
                    self._idx_sectors = {}
            sector, name = self._idx_sectors.get(ticker, (None, None))
            return sector, "idx_emiten.csv", name
        inst = repo.get_instrument(self.engine, ticker)
        if inst and inst.get("sector") and inst["updated_at"] > self.now_fn() - timedelta(days=30):
            return inst["sector"], inst["source"], inst.get("name")
        try:
            prof = self.md.prices.profile(ticker)
        except Exception:
            inst = inst or {}
            return inst.get("sector"), inst.get("source"), inst.get("name")
        repo.upsert_instrument(self.engine, ticker=ticker, market=market, exchange=market, name=prof.name,
                               sector=prof.sector, industry=prof.industry, board=None,
                               currency=self.cfg.settings.markets[market].currency,
                               unit=self.cfg.risk.markets[market].unit,
                               lot_size=self.cfg.risk.markets[market].lot_size, is_etf=False,
                               source=prof.provider, updated_at=self.now_fn())
        return prof.sector, prof.provider, prof.name

    def corporate_events(self, ticker: str) -> list[CorporateEvent]:
        if self.corporate_events_fn is not None:
            return self.corporate_events_fn(ticker)
        try:
            return self.md.prices.corporate_events(ticker)
        except Exception as exc:
            self.events.log("corporate_events_error", "WARNING", ticker=ticker, error=str(exc))
            return []

    def fundamentals(self, ticker: str, market: str) -> tuple[dict | None, datetime | None]:
        """(data fundamental, waktu ambil). Cache DB `cache_days`; gagal → cache lama atau None."""
        if self.fundamentals_fn is not None:
            return self.fundamentals_fn(ticker, market), self.now_fn()
        if not self.cfg.valuation.enabled:
            return None, None
        row = repo.get_fundamentals(self.engine, ticker)
        now = self.now_fn()
        if row and row["fetched_at"] > now - timedelta(days=self.cfg.valuation.cache_days):
            return row["data"], row["fetched_at"]
        try:
            data = self.md.prices.fundamentals(ticker)
        except Exception as exc:
            self.events.log("fundamentals_error", "WARNING", ticker=ticker, error=str(exc)[:200])
            return (row["data"], row["fetched_at"]) if row else (None, None)
        repo.save_fundamentals(self.engine, ticker=ticker, market=market, data=data, fetched_at=now)
        return data, now

    def valuation(self, ticker: str, market: str):
        from aldef.modules import valuation as val_mod

        data, at = self.fundamentals(ticker, market)
        ccy = self.cfg.settings.markets[market].currency
        peers = repo.sector_pes(self.engine, market, (data or {}).get("sector"), ticker) if data else []
        return val_mod.assess(data, ccy, self.cfg.valuation, peer_pes=peers, fetched_at=at)

    def option_chain(self, ticker: str):
        """Option chain untuk jatuh tempo terdekat ke target_dte (config/options.yaml); cache in-memory.
        Kembalikan modules.options.OptionChain atau None. Error provider → dilempar (ditampilkan halaman)."""
        from aldef.modules import options as opt_mod

        if self.options_fn is not None:
            return self.options_fn(ticker)
        oc = self.cfg.options
        now = self.now_fn()
        hit = self._options_cache.get(ticker)
        if hit and hit[0] > now - timedelta(minutes=oc.cache_minutes):
            return hit[1]
        expiries = self.md.prices.option_expiries(ticker)
        exp = opt_mod.choose_expiry(expiries, now.date(), oc)
        chain = None
        if exp is not None:
            calls, puts = self.md.prices.option_chain(ticker, exp)
            chain = opt_mod.OptionChain(ticker, exp, calls, puts, now, self.md.prices.name, expiries)
        else:
            chain = opt_mod.OptionChain(ticker, None, None, None, now, self.md.prices.name, expiries)
        self._options_cache[ticker] = (now, chain)
        return chain

    def ipo_records(self, market: str) -> list:
        if self.ipo_records_fn is not None:
            return self.ipo_records_fn(market)
        from aldef.providers.ipo_calendar import IdxIpoCsv, NasdaqIpoCalendar

        if market == "IDX":
            return IdxIpoCsv(self.cfg.data_dir / "ipo_idx.csv").calendar("IDX")
        today = self.now_fn().date()
        months = sorted({today.strftime("%Y-%m"), (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")})
        return NasdaqIpoCalendar().calendar(market, months)


# --- hasil ---------------------------------------------------------------------------------
@dataclass
class TickerResult:
    ticker: str
    market: str
    bars: Bars | None = None
    signals: list = field(default_factory=list)
    best: trading.TradeSignal | None = None
    news: news_mod.NewsAssessment | None = None
    sector: str | None = None
    portfolio_score: float | None = None
    exit: pf_mod.ExitSignal | None = None
    bearish: bearish_mod.BearishAssessment | None = None
    valuation: object | None = None             # modules.valuation.ValuationAssessment
    risk: risk_mod.RiskResult | None = None
    recommendation: Recommendation | None = None
    stored_id: str | None = None
    created: bool = False
    error: str | None = None


@dataclass
class MarketRun:
    run_id: str
    market: str
    job: str
    started_at: datetime
    finished_at: datetime | None = None
    regime: market_mod.MarketRegime | None = None
    usdidr: DataPoint | None = None
    snapshot: pf_mod.PortfolioSnapshot | None = None
    portfolio_note: str | None = None
    tickers: list[TickerResult] = field(default_factory=list)
    dividends: list[dict] = field(default_factory=list)
    ipos: list[ipo_mod.IpoStats] = field(default_factory=list)
    ipo_error: str | None = None
    report_paths: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    paper: object | None = None                 # evaluation.paper.SyncResult (job postclose)

    @property
    def recommendations(self) -> list[Recommendation]:
        return [t.recommendation for t in self.tickers if t.recommendation is not None]


# --- helpers -------------------------------------------------------------------------------
def new_run_id(job: str, market: str, now: datetime) -> str:
    return f"{job}-{market}-{now:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"[:40]


def new_rec_id(market: str, ticker: str, now: datetime) -> str:
    clean = ticker.replace(".JK", "").replace("^", "").replace(".", "")[:10]
    return f"{now:%Y%m%d}-{market}-{clean}-{uuid.uuid4().hex[:8]}"[:40]


def _prefixed(prefix: str, rules: list[RuleResult]) -> list[RuleResult]:
    return [r.model_copy(update={"rule": f"{prefix}.{r.rule}"}) for r in rules]


def _earnings(events: list[CorporateEvent]) -> list[date] | None:
    """None = tidak diketahui (provider tidak memberi jadwal earnings sama sekali)."""
    dates = [e.date for e in events if e.kind == "earnings"]
    return dates or None


# --- per ticker ----------------------------------------------------------------------------
def analyze_ticker(svc: Services, ticker: str, market: str, *, regime: market_mod.MarketRegime,
                   usdidr: DataPoint | None, snapshot: pf_mod.PortfolioSnapshot, run_id: str | None,
                   job: str) -> TickerResult:
    cfg = svc.cfg
    now = svc.now_fn()
    ccy = cfg.settings.markets[market].currency
    res = TickerResult(ticker, market)
    cal = for_market(market, cfg.settings)

    bars = svc.md.daily(ticker, market, cal, run_id=run_id)
    res.bars = bars
    res.signals = trading.evaluate(bars, ccy, cfg.setups.for_market(market))
    for s in res.signals:
        repo.save_signal(svc.engine, run_id=run_id, signal=s, created_at=now)
    res.best = trading.best_signal(res.signals)
    if cfg.bearish.enabled:
        res.bearish = bearish_mod.assess(bars, cfg.bearish, ticker)
        repo.save_bearish(svc.engine, run_id=run_id, market=market, assessment=res.bearish, created_at=now)

    sector, sector_src, company = svc.instrument(ticker, market)
    res.sector = sector
    res.news = news_mod.gather_and_assess(ticker, market, cfg.news, svc.providers_for(market),
                                          engine=svc.engine, events=svc.events, run_id=run_id, now=now,
                                          aliases=news_mod.aliases_for(ticker, company))
    corp = svc.corporate_events(ticker)

    held_pos = next((pv for pv in snapshot.positions if pv.ticker == ticker), None)
    sources: list[Source] = [bars.source] + list(regime.sources)
    if usdidr is not None:
        sources.append(usdidr.source)
    sources += res.news.sources
    if sector_src:
        sources.append(Source(provider=sector_src, note=f"sektor: {sector or '-'}"))
    sources += [Source(provider=e.provider, as_of=e.fetched_at, note=f"{e.kind} {e.date.isoformat()}") for e in corp]

    freshness = DataFreshness(provider=bars.provider, as_of=bars.as_of, status=bars.freshness)
    market_score = regime.score if regime.regime != market_mod.Regime.UNKNOWN else 0.0

    # --- saham yang dimiliki: SELL / HOLD ------------------------------------------------
    if held_pos is not None:
        res.exit = pf_mod.exit_signal(held_pos, bars, cfg.portfolio,
                                      bearish=res.bearish if cfg.bearish.portfolio_exit else None)
        if res.exit.action != Action.SELL:
            return res
        rin = risk_mod.RiskInput(market=market, ticker=ticker, currency=ccy, entry=res.exit.price,
                                 stop_loss=held_pos.position.stop_loss, target=held_pos.position.target,
                                 today=now.date(), data_freshness=bars.freshness, usdidr=usdidr)
        rr = risk_mod.evaluate_exit(rin, cfg.risk)
        res.risk = rr
        scores = scoring.build_scores(market_score, res.best.score if res.best else 0, res.news.score, 0, cfg.scoring)
        exit_rules = _prefixed("portfolio", res.exit.rules)
        rec = Recommendation(
            id=new_rec_id(market, ticker, now), created_at=now, market=market, ticker=ticker, currency=ccy,
            action=Action.SELL, setup="exit_rules", entry=res.exit.price,
            stop_loss=held_pos.position.stop_loss, target=held_pos.position.target,
            quantity=held_pos.position.quantity, unit=held_pos.position.unit, scores=scores,
            rules_passed=[r for r in exit_rules if r.passed], rules_failed=[r for r in exit_rules if not r.passed],
            risk_verdict=rr.verdict, risk_reasons=_prefixed("risk", rr.rules), data_freshness=freshness,
            sources=sources,
        )
        return _store(svc, res, rec, run_id, job)

    # --- kandidat baru: BUY / WATCH -------------------------------------------------------
    best = res.best
    if best is None:
        return res
    pscore, prules = pf_mod.candidate_score(ticker, sector, ccy, snapshot, cfg.risk, cfg.portfolio)
    res.portfolio_score = pscore
    val = svc.valuation(ticker, market)
    res.valuation = val
    if val.source is not None and val.score is not None:
        sources.append(val.source)
    scores = scoring.build_scores(market_score, best.score, res.news.score, pscore, cfg.scoring, valuation=val.score)
    action, score_rules = scoring.entry_action(best.triggered, best.score, scores.total, cfg.scoring,
                                               cfg.setups.watch_min_score)
    svc.events.log("ticker_scored", run_id=run_id, ticker=ticker, setup=best.setup, triggered=best.triggered,
                   scores=scores.model_dump(), action=action.value if action else None)
    if action is None:
        return res

    rin = risk_mod.RiskInput(
        market=market, ticker=ticker, currency=ccy, entry=best.entry, stop_loss=best.stop_loss,
        target=best.target, today=now.date(), data_freshness=bars.freshness, regime=regime.regime.value,
        sector=sector, earnings_dates=_earnings(corp), suspended=res.news.suspended, usdidr=usdidr,
        positions=snapshot.exposures(), reference_price=best.entry,
        bearish_level=res.bearish.level if res.bearish else None,
    )
    rr = risk_mod.evaluate_buy(rin, cfg.risk)
    res.risk = rr
    all_rules = (_prefixed("trading", best.rules) + _prefixed("market", regime.rules)
                 + _prefixed("news", res.news.rules) + _prefixed("portfolio", prules)
                 + _prefixed("valuation", val.rules)
                 + _prefixed("scoring", score_rules))
    rec = Recommendation(
        id=new_rec_id(market, ticker, now), created_at=now, market=market, ticker=ticker, currency=ccy,
        action=action, setup=best.setup, entry=rr.entry, stop_loss=rr.stop_loss, target=rr.target,
        quantity=rr.quantity, unit=rr.unit, max_loss=rr.max_loss, max_loss_idr=rr.max_loss_idr,
        reward_risk=rr.reward_risk, scores=scores,
        rules_passed=[r for r in all_rules if r.passed], rules_failed=[r for r in all_rules if not r.passed],
        risk_verdict=rr.verdict, risk_reasons=_prefixed("risk", rr.rules), data_freshness=freshness,
        sources=sources,
    )
    return _store(svc, res, rec, run_id, job)


def _store(svc: Services, res: TickerResult, rec: Recommendation, run_id: str | None, job: str) -> TickerResult:
    res.recommendation = rec
    if svc.engine is not None:
        res.stored_id, res.created = repo.save_recommendation(svc.engine, rec, run_id=run_id, job=job)
    svc.events.log("recommendation", run_id=run_id, ticker=rec.ticker, rec_id=res.stored_id or rec.id,
                   created=res.created, action=rec.action.value, status=rec.status.value,
                   risk_verdict=rec.risk_verdict.value, total=rec.scores.total,
                   risk_failed=[r.rule for r in rec.risk_reasons if not r.passed])
    return res


# --- per pasar -----------------------------------------------------------------------------
def load_snapshot(svc: Services, usdidr: DataPoint | None, run_id: str | None):
    cfg = svc.cfg
    path = cfg.path(cfg.portfolio.file)
    pf, note = pf_mod.load_portfolio(path)
    prices: dict[str, Bars] = {}
    for p in pf.positions:
        prices[p.ticker] = svc.md.daily(p.ticker, p.market, for_market(p.market, cfg.settings), run_id=run_id)
    return pf, pf_mod.value_portfolio(pf, prices, cfg.risk, usdidr), note


def run_market(svc: Services, market: str, job: str, *, tickers: list[str] | None = None,
               with_ipo: bool | None = None, write_report: bool = True) -> MarketRun:
    if job not in JOBS:
        raise ValueError(f"job tidak dikenal: {job}")
    cfg = svc.cfg
    now = svc.now_fn()
    run = MarketRun(new_run_id(job, market, now), market, job, now)
    repo.start_run(svc.engine, run_id=run.run_id, market=market, job=job, started_at=now,
                   config_hash=cfg.config_hash)
    svc.events.log("run_started", run_id=run.run_id, market=market, job=job, config_hash=cfg.config_hash)
    status, error = "ok", None
    try:
        run.regime = market_mod.gather_and_assess(market, cfg, svc.md, run_id=run.run_id, macro_fn=svc.macro_fn)
        repo.save_regime(svc.engine, run_id=run.run_id, regime=run.regime, created_at=now)
        svc.events.log("regime", run_id=run.run_id, market=market, regime=run.regime.regime.value,
                       score=run.regime.score, reason=run.regime.reason)
        run.usdidr = svc.md.usdidr(run_id=run.run_id)
        pf, run.snapshot, run.portfolio_note = load_snapshot(svc, run.usdidr, run.run_id)

        held_here = [p.ticker for p in pf.positions if p.market == market]
        base = tickers if tickers is not None else cfg.watchlist.for_market(market)
        universe = list(dict.fromkeys(base + (held_here if job != "analyze" else [])))
        if job == "intraday":
            universe = held_here  # data harian: intraday hanya memeriksa ulang posisi
        for t in universe:
            try:
                run.tickers.append(analyze_ticker(svc, t, market, regime=run.regime, usdidr=run.usdidr,
                                                  snapshot=run.snapshot, run_id=run.run_id, job=job))
            except Exception as exc:  # satu ticker gagal tidak menghentikan run
                msg = f"{t}: {exc!r}"
                run.errors.append(msg)
                run.tickers.append(TickerResult(t, market, error=repr(exc)))
                svc.events.log("ticker_error", "ERROR", run_id=run.run_id, ticker=t, error=repr(exc),
                               trace=traceback.format_exc(limit=5))

        held_events = []
        for p in pf.positions:
            if p.market == market:
                held_events += svc.corporate_events(p.ticker)
        run.dividends = [d for d in pf_mod.upcoming_dividends(pf, now.date(), cfg.portfolio.dividend_lookahead_days,
                                                               held_events)
                         if next((p.market for p in pf.positions if p.ticker == d["ticker"]), None) == market]

        if with_ipo if with_ipo is not None else job == "premarket":
            try:
                recs = svc.ipo_records(market)
                cal = for_market(market, cfg.settings)

                def fetch(t):
                    return svc.md.daily(t, market, cal, run_id=run.run_id).df

                run.ipos = ipo_mod.analyze(recs, fetch, now.date())
                for st in run.ipos:  # valuasi IPO yang sudah listing (informasi; tanpa analisa prospektus)
                    if st.sessions:
                        try:
                            v = svc.valuation(st.record.ticker, market)
                            st.valuation = {"score": v.score, "pe": v.values.get("pe"), "ps": v.values.get("ps"),
                                            "market_cap": v.values.get("market_cap"),
                                            "profitable": (v.values.get("profit_margin") or 0) > 0}
                        except Exception:
                            st.valuation = None
                ipo_mod.save_stats(svc.engine, run.ipos)
            except Exception as exc:
                run.ipo_error = str(exc)
                svc.events.log("ipo_error", "WARNING", run_id=run.run_id, market=market, error=str(exc))
        if job == "postclose" and svc.engine is not None:
            # Fase 3: perbarui paper trading (APPROVED) & laporan kinerja setelah sesi ditutup.
            try:
                from aldef.evaluation import paper
                from aldef.evaluation import report as perf_report

                run.paper = paper.sync(svc)
                run.report_paths += [str(p) for p in perf_report.write(
                    perf_report.build(svc.engine, cfg, svc.md, now), cfg)]
            except Exception as exc:
                run.errors.append(f"paper/performance: {exc!r}")
                svc.events.log("paper_sync_failed", "ERROR", run_id=run.run_id, error=repr(exc),
                               trace=traceback.format_exc(limit=6))
    except Exception as exc:
        status, error = "error", repr(exc)
        run.errors.append(repr(exc))
        svc.events.log("run_failed", "ERROR", run_id=run.run_id, error=repr(exc),
                       trace=traceback.format_exc(limit=8))
        raise
    finally:
        run.finished_at = svc.now_fn()
        if write_report and status == "ok":
            from aldef.reporting.render import write_reports

            run.report_paths = [str(p) for p in write_reports(run, cfg)] + run.report_paths
        repo.finish_run(svc.engine, run_id=run.run_id, finished_at=run.finished_at, status=status, error=error)
        svc.events.log("run_finished", run_id=run.run_id, status=status,
                       recommendations=len(run.recommendations), errors=len(run.errors),
                       reports=run.report_paths)
    return run


def analyze_single(svc: Services, ticker: str, market: str) -> MarketRun:
    """CLI `analyze --ticker`: jalankan pipeline penuh untuk satu ticker (tanpa IPO)."""
    return run_market(svc, market, "analyze", tickers=[ticker], with_ipo=False)


def report_date(run: MarketRun, tz: str) -> date:
    return to_display(run.started_at, tz).date()
