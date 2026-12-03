import os
from pathlib import Path

import pytest

from aldef.core.config import PROJECT_ROOT, load_config
from aldef.core.db import make_engine, upgrade


@pytest.fixture(scope="session")
def cfg():
    return load_config(PROJECT_ROOT, load_env=False)


@pytest.fixture()
def engine():
    """SQLite in-memory yang sudah dimigrasi (lapisan SQLAlchemy sama dengan MySQL)."""
    e = make_engine("sqlite://")
    upgrade(e)
    yield e
    e.dispose()


@pytest.fixture()
def mysql_engine():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url or not url.startswith("mysql"):
        pytest.skip("TEST_DATABASE_URL (MySQL) tidak di-set")
    e = make_engine(url)
    upgrade(e)
    yield e
    e.dispose()


@pytest.fixture()
def tmp_logs(tmp_path: Path) -> Path:
    p = tmp_path / "logs"
    p.mkdir()
    return p


@pytest.fixture()
def make_svc_factory(cfg, engine, tmp_path):
    """Services dengan provider palsu & waktu tetap. Data: indeks naik, watchlist tanpa data."""
    from datetime import date

    import numpy as np
    import pandas as pd

    from aldef.core.events import EventLogger
    from aldef.core.marketdata import MarketData
    from aldef.core.storage import ParquetCache
    from aldef.pipeline.runner import Services
    from tests.fakes import FakeFxProvider, FakePriceProvider, make_bars

    def trend(code, start=100.0, end=160.0):
        df = make_bars(code, date(2025, 9, 1), date(2026, 12, 31))
        vals = np.linspace(start, end, len(df))
        return pd.DataFrame({"open": vals, "high": vals * 1.01, "low": vals * 0.99, "close": vals,
                             "volume": 1e6}, index=df.index)

    def _make(now, frames=None, portfolio_json=None):
        app = cfg.model_copy(update={"settings": cfg.settings.model_copy(update={
            "app": cfg.settings.app.model_copy(update={"reports_dir": str(tmp_path / "reports"),
                                                       "data_dir": str(tmp_path / "data"),
                                                       "logs_dir": str(tmp_path / "logs")})})})
        pf = tmp_path / "portfolio.json"
        if portfolio_json is not None:
            pf.write_text(portfolio_json, encoding="utf-8")
        app = app.model_copy(update={"portfolio": app.portfolio.model_copy(update={"file": str(pf)})})
        f = frames or {"^JKSE": trend("XIDX"), "^IXIC": trend("XNYS"), "^GSPC": trend("XNYS"),
                       "^NYA": trend("XNYS"), "^VIX": trend("XNYS", 15, 15), "^TNX": trend("XNYS", 4, 4)}
        events = EventLogger(tmp_path / "logs", engine)
        fx = FakeFxProvider(pd.Series(16_000.0, index=pd.bdate_range("2026-09-01", "2026-12-31")))
        md = MarketData(FakePriceProvider(f), fx, ParquetCache(tmp_path / "ohlcv"), engine=engine,
                        events=events, now_fn=lambda: now)
        return Services(cfg=app, md=md, events=events, engine=engine, news_providers=lambda m: [],
                        sector_fn=lambda t, m: ("Technology", "test"), corporate_events_fn=lambda t: [],
                        ipo_records_fn=lambda m: [], macro_fn=lambda m: None,
                        fundamentals_fn=lambda t, m: None, now_fn=lambda: now)
    return _make


@pytest.fixture()
def dash_env(monkeypatch):
    """Kredensial dashboard untuk test web (password = tests.test_web.PW)."""
    monkeypatch.setenv("DASHBOARD_USER", "owner")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "rahasia-panjang-123")
    monkeypatch.setenv("DASHBOARD_SECRET_KEY", "k" * 40)
