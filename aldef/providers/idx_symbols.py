"""Daftar emiten IDX dari file CSV manual (data/idx_emiten.csv).

Kolom: ticker (dengan .JK), name, sector, board. Sumber resmi: daftar perusahaan tercatat di
idx.co.id — diunduh/diperbarui manual (tidak di-scrape otomatis).
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from aldef.providers.base import ProviderError, SymbolProvider


class IdxCsvSymbols(SymbolProvider):
    name = "idx_csv"

    def __init__(self, path: Path):
        self.path = Path(path)

    def symbols(self, market: str = "IDX") -> pd.DataFrame:
        if market != "IDX":
            raise ValueError("IdxCsvSymbols hanya untuk IDX")
        if not self.path.exists():
            raise ProviderError(f"File emiten IDX tidak ada: {self.path}")
        df = pd.read_csv(self.path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        missing = {"ticker", "name"} - set(df.columns)
        if missing:
            raise ProviderError(f"{self.path}: kolom hilang {sorted(missing)}")
        df["ticker"] = df["ticker"].str.strip().str.upper()
        bad = df[~df["ticker"].str.endswith(".JK")]
        if len(bad):
            raise ProviderError(f"Ticker IDX wajib berakhiran .JK: {bad['ticker'].tolist()[:5]}")
        df["exchange"] = "IDX"
        df["is_etf"] = False
        for col in ("sector", "board"):
            if col not in df:
                df[col] = ""
        return df[["ticker", "name", "exchange", "is_etf", "sector", "board"]].drop_duplicates("ticker")
