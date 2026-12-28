# -*- coding: utf-8 -*-
"""再平衡計畫必須遵守自己宣告的單一權重上限 (模組間對不上的回歸測試)。"""
import pytest

from core.alpha_to_execution_pipeline import AlphaToExecutionPipeline
from core.oms.policy import MAX_SINGLE_POSITION_PCT, MAX_SINGLE_WEIGHT
from core.oms.router import PaperBrokerClient
from core.portfolio_optimizer import (
    InstitutionalPortfolioOptimizer,
    PortfolioOptimizationResult,
)


def _fake_optimizer_result(weight: float) -> PortfolioOptimizationResult:
    return PortfolioOptimizationResult(
        objective="MAX_SHARPE",
        symbols=["2330"],
        weights=[weight],
        bl_expected_returns=[0.15],
        expected_portfolio_return=15.0,
        expected_portfolio_volatility=18.0,
        expected_sharpe_ratio=0.83,
        diversification_ratio=1.0,
        max_weight=1.0,
        min_weight=1.0,
        herfindahl_index=1.0,
        summary="Test",
        hedging_overlay=None,
    )


def test_pipeline_clamps_optimizer_weight_to_declared_and_policy_cap(monkeypatch, frozen_omni_market):
    """優化器回傳 100% 時，計畫不得原樣生成訂單去撞風控上限。"""
    monkeypatch.setattr(
        InstitutionalPortfolioOptimizer,
        "optimize",
        lambda *a, **k: _fake_optimizer_result(1.0),
    )
    pipeline = AlphaToExecutionPipeline(router=PaperBrokerClient(initial_cash=10_000_000.0))

    plan = pipeline.generate_rebalance_plan(
        symbols=["2330"],
        historical_returns=[[0.01 * (i % 3 - 1) for i in range(20)]],
        current_positions={},
        current_prices={"2330": 600.0},
        total_portfolio_capital=5_000_000.0,
        current_cash=5_000_000.0,
    )

    expected_cap = min(MAX_SINGLE_WEIGHT, MAX_SINGLE_POSITION_PCT)
    # 規劃層必須低於風控上限(留執行摩擦緩衝)，但不得低到失去意義。
    assert 0.0 < plan.target_weights["2330"] < expected_cap
    assert plan.target_weights["2330"] >= expected_cap * 0.95
    assert any(d.startswith("WEIGHT_CLAMPED") for d in plan.diagnostics)
    # 被削掉的權重保留現金，不得自動灌到其他標的。
    assert plan.target_shares["2330"] * 600.0 < 5_000_000.0 * expected_cap
