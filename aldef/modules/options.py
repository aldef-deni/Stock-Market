"""Analisa strategi opsi — HANYA ANALISA (tanpa eksekusi order, tanpa broker). Ambang di config/options.yaml.

Hanya saham AS (NASDAQ/NYSE); IDX tidak memiliki pasar opsi saham.

Strategi (1 kontrak = `contract_size` lembar, harga "natural": jual di bid, beli di ask — konservatif):
- bear_call_spread (bearish ringan, kredit): jual call K1 ≥ S + k·EM, beli call K2 > K1
      kredit = bid(K1) − ask(K2);  max profit = kredit;  max loss = (K2 − K1) − kredit;  BE = K1 + kredit
- bear_put_spread (bearish, debit): beli put K1 ≈ S (ATM), jual put K2 < K1
      debit = ask(K1) − bid(K2);  max loss = debit;  max profit = (K1 − K2) − debit;  BE = K1 − debit
- iron_condor (netral, kredit): bear call spread + bull put spread (jual put K3 ≤ S − k·EM, beli put K4 < K3)
      kredit = total kedua sisi;  max loss = lebar terbesar − kredit;  BE = K3 − kredit dan K1 + kredit

Expected move EM = S × IV_ATM × √(DTE/365). Peluang profit (perkiraan) memakai model lognormal tanpa drift:
P(S_T < X) = Φ((ln(X/S) + σ²T/2) / (σ√T)). Ini perkiraan statistik, BUKAN jaminan.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime

import pandas as pd

from aldef.core.config import OptionsConfig
from aldef.core.models import RuleResult
from aldef.core.rules import check, flag

CHAIN_COLUMNS = ("contract", "strike", "bid", "ask", "last", "iv", "oi", "volume")
STRATEGIES = {
    "bear_call_spread": ("Bear call spread", "bearish ringan", "kredit"),
    "bear_put_spread": ("Bear put spread", "bearish", "debit"),
    "iron_condor": ("Iron condor", "netral (sideways)", "kredit"),
}


@dataclass
class OptionChain:
    ticker: str
    expiry: date
    calls: pd.DataFrame
    puts: pd.DataFrame
    fetched_at: datetime | None = None
    provider: str = "yfinance"
    expiries: list[date] = field(default_factory=list)


@dataclass
class Leg:
    side: str            # "jual" | "beli"
    kind: str            # "call" | "put"
    strike: float
    bid: float | None
    ask: float | None
    iv: float | None
    oi: int
    contract: str | None = None
    volume: int = 0

    @property
    def liquidity(self) -> int:
        """max(open interest, volume hari ini) — Yahoo sering melaporkan OI 0 untuk strike yang aktif."""
        return max(self.oi, self.volume)

    @property
    def mid(self) -> float | None:
        if self.bid is None or self.ask is None:
            return None
        return (self.bid + self.ask) / 2

    @property
    def spread_pct(self) -> float | None:
        m = self.mid
        if m is None or m <= 0:
            return None
        return round((self.ask - self.bid) / m * 100, 2)


@dataclass
class Strategy:
    name: str
    label: str
    bias: str
    kind: str                     # "kredit" | "debit"
    legs: list[Leg]
    rules: list[RuleResult]
    net: float | None = None      # kredit (+) atau debit (+) per lembar, harga natural
    net_mid: float | None = None
    width: float | None = None
    max_profit: float | None = None   # per kontrak
    max_loss: float | None = None     # per kontrak
    breakevens: list[float] = field(default_factory=list)
    pop: float | None = None          # % perkiraan peluang profit saat jatuh tempo
    feasible: bool = False
    score: float | None = None

    @property
    def reward_risk(self) -> float | None:
        if not self.max_loss or self.max_profit is None or self.max_loss <= 0:
            return None
        return round(self.max_profit / self.max_loss, 2)


@dataclass
class OptionsAnalysis:
    ticker: str
    spot: float | None
    expiry: date | None
    dte: int | None
    iv_atm: float | None
    expected_move: float | None
    strategies: list[Strategy]
    fetched_at: datetime | None = None
    provider: str | None = None
    expiries: list[date] = field(default_factory=list)
    note: str = ""


# --- utilitas --------------------------------------------------------------------------------
def norm_cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def prob_below(spot: float, x: float, iv: float, t: float) -> float:
    """P(S_T < x) — lognormal, drift nol."""
    if x <= 0:
        return 0.0
    s = iv * math.sqrt(t)
    if s <= 0:
        return 1.0 if spot < x else 0.0
    return norm_cdf((math.log(x / spot) + s * s / 2) / s)


def is_monthly(d: date, expiries: list[date] | None = None) -> bool:
    """Jatuh tempo bulanan standar = Jumat ketiga (Kamis sebelumnya bila Jumat libur, mis. Good Friday)."""
    if d.weekday() == 4 and 15 <= d.day <= 21:
        return True
    nxt = date.fromordinal(d.toordinal() + 1)
    return d.weekday() == 3 and 15 <= nxt.day <= 21 and nxt.weekday() == 4 and \
        (expiries is None or nxt not in expiries)


def choose_expiry(expiries: list[date], today: date, cfg: OptionsConfig) -> date | None:
    """Jatuh tempo dalam [min_dte, max_dte] terdekat ke target_dte; bulanan didahulukan (lebih likuid)."""
    ok = [e for e in expiries if cfg.min_dte <= (e - today).days <= cfg.max_dte]
    if cfg.prefer_monthly:
        monthly = [e for e in ok if is_monthly(e, expiries)]
        ok = monthly or ok
    if not ok:
        return None
    return min(ok, key=lambda e: (abs((e - today).days - cfg.target_dte), e))


def normalize_chain(df: pd.DataFrame | None) -> pd.DataFrame:
    """Kolom yfinance → CHAIN_COLUMNS. Nilai tidak masuk akal (bid/ask ≤ 0, IV ≤ 1%) → None."""
    if df is None or len(df) == 0:
        return pd.DataFrame(columns=list(CHAIN_COLUMNS))
    m = {"contractSymbol": "contract", "lastPrice": "last", "impliedVolatility": "iv", "openInterest": "oi"}
    d = df.rename(columns=m).copy()
    for c in CHAIN_COLUMNS:
        if c not in d.columns:
            d[c] = None
    d = d[list(CHAIN_COLUMNS)]
    for c in ("strike", "bid", "ask", "last", "iv", "oi", "volume"):
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d = d.dropna(subset=["strike"])
    d.loc[d["bid"] <= 0, "bid"] = float("nan")
    d.loc[d["ask"] <= 0, "ask"] = float("nan")
    d.loc[d["iv"] <= 0.01, "iv"] = float("nan")
    return d.sort_values("strike").reset_index(drop=True)


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def _leg(df: pd.DataFrame, strike: float | None, side: str, kind: str) -> Leg | None:
    if strike is None:
        return None
    row = df[df["strike"] == strike]
    if row.empty:
        return None
    r = row.iloc[0]
    oi, vol = _num(r["oi"]), _num(r["volume"])
    return Leg(side, kind, float(r["strike"]), _num(r["bid"]), _num(r["ask"]), _num(r["iv"]),
               int(oi) if oi is not None else 0, r["contract"] if isinstance(r["contract"], str) else None,
               int(vol) if vol is not None else 0)


def _nearest(strikes: list[float], target: float, *, above: float | None = None,
             below: float | None = None) -> float | None:
    c = [k for k in strikes if (above is None or k > above) and (below is None or k < below)]
    return min(c, key=lambda k: (abs(k - target), k)) if c else None


def atm_iv(chain: OptionChain, spot: float) -> float | None:
    vals = []
    for df in (chain.calls, chain.puts):
        d = df.dropna(subset=["iv"])
        if d.empty:
            continue
        i = (d["strike"] - spot).abs().idxmin()
        vals.append(float(d.loc[i, "iv"]))
    return round(sum(vals) / len(vals), 4) if vals else None


# --- aturan --------------------------------------------------------------------------------------
def _common_rules(legs: list[Leg | None], dte: int, iv: float | None, cfg: OptionsConfig,
                  earnings: list[date] | None, today: date, expiry: date, src: str | None,
                  at: datetime | None) -> list[RuleResult]:
    kw = dict(source=src, as_of=at)
    found = [x for x in legs if x is not None]
    rules = [
        check("opt_dte_range", dte, "between", (cfg.min_dte, cfg.max_dte), message="hari menuju jatuh tempo", **kw),
        check("opt_iv_available", iv, ">", 0, message="implied volatility ATM (Yahoo)", **kw),
        flag("opt_legs_found", len(found) == len(legs), value=f"{len(found)}/{len(legs)}",
             message="semua strike yang dibutuhkan tersedia di option chain", **kw),
    ]
    if found:
        rules.append(check("opt_min_liquidity", min(x.liquidity for x in found), ">=", cfg.min_open_interest,
                           message="likuiditas terkecil di antara kaki: max(open interest, volume)", **kw))
        spreads = [x.spread_pct for x in found]
        rules.append(check("opt_max_bid_ask_spread", None if None in spreads else max(spreads), "<=",
                           cfg.max_spread_pct, message="selisih bid-ask terlebar (% dari mid)", **kw))
        shorts = [x for x in found if x.side == "jual"]
        rules.append(flag("opt_short_legs_have_bid", all(x.bid for x in shorts),
                          value=[x.bid for x in shorts], message="kaki yang dijual punya bid (bisa diisi)", **kw))
    if cfg.earnings_check:
        if earnings is None:
            rules.append(check("opt_no_earnings_before_expiry", None, "is", True,
                               message="jadwal earnings tidak diketahui — tidak dihitung", **kw))
        else:
            hit = sorted(d for d in earnings if today <= d <= expiry)
            rules.append(flag("opt_no_earnings_before_expiry", not hit, value=hit[0].isoformat() if hit else None,
                              message="tidak ada earnings sebelum jatuh tempo (lonjakan harga)", **kw))
    return rules


def _finish(st: Strategy) -> Strategy:
    for r in st.rules:
        if r.value is None:
            r.message = r.message.replace(" [data missing/stale]", "")
    scored = [r for r in st.rules if r.value is not None]
    st.score = round(100.0 * sum(r.passed for r in scored) / len(scored), 2) if scored else None
    st.feasible = bool(scored) and all(r.passed for r in scored) and st.max_loss is not None and st.max_loss > 0
    return st


def _mid_net(first: Leg, second: Leg) -> float | None:
    a, b = first.mid, second.mid
    return round(a - b, 4) if a is not None and b is not None else None


def _bear_ctx(level: str | None, **kw) -> RuleResult:
    v = level if level in ("AMAN", "WASPADA", "BEARISH") else None
    return check("opt_bearish_context", v, "in", ["WASPADA", "BEARISH"],
              message="peringatan bearish saham (config/bearish.yaml) mendukung pandangan turun", **kw)


def analyze(chain: OptionChain | None, spot: float | None, today: date, cfg: OptionsConfig, *,
            earnings_dates: list[date] | None = None, bearish_level: str | None = None) -> OptionsAnalysis:
    if chain is None or spot is None or spot <= 0:
        return OptionsAnalysis(chain.ticker if chain else "", spot, None, None, None, None, [],
                               note="option chain atau harga saham tidak tersedia")
    if chain.expiry is None:
        return OptionsAnalysis(chain.ticker, spot, None, None, None, None, [], chain.fetched_at, chain.provider,
                               chain.expiries,
                               note=(f"tidak ada jatuh tempo dalam {cfg.min_dte}–{cfg.max_dte} hari"
                                     if chain.expiries else "saham ini tidak memiliki opsi yang terdaftar"))
    calls, puts = normalize_chain(chain.calls), normalize_chain(chain.puts)
    chain = OptionChain(chain.ticker, chain.expiry, calls, puts, chain.fetched_at, chain.provider, chain.expiries)
    dte = (chain.expiry - today).days
    t = max(dte, 1) / 365
    iv = atm_iv(chain, spot)
    em = round(spot * iv * math.sqrt(t), 4) if iv else None
    width = spot * cfg.wing_width_pct / 100
    ck, pk = list(calls["strike"]), list(puts["strike"])
    src, at = chain.provider, chain.fetched_at
    kw = dict(source=src, as_of=at)
    C = cfg.contract_size

    # strike rule-based
    move = cfg.short_strike_sd * em if em else None
    cs = min([k for k in ck if k >= spot + move], default=None) if move else None
    cl = _nearest(ck, cs + width, above=cs) if cs else None
    ps = max([k for k in pk if k <= spot - move], default=None) if move else None
    pl = _nearest(pk, ps - width, below=ps) if ps else None
    bp_long = _nearest(pk, spot)
    bp_short = _nearest(pk, bp_long - width, below=bp_long) if bp_long else None

    def common(legs):
        return _common_rules(legs, dte, iv, cfg, earnings_dates, today, chain.expiry, src, at)

    out = []
    # 1) bear call spread ---------------------------------------------------------------------
    legs = [_leg(calls, cs, "jual", "call"), _leg(calls, cl, "beli", "call")]
    st = Strategy("bear_call_spread", *STRATEGIES["bear_call_spread"], [x for x in legs if x], common(legs))
    st.rules.append(_bear_ctx(bearish_level, **kw))
    if all(legs) and legs[0].bid and legs[1].ask:
        w = legs[1].strike - legs[0].strike
        cr = round(legs[0].bid - legs[1].ask, 4)
        st.net, st.width = cr, w
        st.net_mid = _mid_net(legs[0], legs[1])
        st.rules.append(check("opt_credit_to_width", round(cr / w, 4), ">=", cfg.min_credit_to_width,
                              message="kredit ÷ lebar spread (imbalan sepadan risiko)", **kw))
        if cr > 0:
            st.max_profit, st.max_loss = round(cr * C, 2), round((w - cr) * C, 2)
            be = legs[0].strike + cr
            st.breakevens = [round(be, 4)]
            st.pop = round(100 * prob_below(spot, be, iv, t), 1) if iv else None
    out.append(_finish(st))

    # 2) bear put spread ----------------------------------------------------------------------
    legs = [_leg(puts, bp_long, "beli", "put"), _leg(puts, bp_short, "jual", "put")]
    st = Strategy("bear_put_spread", *STRATEGIES["bear_put_spread"], [x for x in legs if x], common(legs))
    st.rules.append(_bear_ctx(bearish_level, **kw))
    if all(legs) and legs[0].ask and legs[1].bid:
        w = legs[0].strike - legs[1].strike
        db = round(legs[0].ask - legs[1].bid, 4)
        st.net, st.width = db, w
        st.net_mid = _mid_net(legs[0], legs[1])
        st.rules.append(check("opt_debit_to_width", round(db / w, 4), "between", (0.0001, cfg.max_debit_to_width),
                              message="debit ÷ lebar spread (biaya wajar terhadap potensi)", **kw))
        if 0 < db < w:
            st.max_profit, st.max_loss = round((w - db) * C, 2), round(db * C, 2)
            be = legs[0].strike - db
            st.breakevens = [round(be, 4)]
            st.pop = round(100 * prob_below(spot, be, iv, t), 1) if iv else None
    out.append(_finish(st))

    # 3) iron condor --------------------------------------------------------------------------
    legs = [_leg(puts, pl, "beli", "put"), _leg(puts, ps, "jual", "put"),
            _leg(calls, cs, "jual", "call"), _leg(calls, cl, "beli", "call")]
    st = Strategy("iron_condor", *STRATEGIES["iron_condor"], [x for x in legs if x], common(legs))
    v = bearish_level if bearish_level in ("AMAN", "WASPADA", "BEARISH") else None
    st.rules.append(check("opt_neutral_context", v, "in", ["AMAN", "WASPADA"],
                          message="tidak dalam tren turun kuat (level bukan BEARISH)", **kw))
    if all(legs) and all(x.bid for x in (legs[1], legs[2])) and all(x.ask for x in (legs[0], legs[3])):
        wp, wc = legs[1].strike - legs[0].strike, legs[3].strike - legs[2].strike
        cr = round((legs[1].bid - legs[0].ask) + (legs[2].bid - legs[3].ask), 4)
        w = max(wp, wc)
        st.net, st.width = cr, w
        a, b = _mid_net(legs[1], legs[0]), _mid_net(legs[2], legs[3])
        st.net_mid = round(a + b, 4) if a is not None and b is not None else None
        st.rules.append(check("opt_credit_to_width", round(cr / w, 4), ">=", cfg.min_condor_credit_to_width,
                              message="kredit total ÷ lebar sisi terbesar", **kw))
        if cr > 0:
            st.max_profit, st.max_loss = round(cr * C, 2), round((w - cr) * C, 2)
            lo, hi = legs[1].strike - cr, legs[2].strike + cr
            st.breakevens = [round(lo, 4), round(hi, 4)]
            st.pop = round(100 * (prob_below(spot, hi, iv, t) - prob_below(spot, lo, iv, t)), 1) if iv else None
    out.append(_finish(st))

    return OptionsAnalysis(chain.ticker, spot, chain.expiry, dte, iv, em, out, chain.fetched_at, chain.provider,
                           chain.expiries)
