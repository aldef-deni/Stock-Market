"""Modul IPO: kalender IPO & statistik setelah listing (tanpa analisa prospektus).

Statistik per IPO yang sudah listing:
- ret_d1 / ret_d5 / ret_d20 = close sesi ke-1/5/20 sejak listing ÷ harga penawaran − 1
  (jika harga penawaran tidak ada, basis = open hari pertama, dicatat di `base`)
- avg_volume = rata-rata volume s/d 20 sesi pertama
Sesi yang belum terjadi → None (tidak diproyeksikan).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd
from sqlalchemy.engine import Engine

from aldef.core import repo, schema
from aldef.core.timeutil import utcnow
from aldef.providers.base import IpoRecord


@dataclass
class IpoStats:
    record: IpoRecord
    sessions: int
    base: str | None                 # "offer_price" | "first_open" | None
    base_price: float | None
    ret_d1: float | None
    ret_d5: float | None
    ret_d20: float | None
    avg_volume: float | None
    note: str = ""
    valuation: dict | None = None       # ringkasan modul valuasi (skor, P/E, P/S, market cap)


def listing_stats(rec: IpoRecord, bars: pd.DataFrame | None) -> IpoStats:
    if bars is None or bars.empty or rec.listing_date is None:
        return IpoStats(rec, 0, None, None, None, None, None, None, "belum ada data harga setelah listing")
    df = bars[bars.index >= pd.Timestamp(rec.listing_date)]
    if df.empty:
        return IpoStats(rec, 0, None, None, None, None, None, None, "belum ada sesi sejak tanggal listing")
    if rec.offer_price:
        base, base_price = "offer_price", float(rec.offer_price)
    else:
        base, base_price = "first_open", float(df["open"].iloc[0])

    def ret(n: int) -> float | None:
        if len(df) < n:
            return None
        return round((float(df["close"].iloc[n - 1]) / base_price - 1) * 100, 4)

    avg_vol = float(df["volume"].iloc[:20].mean())
    note = "" if base == "offer_price" else "harga penawaran tidak tersedia; basis = open hari pertama"
    return IpoStats(rec, len(df), base, base_price, ret(1), ret(5), ret(20), round(avg_vol, 2), note)


def save_stats(engine: Engine | None, stats: list[IpoStats]) -> None:
    if engine is None:
        return
    now = utcnow()
    with engine.begin() as conn:
        for s in stats:
            r = s.record
            repo.upsert(conn, schema.ipos, dict(
                ticker=r.ticker, market=r.market, company=(r.company or "")[:255] or None,
                listing_date=r.listing_date, offer_price=r.offer_price, status=r.status, source=r.source,
                url=r.url, ret_d1=s.ret_d1, ret_d5=s.ret_d5, ret_d20=s.ret_d20, avg_volume=s.avg_volume,
                updated_at=now,
            ), keys=["ticker", "market"])


def analyze(records: list[IpoRecord], fetch_bars, today: date) -> list[IpoStats]:
    """`fetch_bars(ticker) -> DataFrame | None`. IPO yang belum listing tidak diambil harganya."""
    out = []
    for rec in records:
        if rec.listing_date is None or rec.listing_date > today or rec.status == "upcoming":
            out.append(IpoStats(rec, 0, None, None, None, None, None, None, "belum listing"))
            continue
        try:
            df = fetch_bars(rec.ticker)
        except Exception as exc:  # provider error → tandai, jangan hentikan seluruh analisa
            out.append(IpoStats(rec, 0, None, None, None, None, None, None, f"data harga gagal: {exc}"))
            continue
        out.append(listing_stats(rec, df))
    return out
