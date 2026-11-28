"""Modul valuasi: aturan fundamental, data kosong tidak dihitung, peer sektor, cache, skor total."""

from datetime import datetime, timedelta, timezone

import pytest

from aldef.core import repo
from aldef.modules import valuation
from aldef.pipeline import scoring

UTC = timezone.utc
NOW = datetime(2026, 11, 30, 22, 0, tzinfo=UTC)
BBRI = {"pe": 7.35, "pb": 1.38, "ps": 3.1, "market_cap": 4.67e14, "roe": 0.187, "debt_to_equity": None,
        "profit_margin": 0.43, "sector": "Financial Services", "provider": "yfinance"}
ANT = {"pe": None, "pb": -1.35, "ps": 34.8, "market_cap": 1.2e12, "roe": None, "debt_to_equity": 1767.5,
       "profit_margin": 0.0, "sector": "Technology", "provider": "yfinance"}


def rules(a):
    return {r.rule: r for r in a.rules}


def test_healthy_bank(cfg):
    a = valuation.assess(BBRI, "IDR", cfg.valuation)
    r = rules(a)
    assert r["val_profitable"].passed and r["val_pe_max"].passed and r["val_pb_max"].passed
    assert r["val_roe_min"].passed and r["val_market_cap_min"].passed
    assert r["val_debt_equity_max"].value is None          # bank: D/E kosong → tidak dihitung
    assert r["val_pe_vs_sector"].value is None              # peer kurang → tidak dihitung
    assert a.score == 100.0 and len(a.scored) == 5


def test_loss_making_new_listing(cfg):
    a = valuation.assess(ANT, "USD", cfg.valuation)
    r = rules(a)
    assert not r["val_profitable"].passed                    # margin 0 → tidak untung
    assert r["val_pe_max"].value is None and "rugi" in r["val_pe_max"].message
    assert not r["val_pb_max"].passed                        # P/B negatif
    assert not r["val_debt_equity_max"].passed and r["val_market_cap_min"].passed
    assert a.score == pytest.approx(100 * 1 / 4)


def test_sector_peers(cfg):
    a = valuation.assess({**BBRI, "pe": 20.0}, "IDR", cfg.valuation, peer_pes=[8.0, 9.0, 10.0, -5.0])
    r = rules(a)
    assert a.sector_median_pe == 9.0 and a.peers == 3
    assert not r["val_pe_vs_sector"].passed and r["val_pe_vs_sector"].threshold == 13.5


def test_no_data_at_all(cfg):
    a = valuation.assess(None, "USD", cfg.valuation)
    assert a.score is None and all(r.value is None for r in a.rules)


def test_weight_zero_keeps_total_unchanged(cfg):
    base = scoring.build_scores(80, 90, 50, 100, cfg.scoring)
    with_val = scoring.build_scores(80, 90, 50, 100, cfg.scoring, valuation=10)
    assert base.total == with_val.total and with_val.valuation == 10


def test_weight_positive_counts_and_none_is_neutral(cfg):
    sc = cfg.scoring.model_copy(update={"weights": cfg.scoring.weights.model_copy(update={"valuation": 0.25})})
    w = 0.25 + 0.45 + 0.15 + 0.15 + 0.25
    assert scoring.build_scores(100, 100, 100, 100, sc, valuation=0).total == pytest.approx(round(100 * 1.0 / w, 2))
    assert scoring.build_scores(100, 100, 100, 100, sc, valuation=None).total == pytest.approx(
        round((100 * 1.0 + 0.25 * 50) / w, 2))


def test_fundamentals_cache_and_peers(engine):
    repo.save_fundamentals(engine, ticker="BBRI.JK", market="IDX", data=BBRI, fetched_at=NOW)
    repo.save_fundamentals(engine, ticker="BMRI.JK", market="IDX", data={**BBRI, "pe": 9.1}, fetched_at=NOW)
    repo.save_fundamentals(engine, ticker="BBRI.JK", market="IDX", data={**BBRI, "pe": 7.5}, fetched_at=NOW)  # upsert
    assert repo.get_fundamentals(engine, "BBRI.JK")["data"]["pe"] == 7.5
    assert repo.sector_pes(engine, "IDX", "Financial Services", exclude="BBRI.JK") == [9.1]


def test_services_fundamentals_uses_cache(make_svc_factory):
    svc = make_svc_factory(NOW)
    svc.fundamentals_fn = None
    calls = []

    class P:
        name = "fakeprov"

        def fundamentals(self, t):
            calls.append(t)
            return {**BBRI, "provider": "fakeprov"}

    svc.md.prices = P()
    d1, _ = svc.fundamentals("BBRI.JK", "IDX")
    d2, _ = svc.fundamentals("BBRI.JK", "IDX")
    assert d1["pe"] == 7.35 and d2["pe"] == 7.35 and calls == ["BBRI.JK"]     # kedua dari cache DB
    v = svc.valuation("BBRI.JK", "IDX")
    assert v.score == 100.0
