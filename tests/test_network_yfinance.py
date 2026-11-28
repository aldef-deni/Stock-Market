"""Test integrasi yfinance (butuh internet). Jalankan manual: pytest -m network"""

from datetime import date, timedelta

import pytest

from aldef.providers.base import OHLCV_COLUMNS
from aldef.providers.yfinance_provider import YFinanceProvider

pytestmark = pytest.mark.network


@pytest.mark.parametrize("ticker", ["AAPL", "BBRI.JK", "^JKSE"])
def test_daily_bars_contract(ticker):
    p = YFinanceProvider(0.5)
    end = date.today()
    df = p.daily_bars(ticker, end - timedelta(days=30), end)
    assert list(df.columns) == OHLCV_COLUMNS
    assert df.index.is_monotonic_increasing and df.index.tz is None
    assert not df.empty


def test_usdidr():
    p = YFinanceProvider(0.5)
    s = p.daily_rates("USDIDR", date.today() - timedelta(days=10), date.today())
    assert not s.empty and s.iloc[-1] > 1000
