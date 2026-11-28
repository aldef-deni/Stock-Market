"""Modul risk — aturan proteksi modal HARD-CODED (ambang di config/risk.yaml).

Satu aturan gagal saja → BLOCK. Output selalu menyertakan seluruh aturan beserta nilainya.

Urutan proses untuk BUY:
1. Bulatkan level ke fraksi harga (entry ke tick terdekat, stop & target ke BAWAH = konservatif).
2. Hitung modal pool (per mata uang, atau total IDR + kurs).
3. Sizing: max_loss = modal × % ; jumlah lembar = floor(max_loss / (entry - stop));
   IDX dibulatkan ke bawah per lot (100 lembar); dibatasi nilai posisi maksimum.
4. Evaluasi semua aturan → PASS / BLOCK.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal

from aldef.core.config import AutoRejectionBand, MarketRisk, PriceBand, RiskConfig
from aldef.core.fx import FxUnavailable, convert
from aldef.core.models import DataPoint, Freshness, RiskVerdict, RuleResult
from aldef.core.rules import check, flag

REGION = {"NASDAQ": "US", "NYSE": "US", "IDX": "ID"}


# --- fraksi harga & auto rejection ---------------------------------------------
def tick_for(price: float, bands: list[PriceBand]) -> float:
    """Tick untuk harga: band terakhir dengan min_price <= price."""
    tick = bands[0].tick
    for b in bands:
        if price >= b.min_price:
            tick = b.tick
    return tick


def round_to_tick(price: float, bands: list[PriceBand], mode: str = "nearest") -> float:
    """Bulatkan ke kelipatan tick sesuai band harga. mode: down | up | nearest."""
    if price is None or price <= 0:
        return price
    rounding = {"down": ROUND_FLOOR, "up": ROUND_CEILING, "nearest": ROUND_HALF_UP}[mode]
    p = Decimal(str(price))
    tick = Decimal(str(tick_for(price, bands)))
    out = (p / tick).to_integral_value(rounding=rounding) * tick
    # Pembulatan bisa memindahkan harga ke band lain (mis. 4.995 → 5.000); pastikan valid di band baru.
    new_tick = Decimal(str(tick_for(float(out), bands)))
    if new_tick != tick:
        out = (out / new_tick).to_integral_value(rounding=rounding) * new_tick
    return float(out)


def on_tick_grid(price: float, bands: list[PriceBand]) -> bool:
    tick = Decimal(str(tick_for(price, bands)))
    return (Decimal(str(price)) % tick) == 0


def auto_rejection_for(price: float, bands: list[AutoRejectionBand]) -> AutoRejectionBand | None:
    """Band ARA/ARB. Batas band bersifat 'lebih dari' (mis. >Rp200 masuk band berikutnya)."""
    if not bands:
        return None
    chosen = bands[0]
    for b in bands[1:]:
        if price > b.min_price:
            chosen = b
    return chosen


# --- input / output -------------------------------------------------------------
@dataclass
class ExposurePosition:
    ticker: str
    market: str
    currency: str
    market_value: float               # dalam mata uang posisi
    sector: str | None = None


@dataclass
class RiskInput:
    market: str
    ticker: str
    currency: str
    entry: float | None
    stop_loss: float | None
    target: float | None
    today: date
    data_freshness: Freshness = Freshness.OK
    regime: str | None = None
    sector: str | None = None
    earnings_dates: list[date] | None = None   # None = tidak diketahui
    suspended: bool | None = None              # None = tidak diketahui
    usdidr: DataPoint | None = None
    positions: list[ExposurePosition] = field(default_factory=list)
    reference_price: float | None = None       # harga acuan ARA/ARB (close sebelumnya)
    bearish_level: str | None = None           # modules.bearish: AMAN/WASPADA/BEARISH/UNKNOWN (None = tidak dinilai)


@dataclass
class RiskResult:
    verdict: RiskVerdict
    rules: list[RuleResult]
    entry: float | None = None
    stop_loss: float | None = None
    target: float | None = None
    quantity: int = 0                 # dalam unit (share atau lot)
    unit: str = "share"
    shares: int = 0
    reward_risk: float | None = None
    max_loss: float | None = None     # mata uang pasar, dari quantity aktual
    max_loss_idr: float | None = None
    allowed_loss: float | None = None
    position_value: float | None = None
    capital: float | None = None

    @property
    def reasons(self) -> list[RuleResult]:
        return [r for r in self.rules if not r.passed]


# --- modal & sizing -------------------------------------------------------------
def capital_for(market: str, currency: str, cfg: RiskConfig, usdidr: DataPoint | None) -> float:
    """Modal pool untuk pasar (dalam mata uang pasar). Lempar FxUnavailable jika butuh kurs."""
    cap = cfg.capital
    if cap.mode == "per_currency":
        return float(getattr(cap.per_currency, currency))
    alloc_idr = cap.total_idr * cap.allocation_pct[REGION[market]] / 100.0
    return convert(alloc_idr, "IDR", currency, usdidr)


@dataclass
class Sizing:
    quantity: int
    shares: int
    allowed_loss: float
    risk_per_share: float
    capped_by_position_limit: bool


def position_size(entry: float, stop: float, capital: float, mrisk: MarketRisk,
                  max_position_pct: float) -> Sizing:
    """Lembar = floor(max_loss / (entry-stop)); IDX dibulatkan ke bawah per lot."""
    allowed = capital * mrisk.max_loss_per_trade_pct / 100.0
    rps = entry - stop
    if rps <= 0 or entry <= 0:
        return Sizing(0, 0, allowed, rps, False)
    shares = math.floor(allowed / rps + 1e-9)
    max_value = capital * max_position_pct / 100.0
    capped = False
    if shares * entry > max_value:
        shares = math.floor(max_value / entry + 1e-9)
        capped = True
    lots = shares // mrisk.lot_size
    return Sizing(lots, lots * mrisk.lot_size, allowed, rps, capped)


# --- exposure -------------------------------------------------------------------
def _pool_value(positions: list[ExposurePosition], inp: RiskInput, cfg: RiskConfig, pred) -> float:
    """Nilai posisi yang memenuhi `pred` dalam mata uang pool (lempar FxUnavailable bila perlu kurs)."""
    total = 0.0
    for p in positions:
        if not pred(p):
            continue
        if cfg.capital.mode == "per_currency":
            if p.currency != inp.currency:
                continue
            total += p.market_value
        else:
            total += convert(p.market_value, p.currency, "IDR", inp.usdidr)
    return total


def _pool_capital(inp: RiskInput, cfg: RiskConfig) -> float:
    if cfg.capital.mode == "per_currency":
        return float(getattr(cfg.capital.per_currency, inp.currency))
    return float(cfg.capital.total_idr)


def _to_pool(amount: float, inp: RiskInput, cfg: RiskConfig) -> float:
    if cfg.capital.mode == "per_currency":
        return amount
    return convert(amount, inp.currency, "IDR", inp.usdidr)


# --- evaluasi -------------------------------------------------------------------
def evaluate_buy(inp: RiskInput, cfg: RiskConfig) -> RiskResult:
    rc = cfg.rules
    mrisk = cfg.markets[inp.market]
    bands = mrisk.tick_size
    rules: list[RuleResult] = []

    # Status data & kondisi pasar ------------------------------------------------
    if rc.block_on_stale_data:
        rules.append(flag("data_fresh", inp.data_freshness == Freshness.OK, value=inp.data_freshness.value,
                          message="data harga wajib fresh"))
    rules.append(check("regime_allowed", inp.regime or "UNKNOWN", "not_in", rc.block_on_regime,
                       message="regime pasar tidak termasuk daftar blokir"))
    if rc.block_on_bearish:
        if inp.bearish_level in (None, "UNKNOWN"):
            rules.append(flag("not_bearish", True, value=None,
                              message="peringatan bearish tidak dinilai [data kurang — tidak memblokir]"))
        else:
            rules.append(check("not_bearish", inp.bearish_level, "not_in", rc.block_on_bearish,
                               message="saham tidak dalam peringatan bearish (config/bearish.yaml)"))
    if rc.block_on_suspension:
        if inp.suspended is None:
            rules.append(flag("not_suspended", True, value=None,
                              message="status suspensi tidak diketahui [data missing — tidak memblokir]"))
        else:
            rules.append(flag("not_suspended", not inp.suspended, value=inp.suspended,
                              message="saham tidak sedang disuspensi"))
    # Earnings -------------------------------------------------------------------
    horizon = inp.today + timedelta(days=rc.earnings_block_days)
    if inp.earnings_dates is None:
        rules.append(flag("no_earnings_soon", not rc.earnings_unknown_blocks, value=None,
                          message=f"jadwal earnings tidak diketahui [data missing — "
                                  f"{'memblokir' if rc.earnings_unknown_blocks else 'tidak memblokir'} sesuai config]"))
    else:
        upcoming = sorted(d for d in inp.earnings_dates if inp.today <= d <= horizon)
        rules.append(flag("no_earnings_soon", not upcoming,
                          value=upcoming[0].isoformat() if upcoming else None,
                          message=f"tidak ada earnings dalam {rc.earnings_block_days} hari"))

    # Level harga ----------------------------------------------------------------
    rules.append(flag("stop_loss_present", inp.stop_loss is not None and inp.stop_loss > 0,
                      value=inp.stop_loss, message="stop loss wajib ada"))
    rules.append(flag("target_present", inp.target is not None and inp.target > 0,
                      value=inp.target, message="target wajib ada"))
    entry = round_to_tick(inp.entry, bands, "nearest") if inp.entry else None
    stop = round_to_tick(inp.stop_loss, bands, "down") if inp.stop_loss else None
    target = round_to_tick(inp.target, bands, "down") if inp.target else None
    result = RiskResult(RiskVerdict.PASS, rules, entry=entry, stop_loss=stop, target=target, unit=mrisk.unit)

    levels_ok = entry is not None and stop is not None and target is not None and 0 < stop < entry < target
    rules.append(flag("levels_ordered", levels_ok, value=[stop, entry, target],
                      message="stop < entry < target (setelah pembulatan tick)"))
    rules.append(check("entry_min_price", entry, ">=", mrisk.min_price, message="harga minimum pasar"))
    if entry is not None:
        grid_ok = all(on_tick_grid(x, bands) for x in (entry, stop, target) if x)
        rules.append(flag("prices_on_tick_grid", grid_ok, value=tick_for(entry, bands),
                          message="entry/stop/target kelipatan fraksi harga"))

    # ARA/ARB (IDX) ----------------------------------------------------------------
    if mrisk.auto_rejection and entry is not None:
        ref = inp.reference_price or entry
        band = auto_rejection_for(ref, mrisk.auto_rejection)
        lo, hi = ref * (1 - band.arb_pct / 100), ref * (1 + band.ara_pct / 100)
        rules.append(check("entry_within_auto_rejection", entry, "between", (round(lo, 4), round(hi, 4)),
                           message=f"entry dalam batas ARB {band.arb_pct}% / ARA {band.ara_pct}% dari acuan {ref}"))
        if mrisk.enforce_stop_within_arb and stop is not None:
            dist = (entry - stop) / entry * 100
            rules.append(check("stop_within_one_day_arb", round(dist, 4), "<=", band.arb_pct,
                               message="jarak stop loss (%) <= batas ARB satu hari"))

    # Reward:risk -----------------------------------------------------------------
    rr = None
    if levels_ok:
        rr = round((target - entry) / (entry - stop), 4)
    result.reward_risk = rr
    rules.append(check("reward_risk_min", rr, ">=", rc.min_reward_risk, message="reward:risk minimum"))

    # Modal & sizing --------------------------------------------------------------
    try:
        capital = capital_for(inp.market, inp.currency, cfg, inp.usdidr)
    except FxUnavailable as exc:
        capital = None
        rules.append(check("capital_available", None, ">", 0, message=f"modal pool butuh kurs: {exc}"))
    else:
        rules.append(check("capital_available", capital, ">", 0, message=f"modal pool {inp.currency}"))
    result.capital = capital

    if levels_ok and capital:
        sz = position_size(entry, stop, capital, mrisk, rc.max_position_pct)
        result.quantity, result.shares, result.allowed_loss = sz.quantity, sz.shares, sz.allowed_loss
        result.max_loss = round(sz.shares * (entry - stop), 6)
        result.position_value = round(sz.shares * entry, 6)
        rules.append(check("quantity_min", sz.quantity, ">=", 1,
                           message=f"minimal 1 {mrisk.unit} (lot = {mrisk.lot_size} lembar)" if mrisk.unit == "lot"
                           else "minimal 1 lembar"))
        rules.append(check("max_loss_within_limit", result.max_loss, "<=", round(sz.allowed_loss, 6),
                           message=f"risiko {mrisk.max_loss_per_trade_pct}% modal"))
        if sz.capped_by_position_limit:
            rules.append(flag("position_value_capped", True, value=result.position_value,
                              message=f"jumlah dikurangi agar nilai posisi <= {rc.max_position_pct}% modal"))
    else:
        rules.append(check("quantity_min", None, ">=", 1, message="sizing tidak bisa dihitung"))

    # max_loss_idr (informasi; tidak memblokir bila kurs tidak ada) -------------------------
    if result.max_loss is not None:
        try:
            result.max_loss_idr = round(convert(result.max_loss, inp.currency, "IDR", inp.usdidr), 2)
        except FxUnavailable:
            result.max_loss_idr = None

    # Portofolio & eksposur ---------------------------------------------------------
    held = {p.ticker for p in inp.positions}
    rules.append(check("max_open_positions", len(held), "<", rc.max_open_positions,
                       message="jumlah posisi terbuka sebelum entry ini"))
    rules.append(flag("no_existing_position", inp.ticker not in held, value=inp.ticker in held,
                      message="tidak menambah posisi pada saham yang sudah dimiliki"))
    pool_cap = _pool_capital(inp, cfg)
    new_value = result.position_value or 0.0
    try:
        new_pool = _to_pool(new_value, inp, cfg)
        mkt_val = _pool_value(inp.positions, inp, cfg, lambda p: p.market == inp.market) + new_pool
        mkt_pct = round(100 * mkt_val / pool_cap, 4) if pool_cap else None
        if inp.sector:
            sec_val = _pool_value(inp.positions, inp, cfg, lambda p: p.sector == inp.sector) + new_pool
            sec_pct = round(100 * sec_val / pool_cap, 4) if pool_cap else None
        else:
            sec_pct = None
    except FxUnavailable:
        mkt_pct = sec_pct = None
    rules.append(check("market_exposure_max", mkt_pct, "<=", rc.max_exposure_per_market_pct,
                       message=f"eksposur pasar {inp.market} setelah entry (% modal)"))
    rules.append(check("sector_exposure_max", sec_pct, "<=", rc.max_exposure_per_sector_pct,
                       message=f"eksposur sektor {inp.sector or '(tidak diketahui)'} setelah entry (% modal)"))

    result.verdict = RiskVerdict.PASS if all(r.passed for r in rules) else RiskVerdict.BLOCK
    return result


def evaluate_exit(inp: RiskInput, cfg: RiskConfig) -> RiskResult:
    """SELL/HOLD untuk posisi yang dimiliki: hanya butuh data fresh (tidak membuka risiko baru)."""
    rules = [flag("data_fresh", inp.data_freshness == Freshness.OK, value=inp.data_freshness.value,
                  message="data harga wajib fresh")]
    verdict = RiskVerdict.PASS if all(r.passed for r in rules) else RiskVerdict.BLOCK
    return RiskResult(verdict, rules, entry=inp.entry, stop_loss=inp.stop_loss, target=inp.target,
                      unit=cfg.markets[inp.market].unit)
