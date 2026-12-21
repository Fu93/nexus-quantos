# -*- coding: utf-8 -*-
"""迴歸測試：組合優化器不變量（2026-10-10 修復＋驗證對應）。

core/portfolio_optimizer.py：
- _project_bounded_simplex：對抗性情境下總和與邊界必須同時成立
  （傳統 clip-then-renormalize 會擊穿上限；本實作已正確，測試鎖定）。
- BlackLittermanOptimizer：非有限報酬/市值輸入必須 fail-loud
  （舊行為：靜默回傳 NaN 權重＋NaN 夏普）。
"""
import math
import random

import pytest

from core.portfolio_optimizer import (
    BlackLittermanOptimizer as BLO,
    _project_bounded_simplex as proj,
)


def _assert_simplex(w, bounds, target=1.0):
    assert abs(sum(w) - target) < 1e-6
    for wi, (lo, hi) in zip(w, bounds):
        assert lo - 1e-9 <= wi <= hi + 1e-9


def test_projection_clip_breaker():
    # 0.9 權重 kript：clip-then-renormalize 會給出 0.64 擊穿 0.4 上限
    w = proj([0.9, 0.05, 0.05], [(0.02, 0.4)] * 3)
    _assert_simplex(w, [(0.02, 0.4)] * 3)
    assert max(w) <= 0.4 + 1e-9


def test_projection_wild_and_short():
    w = proj([5.0, -3.0, 2.0], [(0.0, 0.6)] * 3)
    _assert_simplex(w, [(0.0, 0.6)] * 3)
    w2 = proj([0.2, 0.2], [(-0.3, 0.0), (0.02, 0.4)])
    assert w2[0] <= 0.0 + 1e-9 and w2[1] >= 0.02 - 1e-9


def test_projection_infeasible_returns_highs():
    w = proj([0.5, 0.5], [(0.0, 0.3), (0.0, 0.3)])
    assert w == [0.3, 0.3]


@pytest.mark.parametrize("bad_rets,bad_caps", [
    ([[0.01] * 30 + [float("nan")] * 30, [0.02] * 60], [1.0, 1.0]),
    ([[0.01] * 60, []], [1.0, 1.0]),
    ([[0.01] * 60, [None] * 60], [1.0, 1.0]),
    ([[0.01] * 60, [0.02] * 60], [1.0, float("inf")]),
])
def test_optimizer_rejects_nonfinite_inputs(bad_rets, bad_caps):
    with pytest.raises(ValueError):
        BLO(symbols=["A", "B"], historical_returns=bad_rets,
            market_caps=bad_caps, confidence_scores=[80.0, 60.0])


def test_optimizer_clean_result_invariants():
    rng = random.Random(7)
    ra = [rng.gauss(0.001, 0.02) for _ in range(120)]
    rb = [rng.gauss(0.0005, 0.015) for _ in range(120)]
    o = BLO(symbols=["A", "B"], historical_returns=[ra, rb],
            market_caps=[2e6, 1e6], confidence_scores=[82.0, 65.0])
    r = o.optimize(objective="MAX_SHARPE")
    assert all(math.isfinite(x) for x in r.weights)
    assert math.isfinite(r.expected_sharpe_ratio)
    assert abs(sum(r.weights) + r.cash_weight - 1.0) < 1e-6
    assert max(r.weights) <= 0.4 + 1e-9
