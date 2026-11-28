"""Aturan makroekonomi untuk Market Analyst (rule-based).

AS (FRED, bulanan):
- macro_fed_not_hiking      : perubahan Fed Funds dalam N bulan ≤ max_rate_rise_bps
- macro_cpi_yoy_max         : inflasi CPI tahunan ≤ max_cpi_yoy
- macro_no_sahm_recession   : aturan Sahm — rata² 3 bulan pengangguran dikurangi titik terendah
                              rata² 3 bulan dalam 12 bulan sebelumnya < sahm_threshold
Indonesia (CSV manual dari bi.go.id):
- macro_bi_not_hiking       : perubahan BI Rate dalam N bulan ≤ max_rate_rise_bps
- macro_inflation_in_band   : inflasi tahunan di dalam rentang sasaran BI

Data kosong atau basi → nilai None + pesan jelas. Aturan seperti itu DICATAT tetapi tidak dihitung
dalam skor regime (lihat `is_unscored`).
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd

from aldef.core.config import MacroDef
from aldef.core.models import RuleResult, Source
from aldef.core.rules import check

REGION = {"NASDAQ": "us", "NYSE": "us", "IDX": "id"}


def is_unscored(r: RuleResult) -> bool:
    """Aturan makro tanpa data tidak ikut menghitung skor regime."""
    return r.rule.startswith("macro_") and r.value is None


def _as_of(s: pd.Series | None) -> datetime | None:
    if s is None or s.empty:
        return None
    d = s.index[-1].date()
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)


def _stale(s: pd.Series | None, today: date, days: int) -> bool:
    return s is None or s.empty or (today - s.index[-1].date()).days > days


def _missing_msg(name: str, s: pd.Series | None, today: date, days: int) -> str:
    if s is None or s.empty:
        return f"data {name} tidak tersedia [data missing — tidak dihitung dalam skor]"
    return f"data {name} terakhir {s.index[-1].date()} (> {days} hari) [data stale — tidak dihitung dalam skor]"


def change_over(s: pd.Series, months: int) -> float | None:
    """Selisih nilai terakhir dengan nilai `months` observasi bulanan sebelumnya."""
    if s is None or len(s) <= months:
        return None
    return float(s.iloc[-1] - s.iloc[-1 - months])


def yoy_pct(s: pd.Series) -> float | None:
    if s is None or len(s) < 13:
        return None
    return float((s.iloc[-1] / s.iloc[-13] - 1) * 100)


def sahm_gap(u: pd.Series) -> float | None:
    """Rata² 3 bulan terakhir − minimum rata² 3 bulan dalam 12 bulan sebelumnya."""
    if u is None or len(u) < 15:
        return None
    ma3 = u.rolling(3).mean().dropna()
    if len(ma3) < 13:
        return None
    return float(ma3.iloc[-1] - ma3.iloc[-13:-1].min())


def assess_us(fed: pd.Series | None, cpi: pd.Series | None, unrate: pd.Series | None, cfg: MacroDef,
              today: date, provider: str = "fred") -> tuple[list[RuleResult], dict, list[Source]]:
    c = cfg.us
    rules, values, sources = [], {}, []
    days = cfg.stale_days

    def rule(name, series, value, op, thr, msg, label):
        ok = not _stale(series, today, days)
        sources.append(Source(provider=provider, as_of=_as_of(series), note=f"{label} — FRED"))
        return check(name, value if ok else None, op, thr, message=msg if ok else _missing_msg(label, series, today, days),
                     source=provider, as_of=_as_of(series))

    rise = change_over(fed, c.lookback_months)
    rise_bps = None if rise is None else round(rise * 100, 2)
    values.update(fed_funds=None if fed is None or fed.empty else float(fed.iloc[-1]), fed_change_bps=rise_bps)
    rules.append(rule("macro_fed_not_hiking", fed, rise_bps, "<=", c.max_rate_rise_bps,
                      f"perubahan Fed Funds {c.lookback_months} bulan (bps)", "Fed Funds"))
    infl = yoy_pct(cpi)
    values["cpi_yoy"] = None if infl is None else round(infl, 2)
    rules.append(rule("macro_cpi_yoy_max", cpi, values["cpi_yoy"], "<=", c.max_cpi_yoy,
                      "inflasi CPI tahunan (%)", "CPI"))
    gap = sahm_gap(unrate)
    values.update(unemployment=None if unrate is None or unrate.empty else float(unrate.iloc[-1]),
                  sahm_gap=None if gap is None else round(gap, 2))
    rules.append(rule("macro_no_sahm_recession", unrate, values["sahm_gap"], "<", c.sahm_threshold,
                      "aturan Sahm (lonjakan pengangguran, poin)", "pengangguran"))
    return rules, values, sources


def load_id_csv(path: Path) -> pd.DataFrame | None:
    path = Path(path)
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8-sig")
    head = text.splitlines()[0] if text.strip() else ""
    sep = ";" if head.count(";") > head.count(",") else ","   # Excel Indonesia: ';' + koma desimal
    import io

    df = pd.read_csv(io.StringIO(text), sep=sep, dtype=str, keep_default_na=False)
    df.columns = [c.strip().lower() for c in df.columns]
    if df.empty or not {"date", "bi_rate", "inflation_yoy"} <= set(df.columns):
        return None
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    for col in ("bi_rate", "inflation_yoy"):
        df[col] = pd.to_numeric(df[col].str.replace(",", "."), errors="coerce")
    return df.dropna(subset=["date"]).sort_values("date").set_index("date")


def assess_id(df: pd.DataFrame | None, cfg: MacroDef, today: date,
              source_name: str = "macro_id.csv") -> tuple[list[RuleResult], dict, list[Source]]:
    c = cfg.id
    days = cfg.stale_days
    rate = df["bi_rate"].dropna() if df is not None else None
    infl = df["inflation_yoy"].dropna() if df is not None else None
    values, sources = {}, []
    for label, s in (("BI Rate", rate), ("inflasi Indonesia", infl)):
        sources.append(Source(provider=source_name, as_of=_as_of(s), note=f"{label} — manual dari bi.go.id"))

    ch = change_over(rate, c.lookback_months)
    ch_bps = None if ch is None else round(ch * 100, 2)
    values.update(bi_rate=None if rate is None or rate.empty else float(rate.iloc[-1]), bi_change_bps=ch_bps)
    infl_v = None if infl is None or infl.empty else float(infl.iloc[-1])
    values["inflation_yoy"] = infl_v
    rules = [
        check("macro_bi_not_hiking", ch_bps if not _stale(rate, today, days) else None, "<=", c.max_rate_rise_bps,
              message=(f"perubahan BI Rate {c.lookback_months} bulan (bps)" if not _stale(rate, today, days)
                       else _missing_msg("BI Rate", rate, today, days)),
              source=source_name, as_of=_as_of(rate)),
        check("macro_inflation_in_band", infl_v if not _stale(infl, today, days) else None, "between",
              tuple(c.inflation_band),
              message=("inflasi tahunan dalam sasaran BI (%)" if not _stale(infl, today, days)
                       else _missing_msg("inflasi Indonesia", infl, today, days)),
              source=source_name, as_of=_as_of(infl)),
    ]
    return rules, values, sources


def fetch(app_cfg, market: str, today: date):
    """Ambil data makro untuk pasar (FRED untuk AS, CSV manual untuk IDX) lalu nilai aturannya."""
    mc = app_cfg.market.macro
    if not mc.enabled:
        return None
    if REGION[market] == "us":
        from aldef.providers.base import ProviderError
        from aldef.providers.fred import FredProvider

        fp = FredProvider(app_cfg.data_dir / "cache")
        data = {}
        for key, sid in (("fed", mc.us.fed_funds), ("cpi", mc.us.cpi), ("unrate", mc.us.unemployment)):
            try:
                data[key] = fp.series(sid)[0]
            except ProviderError:
                data[key] = None
        return assess_us(data["fed"], data["cpi"], data["unrate"], mc, today)
    return assess_id(load_id_csv(app_cfg.path(mc.id.manual_file)), mc, today)
