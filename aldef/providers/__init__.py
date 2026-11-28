"""Registri provider. Tambahkan provider baru di sini lalu pilih di config/settings.yaml."""

from __future__ import annotations

from aldef.providers.base import FxProvider, PriceProvider


def get_price_provider(name: str, **kwargs) -> PriceProvider:
    if name == "yfinance":
        from aldef.providers.yfinance_provider import YFinanceProvider

        return YFinanceProvider(**kwargs)
    raise ValueError(f"Price provider tidak dikenal: {name}")


def get_fx_provider(name: str, **kwargs) -> FxProvider:
    if name == "yfinance":
        from aldef.providers.yfinance_provider import YFinanceProvider

        return YFinanceProvider(**kwargs)
    raise ValueError(f"FX provider tidak dikenal: {name}")
