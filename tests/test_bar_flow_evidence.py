"""Evidence requirements for sampled OFI and the descriptive BVC clock."""
import json
from statistics import NormalDist, stdev

import pytest

from core.order_flow_toxicity_engine import OrderFlowToxicityEngine as E

CLOSES = [100, 102, 101, 100, 103, 99, 101, 101]
VOLUMES = [4, 10, 3, 14, 20, 7, 11, 5]
BOOK = dict(
    bids_prev=[(100, 100), (99, 60)], asks_prev=[(101, 80), (102, 24)],
    bids_curr=[(100, 75), (98, 40)], asks_curr=[(102, 90), (103, 45)],
)


def estimate(**kw):
    args = dict(closes=CLOSES, volumes=VOLUMES, adv_20_volume=10, num_buckets=4)
    return E.compute_vpin_from_bars(**{**args, **kw})


@pytest.mark.parametrize("bars", [
    {}, {"closes": [], "volumes": []}, {"closes": [100, 103, 98, 100], "volumes": [10] * 4},
])
def test_insufficient_bars_never_report_a_clear_market_or_any_numerical_score(bars):
    card = E.evaluate_microstructure_toxicity("2330", **bars)
    assert card.ofi.status == card.vpin.status == "DATA_UNAVAILABLE"
    assert card.ofi.level1_ofi is card.ofi.ofi_zscore is card.vpin.vpin is None
    assert card.ofi.order_flow_state == card.vpin.flow_direction == "DATA_UNAVAILABLE"
    assert card.vpin.buy_ratio is card.vpin.sell_ratio is card.vpin.bucket_volume is None
    assert card.is_flow_veto_triggered is card.vpin.is_toxicity_hazard is None
    assert "正常" not in card.verdict
    json.dumps(card.to_dict(), allow_nan=False)


@pytest.mark.parametrize("bad", [
    {"volumes": VOLUMES[1:]}, {"volumes": VOLUMES[:-1] + [False]}, {"volumes": VOLUMES[:-1] + [-3]},
    {"volumes": [0] * 8}, {"volumes": [3.5] * 8}, {"volumes": [float("inf")] * 8},
    {"closes": [0] * 8}, {"closes": [True] * 8}, {"closes": [float("nan")] * 8},
    {"closes": [100] * 8}, {"closes": list(range(100, 108))}, {"closes": [1.79e308, 1] * 4},
    {"num_buckets": True}, {"num_buckets": 0}, {"num_buckets": 1.25}, {"num_buckets": 10001},
    {"adv_20_volume": None}, {"adv_20_volume": 0}, {"adv_20_volume": 1e-310}, {"adv_20_volume": True},
    {"adv_20_volume": float("nan")}, {"bar_interval": "AUTO"},
])
def test_no_fabricated_prices_sizes_or_variance_floors(bad):
    data = estimate(**bad)
    assert data.reason and data.status == "DATA_UNAVAILABLE"
    assert data.vpin is data.buy_ratio is data.sell_ratio is None


def test_exact_complete_buckets_match_a_share_by_share_reference():
    result = estimate()
    changes = [b - a for a, b in zip(CLOSES, CLOSES[1:])]
    cdf = NormalDist(0, stdev(changes))
    shares = [None] * VOLUMES[0]
    for change, size in zip(changes, VOLUMES[1:], strict=True):
        shares.extend([cdf.cdf(change)] * size)
    buckets = [shares[i:i + 10] for i in range(0, len(shares), 10)]
    selected = [sum(b) for b in buckets if len(b) == 10 and None not in b][-4:]
    assert result.status == "ESTIMATE" and result.basis == "bar_close_bvc"
    assert result.num_buckets == result.requested_buckets == 4 and result.completed_buckets == 7
    assert result.excluded_buckets == 1 and result.unclassified_shares == 4
    assert result.partial_shares == 4 and result.bucket_volume == 10
    assert result.buy_volume_total == pytest.approx(sum(selected))
    assert result.sell_volume_total == pytest.approx(40 - sum(selected))
    assert result.buy_ratio + result.sell_ratio == pytest.approx(1)
    assert result.vpin == pytest.approx(sum(abs(2 * x - 10) for x in selected) / 40)
    assert result.is_toxicity_hazard is result.is_toxic_sell_hazard is result.is_toxic_buy_momentum is None
    assert result.adverse_selection_risk is None and result.toxicity_level == "UNASSESSED"


def test_trailing_half_bucket_excluded_from_window_and_scale():
    base = estimate(volumes=VOLUMES[:-1] + [1])
    more = estimate(volumes=VOLUMES[:-1] + [1, 9], closes=CLOSES + [50000])
    assert more.partial_shares == 9
    assert base.partial_shares == 0 and base.vpin == more.vpin
    assert base.buy_volume_total == more.buy_volume_total
    short = estimate(num_buckets=7)
    assert short.reason == "INSUFFICIENT_COMPLETE_BUCKETS" and short.num_buckets == 0
    assert short.vpin is None and short.completed_buckets == 7 and short.excluded_buckets == 1


def test_declared_intraday_and_daily_buckets_do_not_change_with_observed_pace():
    assert estimate(adv_20_volume=100).bucket_volume == 100
    assert estimate(adv_20_volume=100, bar_interval="INTRADAY").bucket_volume == 25
    assert estimate(adv_20_volume=100.1, bar_interval="INTRADAY").bucket_volume == 26


def test_flat_tail_can_have_exact_zero_estimated_imbalance_and_huge_blocks_are_bounded():
    zero = estimate(volumes=VOLUMES[:-1] + [10**12])
    assert zero.completed_buckets >= 10**11 and zero.partial_shares == 9
    assert zero.vpin == 0 and zero.sell_ratio == zero.buy_ratio == .5
    assert zero.flow_direction == "BALANCED" and zero.is_toxicity_hazard is None


@pytest.mark.parametrize("bad", [
    {"bids_curr": []}, {"asks_prev": None}, {"bids_prev": [(101, 1)]}, {"asks_curr": [(99, 100)]},
    {"bids_curr": [(100, 1), (101, 1)]}, {"asks_prev": [(101, 5), (101, 1)]},
    {"bids_prev": [(float("inf"), 12)]}, {"asks_curr": [(102, 0)]}, {"asks_prev": [(101, 1.5)]},
    {"asks_prev": [(101, True)]}, {"bids_curr": [(10,)]}, {"depth_levels": 0}, {"depth_levels": True},
    {"depth_levels": 6}, {"historical_ofi_series": [1, True, 2]}, {"historical_ofi_series": [float("nan")]},
])
def test_book_integrity_before_weighting(bad):
    result = E.compute_level_ofi(**{**BOOK, **bad})
    assert result.status == "DATA_UNAVAILABLE" and result.reason
    assert result.level1_ofi is result.bid_flow_component is result.ask_flow_component is None


def test_signed_depth_changes_are_measured_and_reference_does_not_include_current():
    plain = E.compute_level_ofi(**BOOK)
    assert plain.levels_used == 2
    assert plain.bid_flow_component == -25 - 60 / 2
    assert plain.ask_flow_component == 80 + 24 / 2
    assert plain.level1_ofi == 55
    assert plain.multi_level_ofi == 37
    assert plain.ofi_zscore is None and plain.order_flow_state == "UNSCORED"
    constant = E.compute_level_ofi(**BOOK, historical_ofi_series=[0] * 10)
    assert constant.ofi_zscore is None
    prior = [2, -1, -2, 1, 0]
    result = E.compute_level_ofi(**BOOK, historical_ofi_series=prior)
    assert result.ofi_zscore == pytest.approx(37 / stdev(prior))
    assert result.order_flow_state == "BID_PRESSURE"
    assert result.rolling_ofi_sum == 37 and prior == [2, -1, -2, 1, 0]


def test_veto_requires_observed_pressure_and_a_real_reference_distribution():
    daily = dict(closes=[100 - i + (i % 2) * 0.1 for i in range(35)], volumes=[100] * 35, adv_20_volume=100)
    card = E.evaluate_microstructure_toxicity("2330", **daily)
    assert card.vpin.vpin > .99 and card.vpin.flow_direction == "NEGATIVE_PROXY"
    assert card.is_flow_veto_triggered is None and card.vpin.is_toxic_sell_hazard is None
    normal = E.evaluate_microstructure_toxicity("2330", **daily, **BOOK, historical_ofi_series=[-1, 0, 1, 1, -1])
    assert normal.is_flow_veto_triggered is False
    sell = {**BOOK, "bids_curr": [(99, 50)], "asks_curr": [(100, 110)]}
    pressure = E.evaluate_microstructure_toxicity("2330", **sell, historical_ofi_series=[-1, 0, 1, 1, -1])
    assert pressure.ofi.order_flow_state == "ASK_PRESSURE" and pressure.ofi.ofi_zscore < -2.5
    assert pressure.is_flow_veto_triggered is True and pressure.veto_reason
    assert pressure.vpin.vpin is None
