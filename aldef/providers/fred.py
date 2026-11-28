"""Data makro AS dari FRED (Federal Reserve Bank of St. Louis). Gratis.

- Default: unduhan CSV publik `fredgraph.csv` — TANPA API key.
- Opsional: bila env FRED_API_KEY diisi, dipakai API resmi (gratis, daftar di fred.stlouisfed.org).
- Cache harian di data/cache/fred_<ID>.csv; bila FRED gagal, cache lama dipakai (status dinilai dari
  tanggal observasi terakhir, bukan dari waktu unduh).
Atribusi: "Sumber: FRED, Federal Reserve Bank of St. Louis".
"""

from __future__ import annotations

import io
import os
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from aldef.providers.base import ProviderError
from aldef.providers.http import HttpClient

CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}"
API_URL = "https://api.stlouisfed.org/fred/series/observations?series_id={sid}&api_key={key}&file_type=json"
ATTRIBUTION = "FRED, Federal Reserve Bank of St. Louis"


def parse_csv(text: str, sid: str) -> pd.Series:
    df = pd.read_csv(io.StringIO(text))
    if df.shape[1] < 2:
        raise ProviderError(f"Format CSV FRED tidak dikenal untuk {sid}")
    date_col, val_col = df.columns[0], df.columns[1]
    s = pd.to_numeric(df[val_col], errors="coerce")  # "." = data kosong di FRED → NaN → dibuang
    s.index = pd.DatetimeIndex(pd.to_datetime(df[date_col]))
    s = s.dropna().sort_index()
    s.name = sid
    return s


class FredProvider:
    name = "fred"

    def __init__(self, cache_dir: Path, http: HttpClient | None = None, ttl_hours: float = 12):
        self.cache_dir = Path(cache_dir)
        self.http = http or HttpClient(pause_seconds=0.5)
        self.ttl = ttl_hours * 3600

    def _cache(self, sid: str) -> Path:
        return self.cache_dir / f"fred_{sid}.csv"

    def _fetch(self, sid: str) -> str:
        key = os.environ.get("FRED_API_KEY", "").strip()
        if key:
            try:
                data = self.http.get(API_URL.format(sid=sid, key=key)).json()
            except Exception as exc:  # JANGAN teruskan pesan asli: URL-nya memuat API key
                raise ProviderError(f"FRED API {sid}: {exc.__class__.__name__}") from None
            rows = [(o["date"], o["value"]) for o in data.get("observations", [])]
            return "observation_date," + sid + "\n" + "\n".join(f"{d},{v}" for d, v in rows)
        return self.http.get(CSV_URL.format(sid=sid)).text

    def series(self, sid: str) -> tuple[pd.Series, str]:
        """Return (series, catatan). Lempar ProviderError bila tidak ada data sama sekali."""
        path = self._cache(sid)
        fresh_cache = path.exists() and (datetime.now(timezone.utc).timestamp() - path.stat().st_mtime) < self.ttl
        if fresh_cache:
            return parse_csv(path.read_text(encoding="utf-8"), sid), "cache"
        try:
            text = self._fetch(sid)
            s = parse_csv(text, sid)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            return s, "fred"
        except Exception as exc:
            if path.exists():
                return parse_csv(path.read_text(encoding="utf-8"), sid), f"FRED gagal, memakai cache lama ({exc.__class__.__name__})"
            raise ProviderError(f"FRED {sid} gagal: {exc.__class__.__name__}") from None
