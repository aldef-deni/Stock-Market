"""Sizing per lembar (AS) & per lot (IDX), fraksi harga, ARA/ARB."""

import pytest

from aldef.modules.risk import auto_rejection_for, on_tick_grid, position_size, round_to_tick, tick_for


@pytest.fixture()
def us(cfg):
    return cfg.risk.markets["NASDAQ"]


@pytest.fixture()
def idx(cfg):
    return cfg.risk.markets["IDX"]


# --- sizing AS (per lembar) --------------------------------------------------------
def test_us_per_share(us):
    sz = position_size(entry=100, stop=95, capital=10_000, mrisk=us, max_position_pct=100)
    assert sz.allowed_loss == 100.0
    assert (sz.quantity, sz.shares) == (20, 20)  # 100 / 5


def test_us_rounds_down(us):
    sz = position_size(entry=100, stop=97, capital=10_000, mrisk=us, max_position_pct=100)
    assert sz.shares == 33  # 100/3 = 33,33 → 33, risiko 99 <= 100


def test_us_capped_by_position_limit(us):
    sz = position_size(entry=50, stop=48, capital=10_000, mrisk=us, max_position_pct=20)
    # tanpa batas: 100/2 = 50 lembar = $2.500 > $2.000 (20%) → 40 lembar
    assert sz.shares == 40 and sz.capped_by_position_limit


def test_us_exact_position_limit_not_capped(us):
    sz = position_size(entry=100, stop=95, capital=10_000, mrisk=us, max_position_pct=20)
    assert sz.shares == 20 and not sz.capped_by_position_limit


# --- sizing IDX (per lot = 100 lembar) ---------------------------------------------
def test_idx_per_lot(idx):
    sz = position_size(entry=4500, stop=4300, capital=100_000_000, mrisk=idx, max_position_pct=100)
    assert sz.allowed_loss == 1_000_000
    assert sz.quantity == 50 and sz.shares == 5_000  # 1jt / 200 = 5.000 lembar = 50 lot


def test_idx_lot_rounds_down(idx):
    sz = position_size(entry=4500, stop=4270, capital=100_000_000, mrisk=idx, max_position_pct=100)
    # 1.000.000 / 230 = 4.347 lembar → 43 lot (bukan 44); risiko 4.300 x 230 = 989.000
    assert sz.quantity == 43 and sz.shares == 4_300
    assert sz.shares * 230 <= sz.allowed_loss


def test_idx_capped_by_position_limit(idx):
    sz = position_size(entry=4500, stop=4300, capital=100_000_000, mrisk=idx, max_position_pct=20)
    # maks Rp20jt → 4.444 lembar → 44 lot
    assert sz.quantity == 44 and sz.shares == 4_400 and sz.capped_by_position_limit


def test_idx_less_than_one_lot(idx):
    sz = position_size(entry=4500, stop=4300, capital=1_000_000, mrisk=idx, max_position_pct=100)
    assert sz.quantity == 0 and sz.shares == 0  # 10.000/200 = 50 lembar < 1 lot


def test_invalid_stop_gives_zero(idx):
    assert position_size(4500, 4600, 100_000_000, idx, 100).quantity == 0
    assert position_size(4500, 4500, 100_000_000, idx, 100).quantity == 0


# --- fraksi harga -------------------------------------------------------------------
@pytest.mark.parametrize("price,tick", [(50, 1), (199, 1), (200, 2), (499, 2), (500, 5), (1999, 5),
                                        (2000, 10), (4990, 10), (5000, 25), (12_000, 25)])
def test_idx_tick_bands(idx, price, tick):
    assert tick_for(price, idx.tick_size) == tick


@pytest.mark.parametrize("price,mode,expected", [
    (4537.82, "down", 4530), (3579.19, "down", 3570), (3579.19, "nearest", 3580),
    (4996, "up", 5000), (5010, "down", 5000), (5013, "nearest", 5025), (5012, "nearest", 5000),
    (201, "down", 200), (203, "up", 204), (199.6, "nearest", 200), (1997, "up", 2000),
])
def test_idx_round_to_tick(idx, price, mode, expected):
    out = round_to_tick(price, idx.tick_size, mode)
    assert out == expected
    assert on_tick_grid(out, idx.tick_size)


@pytest.mark.parametrize("price,mode,expected", [
    (12.345, "nearest", 12.35), (12.349, "down", 12.34), (12.341, "up", 12.35),
    (0.56789, "nearest", 0.5679), (0.99996, "up", 1.0), (358.54, "nearest", 358.54),
])
def test_us_round_to_tick(us, price, mode, expected):
    assert round_to_tick(price, us.tick_size, mode) == expected


def test_off_grid_detected(idx, us):
    assert not on_tick_grid(4537, idx.tick_size)
    assert on_tick_grid(4530, idx.tick_size)
    assert not on_tick_grid(12.345, us.tick_size)


# --- ARA / ARB ------------------------------------------------------------------------
@pytest.mark.parametrize("price,ara", [(50, 35), (200, 35), (201, 25), (5000, 25), (5001, 20)])
def test_auto_rejection_bands(idx, price, ara):
    assert auto_rejection_for(price, idx.auto_rejection).ara_pct == ara


def test_no_auto_rejection_for_us(us):
    assert auto_rejection_for(100, us.auto_rejection) is None
