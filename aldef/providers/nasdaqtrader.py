"""Daftar simbol AS dari file resmi Nasdaq Trader (Symbol Directory).

- nasdaqlisted.txt : semua saham yang listing di NASDAQ
- otherlisted.txt  : listing bursa lain; kolom Exchange 'N' = NYSE
Format pipe-delimited, baris terakhir "File Creation Time: ...".
Ticker dikonversi ke format Yahoo (titik kelas saham → strip, mis. BRK.B → BRK-B).
"""

from __future__ import annotations

import io

import pandas as pd

from aldef.providers.base import ProviderError, SymbolProvider
from aldef.providers.http import HttpClient

NASDAQ_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
EXCHANGE_CODES = {"N": "NYSE", "A": "NYSE American", "P": "NYSE Arca", "Z": "Cboe BZX", "V": "IEX"}


def _read(text: str) -> pd.DataFrame:
    lines = [l for l in text.splitlines() if l and not l.startswith("File Creation Time")]
    return pd.read_csv(io.StringIO("\n".join(lines)), sep="|", dtype=str, keep_default_na=False)


def to_yahoo(symbol: str) -> str:
    return symbol.replace(".", "-")


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    # Buang saham preferen/waran/unit dengan simbol khusus ($, spasi) dan test issue.
    df = df[~df["ticker"].str.contains(r"[\$\s\^]", regex=True)]
    return df.drop_duplicates("ticker").sort_values("ticker").reset_index(drop=True)


def parse_nasdaq_listed(text: str) -> pd.DataFrame:
    df = _read(text)
    if "Symbol" not in df.columns:
        raise ProviderError("Format nasdaqlisted.txt tidak dikenal")
    df = df[df["Test Issue"] == "N"]
    out = pd.DataFrame({"ticker": df["Symbol"].map(to_yahoo), "name": df["Security Name"],
                        "exchange": "NASDAQ", "is_etf": df["ETF"] == "Y"})
    return _clean(out)


def parse_other_listed(text: str, exchange_code: str = "N") -> pd.DataFrame:
    df = _read(text)
    if "ACT Symbol" not in df.columns:
        raise ProviderError("Format otherlisted.txt tidak dikenal")
    df = df[(df["Test Issue"] == "N") & (df["Exchange"] == exchange_code)]
    out = pd.DataFrame({"ticker": df["ACT Symbol"].map(to_yahoo), "name": df["Security Name"],
                        "exchange": EXCHANGE_CODES.get(exchange_code, exchange_code), "is_etf": df["ETF"] == "Y"})
    return _clean(out)


class NasdaqTraderSymbols(SymbolProvider):
    name = "nasdaqtrader"

    def __init__(self, http: HttpClient | None = None):
        self.http = http or HttpClient(pause_seconds=1.0)

    def symbols(self, market: str) -> pd.DataFrame:
        if market == "NASDAQ":
            return parse_nasdaq_listed(self.http.get(NASDAQ_URL).text)
        if market == "NYSE":
            return parse_other_listed(self.http.get(OTHER_URL).text, "N")
        raise ValueError(f"NasdaqTrader hanya untuk NASDAQ/NYSE, bukan {market}")
