"""Config, waktu, model rekomendasi, dan helper aturan."""

import json
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from aldef.core.config import Watchlist, market_for_ticker
from aldef.core.models import (
    Action, DataFreshness, DataPoint, Freshness, Recommendation, RiskVerdict, Source, Status,
)
from aldef.core.rules import check, check_point, flag, split
from aldef.core.timeutil import NaiveDatetimeError, fmt_display, iso_utc, parse_iso_utc

UTC = timezone.utc


# --- config --------------------------------------------------------------------
def test_config_loads(cfg):
    assert set(cfg.settings.markets) == {"NASDAQ", "NYSE", "IDX"}
    assert cfg.settings.markets["IDX"].currency == "IDR"
    assert all(t.endswith(".JK") for t in cfg.watchlist.IDX)
    assert len(cfg.config_hash) == 16


def test_watchlist_rejects_idx_without_suffix():
    with pytest.raises(ValidationError):
        Watchlist(IDX=["BBRI"])
    with pytest.raises(ValidationError):
        Watchlist(NASDAQ=["BBRI.JK"])


def test_market_for_ticker(cfg):
    assert market_for_ticker("BBRI.JK") == "IDX"
    assert market_for_ticker("AAPL", cfg) == "NASDAQ"
    assert market_for_ticker("KO", cfg) == "NYSE"
    with pytest.raises(LookupError):
        market_for_ticker("ZZZZ", cfg)


def test_database_url_required(cfg, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        cfg.database_url()


# --- waktu ---------------------------------------------------------------------
def test_iso_utc_roundtrip():
    dt = datetime(2026, 11, 28, 2, 0, tzinfo=UTC)
    s = iso_utc(dt)
    assert s == "2026-11-28T02:00:00Z"
    assert parse_iso_utc(s) == dt


def test_iso_converts_from_other_tz():
    wib = timezone(timedelta(hours=7))
    assert iso_utc(datetime(2026, 11, 28, 9, 0, tzinfo=wib)) == "2026-11-28T02:00:00Z"


def test_naive_rejected():
    with pytest.raises(NaiveDatetimeError):
        iso_utc(datetime(2026, 11, 28, 9, 0))


def test_display_wib():
    assert fmt_display(datetime(2026, 11, 28, 2, 0, tzinfo=UTC)) == "28-11-2026 09:00 WIB"


# --- aturan --------------------------------------------------------------------
def test_check_operators():
    assert check("rsi_max", 55.0, "<=", 70).passed
    assert not check("rsi_max", 75.0, "<=", 70).passed
    assert check("in_band", 5, "between", (1, 10)).passed


def test_check_missing_value_fails():
    r = check("volume_ratio", None, ">=", 1.5)
    assert not r.passed and "missing" in r.message


def test_check_nan_treated_as_missing():
    assert not check("x", float("nan"), ">", 0).passed


def test_check_point_stale_fails_even_if_value_ok():
    dp = DataPoint(name="close", value=100.0, freshness=Freshness.STALE,
                   source=Source(provider="yfinance", as_of=datetime(2026, 11, 20, tzinfo=UTC)))
    r = check_point("close_above_ma50", dp, ">", 90)
    assert not r.passed
    assert "stale" in r.message
    assert r.source == "yfinance"


def test_split():
    p, f = split([flag("a", True), flag("b", False), flag("c", True)])
    assert [r.rule for r in p] == ["a", "c"] and [r.rule for r in f] == ["b"]


# --- rekomendasi ---------------------------------------------------------------
def _rec(**kw):
    base = dict(
        id="rec_test", market="IDX", ticker="BBRI.JK", currency="IDR", action=Action.BUY,
        unit="lot", risk_verdict=RiskVerdict.PASS,
        data_freshness=DataFreshness(provider="yfinance", as_of=datetime(2026, 11, 27, 9, tzinfo=UTC)),
    )
    base.update(kw)
    return Recommendation(**base)


def test_recommendation_default_pending():
    assert _rec().status == Status.PENDING


def test_block_forces_blocked_status():
    r = _rec(risk_verdict=RiskVerdict.BLOCK, status=Status.PENDING)
    assert r.status == Status.BLOCKED


def test_recommendation_json_format():
    d = _rec(entry=4500, stop_loss=4400, target=4800, quantity=10).to_json_dict()
    for key in ["id", "created_at", "market", "ticker", "currency", "action", "setup", "entry",
                "stop_loss", "target", "quantity", "unit", "max_loss", "max_loss_idr", "reward_risk",
                "scores", "rules_passed", "rules_failed", "risk_verdict", "risk_reasons",
                "data_freshness", "sources", "status"]:
        assert key in d
    assert d["created_at"].endswith("Z")
    assert d["data_freshness"]["as_of"] == "2026-11-27T09:00:00Z"
    assert d["action"] == "BUY" and d["status"] == "PENDING"
    json.dumps(d)  # harus bisa diserialisasi


def test_recommendation_rejects_naive_datetime():
    with pytest.raises((ValidationError, NaiveDatetimeError)):
        _rec(created_at=datetime(2026, 11, 28, 9, 0))


def test_cross_validation_target_below_min_rr(cfg):
    from aldef.core.config import ConfigError, validate_cross

    s = cfg.setups.setups["pullback_ema"]
    bad = s.model_copy(update={"params": s.params.model_copy(update={"target_r_multiple": 1.5})})
    cfg2 = cfg.model_copy(update={"setups": cfg.setups.model_copy(update={"setups": {"pullback_ema": bad}})})
    with pytest.raises(ConfigError, match="selalu BLOCK"):
        validate_cross(cfg2)


def test_find_project_root(tmp_path, monkeypatch):
    from aldef.core.config import SOURCE_ROOT, find_project_root

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "settings.yaml").write_text("x: 1", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    monkeypatch.delenv("ALDEF_HOME", raising=False)
    monkeypatch.chdir(tmp_path / "sub")
    assert find_project_root() == tmp_path.resolve()          # dari folder kerja / induknya
    monkeypatch.setenv("ALDEF_HOME", str(SOURCE_ROOT))
    assert find_project_root() == SOURCE_ROOT                 # ALDEF_HOME menang
