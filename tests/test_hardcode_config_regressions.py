# -*- coding: utf-8 -*-
"""
tests/test_hardcode_config_regressions.py
驗證 A-06 / A-09 / A-19 / A-20 的硬編碼設定化：
  - 避險單缺 TXF 報價時 fail-closed，不以 22000/23000 代打。
  - 再平衡與宏觀避險 API 缺少帳戶資金時明確拒絕。
  - 風控/資金配置上限只有單一來源，且非法環境變數會 raise。
  - 決策日使用明確台北時區，不依賴機器本地時間。
  - 位元組碼備份路徑不再寫死開發機絕對路徑。
"""
import datetime
import inspect

import pytest
from fastapi.testclient import TestClient

from app import app


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


class TestHedgePriceFailClosed:
    def test_overlay_without_txf_price_generates_no_futures_orders(self, monkeypatch, frozen_omni_market):
        from core.alpha_to_execution_pipeline import AlphaToExecutionPipeline
        from core.portfolio_optimizer import (
            InstitutionalPortfolioOptimizer,
            PortfolioOptimizationResult,
        )
        from core.oms.router import PaperBrokerClient

        pipeline = AlphaToExecutionPipeline(router=PaperBrokerClient(initial_cash=10_000_000.0))
        fake_opt = PortfolioOptimizationResult(
            objective="MAX_SHARPE",
            symbols=["2330"],
            weights=[1.0],
            bl_expected_returns=[0.15],
            expected_portfolio_return=15.0,
            expected_portfolio_volatility=18.0,
            expected_sharpe_ratio=0.83,
            diversification_ratio=1.0,
            max_weight=1.0,
            min_weight=1.0,
            herfindahl_index=1.0,
            summary="Test",
            hedging_overlay={
                "is_hedging_active": True,
                "taifex_overlay": {"txf_contracts": 1, "mtx_contracts": 2},
            },
        )
        monkeypatch.setattr(InstitutionalPortfolioOptimizer, "optimize", lambda *a, **k: fake_opt)

        plan = pipeline.generate_rebalance_plan(
            symbols=["2330"],
            historical_returns=[[0.01 * (i % 3 - 1) for i in range(20)]],
            current_positions={},
            current_prices={"2330": 600.0},
            total_portfolio_capital=5_000_000.0,
            current_cash=5_000_000.0,
        )

        assert not [o for o in plan.parent_orders if o.stock_id in ("TXF", "MTX")]
        assert not [o for o in plan.child_orders if o.details.get("asset_class") == "TAIFEX_FUTURE"]
        assert any(msg.startswith("HEDGE_DATA_UNAVAILABLE") for msg in plan.diagnostics)

    def test_macro_hedging_engine_refuses_synthetic_index(self, monkeypatch):
        from core import data_provider as dp
        from core.macro_hedging_engine import MacroHedgingEngine

        monkeypatch.setattr(dp.UnifiedDataProvider, "get_kline", classmethod(lambda cls, *a, **k: None))
        with pytest.raises(ValueError, match="TXF_PRICE_UNAVAILABLE"):
            MacroHedgingEngine.size_taifex_overlay(2_000_000.0)

        res = MacroHedgingEngine.size_taifex_overlay(2_400_000.0, txf_price=27000.0)
        assert res.txf_price == 27000.0
        assert res.txf_contracts != int(round(2_400_000.0 / (23000.0 * 200.0)))

    def test_build_hedging_card_crypto_does_not_require_twii(self, monkeypatch):
        from core import data_provider as dp
        from core.macro_hedging_engine import MacroHedgingEngine

        monkeypatch.setattr(dp.UnifiedDataProvider, "get_kline", classmethod(lambda cls, *a, **k: None))
        card = MacroHedgingEngine.build_hedging_card(
            market="CRYPTO",
            portfolio_capital=1_000_000.0,
            weights=[1.0],
            asset_returns_matrix=[[0.01, -0.005, 0.002, 0.004, -0.001]],
            benchmark_returns=[0.002, -0.001, 0.001, 0.003, 0.0],
            regime_str="VOLATILE_RANGE",
            txf_price=None,
        )
        assert card.crypto_overlay is not None
        assert card.taifex_overlay is None

    def test_build_hedging_card_tw_stock_requires_real_txf_price(self, monkeypatch):
        from core import data_provider as dp
        from core.macro_hedging_engine import MacroHedgingEngine

        monkeypatch.setattr(dp.UnifiedDataProvider, "get_kline", classmethod(lambda cls, *a, **k: None))
        common = dict(
            market="TW_STOCK",
            portfolio_capital=1_000_000.0,
            weights=[1.0],
            asset_returns_matrix=[[0.01, -0.005, 0.002, 0.004, -0.001]],
            benchmark_returns=[0.002, -0.001, 0.001, 0.003, 0.0],
            regime_str="VOLATILE_RANGE",
        )
        with pytest.raises(ValueError, match="TXF_PRICE_UNAVAILABLE"):
            MacroHedgingEngine.build_hedging_card(txf_price=None, **common)

        card = MacroHedgingEngine.build_hedging_card(txf_price=27000.0, **common)
        assert card.taifex_overlay is not None
        assert card.taifex_overlay.txf_price == 27000.0


class TestCapitalInputsRequired:
    def test_rebalance_api_without_capital_is_422(self, client):
        r = client.post("/api/terminal/oms/rebalance_plan", json={"symbols": ["2330"]})
        assert r.status_code == 422
        detail = r.json()["detail"]
        assert set(detail["missing"]) == {"total_capital", "current_cash"}
        assert detail["status"] == "DATA_UNAVAILABLE"

    def test_rebalance_service_without_capital_raises(self):
        from api.services.terminal_portfolio_service import TerminalPortfolioService

        with pytest.raises(ValueError, match="MISSING_ACCOUNT_CAPITAL"):
            TerminalPortfolioService.generate_rebalance_plan(symbols=["2330"])

    def test_macro_hedge_api_without_inputs_is_422(self, client):
        r = client.get("/api/terminal/macro_hedge_plan")
        assert r.status_code == 422
        missing = {e["loc"][-1] for e in r.json()["detail"] if e["type"] == "missing"}
        assert missing == {"portfolio_capital", "portfolio_beta"}

    def test_macro_hedge_service_without_inputs_raises(self):
        from api.services.terminal_risk_service import TerminalRiskService

        with pytest.raises(ValueError, match="MISSING_HEDGE_INPUTS"):
            TerminalRiskService.get_macro_hedge_plan()


class TestPolicySingleSource:
    def test_risk_gate_and_allocator_share_policy_defaults(self):
        from core.oms.risk_gate import PreTradeRiskGate
        from core.oms.capital_allocator import ConcurrentCapitalAllocator
        from core.oms.policy import (
            MAX_SINGLE_LOTS,
            MAX_ORDER_NOTIONAL_TWD,
            MAX_SINGLE_POSITION_PCT,
            MAX_TOTAL_EXPOSURE_PCT,
        )

        gate = PreTradeRiskGate()
        assert gate.max_single_lots == MAX_SINGLE_LOTS
        assert gate.max_notional_twd == MAX_ORDER_NOTIONAL_TWD
        assert gate.max_single_position_pct == MAX_SINGLE_POSITION_PCT
        allocator = ConcurrentCapitalAllocator()
        assert allocator.max_single_position_pct == MAX_SINGLE_POSITION_PCT
        assert allocator.max_total_exposure_pct == MAX_TOTAL_EXPOSURE_PCT

        gate_src = inspect.getsource(PreTradeRiskGate.__init__)
        assert "20_000_000" not in gate_src
        assert "0.20" not in gate_src

    def test_invalid_policy_env_fails_closed(self, monkeypatch):
        from core.oms import policy

        monkeypatch.setenv("QUANT_RISK_MAX_SINGLE_POSITION_PCT", "1.5")
        with pytest.raises(ValueError):
            policy._pct("QUANT_RISK_MAX_SINGLE_POSITION_PCT", 0.20)
        monkeypatch.setenv("QUANT_RISK_MAX_SINGLE_LOTS", "0")
        with pytest.raises(ValueError):
            policy._positive_int("QUANT_RISK_MAX_SINGLE_LOTS", 50)


class TestMarketTimezoneAndPaths:
    def test_market_clock_is_explicit_taipei(self):
        from core.market_time import market_now, market_today

        now = market_now()
        assert now.utcoffset() == datetime.timedelta(hours=8)
        assert market_today() == now.date()

    def test_core_init_has_no_hardcoded_user_path(self):
        import core

        src = inspect.getsource(core)
        assert "c:/users/" not in src.lower() and "c:\\users\\" not in src.lower()
        assert "OneDrive" not in src
        assert isinstance(core._PYC_DIRS, list)
