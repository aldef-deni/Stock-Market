"""Makro: FRED (CSV), aturan Fed/CPI/Sahm, BI Rate & inflasi (CSV manual), dampak ke skor regime."""

from datetime import date, datetime, timezone

import httpx
import numpy as np
import pandas as pd
import pytest

from aldef.modules import macro
from aldef.modules.market import assess_regime
from aldef.providers.base import ProviderError
from aldef.providers.fred import FredProvider, parse_csv
from aldef.providers.http import HttpClient
from tests.test_market import UP, us_bars

TODAY = date(2026, 11, 28)


def monthly(values, end="2026-10-01"):
    idx = pd.date_range(end=end, periods=len(values), freq="MS")
    return pd.Series(np.asarray(values, dtype=float), index=idx)


def test_parse_fred_csv_skips_missing_values():
    s = parse_csv("observation_date,FEDFUNDS\n2026-08-01,3.6\n2026-09-01,.\n2026-10-01,3.88\n", "FEDFUNDS")
    assert list(s.values) == [3.6, 3.88] and s.index[-1] == pd.Timestamp("2026-10-01")


def test_helpers():
    assert macro.change_over(monthly([3.0] * 3 + [3.5] * 4), 6) == pytest.approx(0.5)
    assert macro.change_over(monthly([3.0, 3.1]), 6) is None
    cpi = monthly([100.0 * (1.03 ** (i / 12)) for i in range(13)])
    assert macro.yoy_pct(cpi) == pytest.approx(3.0, abs=0.01)
    calm = monthly([4.0] * 15)
    assert macro.sahm_gap(calm) == pytest.approx(0.0)
    spike = monthly([3.5] * 12 + [3.9, 4.2, 4.4])
    assert macro.sahm_gap(spike) == pytest.approx((3.9 + 4.2 + 4.4) / 3 - 3.5)


def test_assess_us_rules(cfg):
    mc = cfg.market.macro
    fed_hike = monthly([3.0] * 6 + [3.25, 3.5, 3.75])
    cpi_hot = monthly([100.0 * (1.05 ** (i / 12)) for i in range(14)])
    calm_u = monthly([4.0] * 16)
    rules, values, sources = macro.assess_us(fed_hike, cpi_hot, calm_u, mc, TODAY)
    r = {x.rule: x for x in rules}
    assert not r["macro_fed_not_hiking"].passed and r["macro_fed_not_hiking"].value == 75.0
    assert not r["macro_cpi_yoy_max"].passed and r["macro_cpi_yoy_max"].value == pytest.approx(5.0, abs=0.05)
    assert r["macro_no_sahm_recession"].passed
    assert values["fed_funds"] == 3.75 and all("FRED" in s.note for s in sources)


def test_assess_us_stale_or_missing(cfg):
    old = monthly([3.0] * 10, end="2026-05-01")             # > 75 hari dari 28 Nov
    rules, _, _ = macro.assess_us(old, None, None, cfg.market.macro, TODAY)
    assert all(x.value is None and not x.passed for x in rules)
    assert "stale" in rules[0].message and "missing" in rules[1].message
    assert all(macro.is_unscored(x) for x in rules)


@pytest.mark.parametrize("sep", [",", ";"])
def test_assess_id_from_csv(cfg, tmp_path, sep):
    """CSV biasa (koma) maupun ekspor Excel Indonesia (titik koma + koma desimal)."""
    f = tmp_path / "macro_id.csv"
    rows = []
    for m in range(1, 11):
        rate, infl = (5.75 if m < 7 else 6.25), (2.8 if m == 10 else 2.5)
        if sep == ";":
            rows.append(f"2026-{m:02d}-01;{str(rate).replace('.', ',')};{str(infl).replace('.', ',')}\n")
        else:
            rows.append(f"2026-{m:02d}-01,{rate},{infl}\n")
    f.write_text(f"date{sep}bi_rate{sep}inflation_yoy\n" + "".join(rows), encoding="utf-8")
    rules, values, _ = macro.assess_id(macro.load_id_csv(f), cfg.market.macro, TODAY)
    r = {x.rule: x for x in rules}
    assert not r["macro_bi_not_hiking"].passed and r["macro_bi_not_hiking"].value == 50.0   # naik 50 bps
    assert r["macro_inflation_in_band"].passed and values["inflation_yoy"] == 2.8              # koma desimal OK


def test_assess_id_empty_csv_is_unscored(cfg, tmp_path):
    f = tmp_path / "macro_id.csv"
    f.write_text("date,bi_rate,inflation_yoy\n", encoding="utf-8")
    rules, _, _ = macro.assess_id(macro.load_id_csv(f), cfg.market.macro, TODAY)
    assert all(macro.is_unscored(x) for x in rules)


def test_regime_score_ignores_missing_macro_but_counts_real_macro(cfg):
    base = assess_regime("NASDAQ", cfg.market, us_bars())
    assert base.score == 100.0
    missing = macro.assess_us(None, None, None, cfg.market.macro, TODAY)
    r1 = assess_regime("NASDAQ", cfg.market, us_bars(), macro=missing)
    assert r1.score == 100.0 and len(r1.rules) == len(base.rules) + 3      # dicatat, tidak dihitung
    hot = macro.assess_us(monthly([3.0] * 6 + [3.25, 3.5, 3.75]),
                          monthly([100.0 * (1.05 ** (i / 12)) for i in range(14)]), monthly([4.0] * 16),
                          cfg.market.macro, TODAY)
    r2 = assess_regime("NASDAQ", cfg.market, us_bars(), macro=hot)
    n = len(base.rules) + 3
    assert r2.score == pytest.approx(round(100 * (n - 2) / n, 2))            # 2 aturan makro gagal
    assert "macro.fed_funds" in r2.values


def test_fred_provider_cache_fallback(tmp_path):
    ok = HttpClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, text="observation_date,UNRATE\n2026-10-01,4.1\n")), pause_seconds=0)
    s, note = FredProvider(tmp_path, ok, ttl_hours=0).series("UNRATE")
    assert s.iloc[-1] == 4.1 and note == "fred"
    bad = HttpClient(transport=httpx.MockTransport(lambda r: httpx.Response(503)), pause_seconds=0)
    s2, note2 = FredProvider(tmp_path, bad, ttl_hours=0).series("UNRATE")
    assert s2.iloc[-1] == 4.1 and "cache lama" in note2
    with pytest.raises(ProviderError):
        FredProvider(tmp_path, bad, ttl_hours=0).series("CPIAUCSL")


def test_fred_api_error_does_not_leak_key(tmp_path, monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "RAHASIA123")
    def boom(request):
        raise httpx.ConnectError("reset", request=request)
    fp = FredProvider(tmp_path, HttpClient(transport=httpx.MockTransport(boom), pause_seconds=0), ttl_hours=0)
    with pytest.raises(ProviderError) as ei:
        fp.series("FEDFUNDS")
    assert "RAHASIA123" not in str(ei.value) and "api_key" not in str(ei.value)
