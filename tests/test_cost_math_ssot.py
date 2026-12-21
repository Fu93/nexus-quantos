# -*- coding: utf-8 -*-
"""
tests/test_cost_math_ssot.py
================================================================================
交易成本數學的單一事實來源 (SSOT) 與市場衝擊模型不變量。

事故背景 (2026-10-20 成本數學審計):
- 法定費率字面值 (0.001425 / 0.0030 / 0.0015 / 0.00002) 被重新宣告在
  broker_shioaji、institutional_friction_engine、macd_strategy_engine、
  macro_arbitrage、oms/router、risk_budget、odd_lot_arbitrage 等模組。
- 兩個「市場衝擊」實作對同一筆單給不同價格:
    institutional: 0.5*tick + eta*sigma*sqrt(Q/ADV)*P + 0.5*gamma*sigma*(Q/ADV)*P
    trading_friction: gamma_legacy*sigma*sqrt(Q/ADV)*P (sigma 未給就用 2.5%)

本檔釘住:
1. 費率常數只能在 core/trading_constants.py 定義；其他模組引用它。
2. 稅表 (institutional engine) 與常數逐項相等，含 ETF/當沖/可轉債/期貨。
3. 只剩一個衝擊實作：trading_friction 的每股衝擊必須與
   TaiwanFrictionEngine.calculate_market_impact_slippage 完全相同。
4. 沒有波動/ADV 就拒絕計算，不以 2.5% / shares*100 代打。
5. 費率重構不改變任何既有數字 (calculate_net_rr 無波動時與舊版一致)。
"""
import ast
import inspect
import math
from pathlib import Path

import pytest

from core import trading_constants as tc
from core.institutional_friction_engine import InstrumentType, TaiwanFrictionEngine
from core.trading_friction import TradingFrictionEngine

WORKSPACE = Path(__file__).resolve().parent.parent

#: 法定費率字面值；掃描時只認「名字像費率/稅率」的定義，避免 0.003 的滑價懲罰誤判。
FEE_TAX_LITERALS = {0.001425, 0.0030, 0.0015, 0.0010, 0.00002}
FEE_TAX_NAME_PARTS = ("tax", "fee", "commission")


def _looks_like_fee_tax(name: str) -> bool:
    lowered = name.lower()
    return any(part in lowered for part in FEE_TAX_NAME_PARTS)


def _literal_fee_tax_definitions() -> list:
    """找出名字像費率/稅率、且值為法定費率字面值的定義 (Assign / AnnAssign / 參數預設 / 類別屬性)。"""
    hits = []
    for root in ("core", "api", "taiwan_strategy"):
        for path in sorted((WORKSPACE / root).rglob("*.py")):
            if path.name == "trading_constants.py":
                continue
            if any(part in path.parts for part in ("_archive", "__pycache__", "recovered_candidates")):
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                targets = []
                value = None
                if isinstance(node, ast.Assign):
                    targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
                    value = node.value
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    targets = [node.target.id]
                    value = node.value
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    args = node.args
                    defaults = [None] * (len(args.args) - len(args.defaults)) + list(args.defaults)
                    for arg, default in zip(args.args, defaults):
                        if (
                            _looks_like_fee_tax(arg.arg)
                            and isinstance(default, ast.Constant)
                            and default.value in FEE_TAX_LITERALS
                        ):
                            hits.append(f"{path.relative_to(WORKSPACE)}:{node.lineno} {node.name}({arg.arg})")
                    continue
                if not isinstance(value, ast.Constant) or value.value not in FEE_TAX_LITERALS:
                    continue
                for name in targets:
                    if _looks_like_fee_tax(name):
                        hits.append(f"{path.relative_to(WORKSPACE)}:{node.lineno} {name}={value.value}")
    return hits


class TestFeeTaxConstantsHaveOneOwner:
    def test_no_fee_tax_literal_is_defined_outside_trading_constants(self):
        hits = _literal_fee_tax_definitions()
        assert not hits, f"以下位置仍自行定義法定費率字面值: {hits}"

    def test_ssot_values_are_the_statutory_rates(self):
        assert tc.STATUTORY_COMMISSION_RATE == 0.001425
        assert tc.SWING_TAX_RATE == 0.003
        assert tc.DAY_TRADE_TAX_RATE == 0.0015
        assert tc.ETF_TAX_RATE == 0.001
        assert tc.INDEX_FUTURES_TAX_RATE == 0.00002
        assert tc.MIN_COMMISSION_TWD == 20.0
        assert tc.DEFAULT_BROKER_DISCOUNT == 0.60

    @pytest.mark.parametrize(
        "instrument,day_trade,expected",
        [
            (InstrumentType.STOCK, False, tc.SWING_TAX_RATE),
            (InstrumentType.STOCK, True, tc.DAY_TRADE_TAX_RATE),
            (InstrumentType.ETF, False, tc.ETF_TAX_RATE),
            (InstrumentType.CONVERTIBLE_BOND, False, tc.CONVERTIBLE_BOND_TAX_RATE),
            (InstrumentType.INDEX_FUTURES, False, tc.INDEX_FUTURES_TAX_RATE),
        ],
    )
    def test_tax_table_reads_the_ssot(self, instrument, day_trade, expected):
        got = TaiwanFrictionEngine.calculate_transaction_tax(
            instrument, is_sell=True, is_day_trade=day_trade
        )
        assert got == expected

    def test_engine_attributes_and_coefficients_are_ssot(self):
        engine = TaiwanFrictionEngine()
        assert TaiwanFrictionEngine.STATUTORY_COMMISSION_RATE == tc.STATUTORY_COMMISSION_RATE
        assert TaiwanFrictionEngine.MIN_COMMISSION_TWD == tc.MIN_COMMISSION_TWD
        assert engine.commission_rate == tc.STATUTORY_COMMISSION_RATE * engine.tier.value
        assert engine.impact_eta == tc.IMPACT_ETA
        assert engine.impact_gamma == tc.IMPACT_GAMMA

    def test_trading_friction_engine_class_defaults_are_ssot(self):
        assert TradingFrictionEngine.DEFAULT_COMMISSION_RATE == tc.STATUTORY_COMMISSION_RATE
        assert TradingFrictionEngine.DEFAULT_SWING_TAX_RATE == tc.SWING_TAX_RATE
        assert TradingFrictionEngine.DEFAULT_DAY_TRADE_TAX_RATE == tc.DAY_TRADE_TAX_RATE
        assert TradingFrictionEngine.DEFAULT_MIN_COMMISSION == tc.MIN_COMMISSION_TWD
        assert TradingFrictionEngine.DEFAULT_DISCOUNT == tc.DEFAULT_BROKER_DISCOUNT

    def test_broker_and_backtest_defaults_are_ssot(self):
        from core.broker_shioaji import ShioajiBrokerClient as BrokerClient
        from core.oms.router import PaperBrokerClient
        import taiwan_strategy.backtest.engine as bt

        assert BrokerClient._calc_sell_tax("2330", 1_000_000) == round(1_000_000 * tc.SWING_TAX_RATE)
        assert BrokerClient._calc_sell_tax("0050", 1_000_000) == round(1_000_000 * tc.ETF_TAX_RATE)
        assert BrokerClient._calc_sell_tax("2330", 1_000_000, is_day_trade=True) == round(
            1_000_000 * tc.DAY_TRADE_TAX_RATE
        )
        assert inspect.signature(PaperBrokerClient.__init__).parameters["commission_rate"].default == tc.STATUTORY_COMMISSION_RATE
        assert bt.BUY_FEE == tc.STATUTORY_COMMISSION_RATE
        assert bt.SELL_TAX == tc.SWING_TAX_RATE

    def test_sell_tax_rate_helper_matches_tax_table(self):
        assert tc.sell_tax_rate(code="2330") == tc.SWING_TAX_RATE
        assert tc.sell_tax_rate(code="0050") == tc.ETF_TAX_RATE
        assert tc.sell_tax_rate(code="2330", is_day_trade=True) == tc.DAY_TRADE_TAX_RATE


class TestOneMarketImpactImplementation:
    """trading_friction 不再是第二個衝擊模型。"""

    @pytest.mark.parametrize("price", [12.5, 100.0, 612.5, 2405.0])
    @pytest.mark.parametrize("adv", [1_000_000.0, 10_000_000.0, 100_000_000.0])
    @pytest.mark.parametrize("participation", [0.0005, 0.005, 0.02, 0.08, 0.25])
    @pytest.mark.parametrize("sigma", [0.01, 0.025, 0.05])
    def test_same_order_same_price_as_institutional_engine(self, price, adv, participation, sigma):
        shares = max(1, int(adv * participation))
        engine = TaiwanFrictionEngine()
        expected = engine.calculate_market_impact_slippage(price, shares, adv, sigma)
        got = TradingFrictionEngine.calculate_market_impact(
            price, shares, adv, daily_volatility=sigma
        )
        assert got["impact_per_share"] == round(expected, 4)
        assert got["daily_volatility"] == sigma
        assert got["model"] == "ALMGREN_CHRISS_HALF_SPREAD_TEMP_PERM"

    def test_atr_and_explicit_volatility_are_equivalent(self):
        price = 100.0
        atr = 2.5  # sigma = 2.5%
        a = TradingFrictionEngine.calculate_market_impact(price, 100_000, 10_000_000, atr=atr)
        b = TradingFrictionEngine.calculate_market_impact(
            price, 100_000, 10_000_000, daily_volatility=atr / price
        )
        assert a["impact_per_share"] == b["impact_per_share"]

    def test_slippage_is_monotone_in_size_and_volatility(self):
        small = TradingFrictionEngine.calculate_market_impact(100.0, 10_000, 10_000_000, daily_volatility=0.02)
        big = TradingFrictionEngine.calculate_market_impact(100.0, 2_000_000, 10_000_000, daily_volatility=0.02)
        calm = TradingFrictionEngine.calculate_market_impact(100.0, 2_000_000, 10_000_000, daily_volatility=0.01)
        assert big["impact_per_share"] > small["impact_per_share"]
        assert big["impact_per_share"] > calm["impact_per_share"]

    def test_half_spread_is_always_paid(self):
        """即使是 1 股，也至少付出半個 tick 的跨價成本 (公式結構，不是 clamp)。"""
        got = TradingFrictionEngine.calculate_market_impact(100.0, 1, 10_000_000, daily_volatility=0.01)
        assert got["impact_ticks"] >= 0.5
        assert got["impact_per_share"] >= 0.05  # 100 元 → tick 0.1 → 半檔 0.05

    def test_missing_volatility_is_refused_not_invented(self):
        with pytest.raises(ValueError, match="MISSING_VOLATILITY"):
            TradingFrictionEngine.calculate_market_impact(100.0, 10_000, 10_000_000)

    def test_missing_adv_is_refused_not_approximated(self):
        with pytest.raises(ValueError, match="MISSING_ADV"):
            TradingFrictionEngine.calculate_market_impact(100.0, 10_000, 0, daily_volatility=0.02)

    def test_net_rr_without_volatility_is_unchanged_by_adv(self):
        """沒有波動估計時不得偷偷套 2.5% 預設；ADV 單獨存在不改變 RR。"""
        base = TradingFrictionEngine.calculate_net_rr(
            entry_price=100.0, stop_loss=98.0, take_profit=103.0, code="2330"
        )
        with_adv = TradingFrictionEngine.calculate_net_rr(
            entry_price=100.0, stop_loss=98.0, take_profit=103.0, code="2330", adv_shares=10_000_000
        )
        assert with_adv.net_rr == base.net_rr
        assert with_adv.total_roundtrip_friction == base.total_roundtrip_friction

    def test_net_rr_with_volatility_charges_more_friction(self):
        base = TradingFrictionEngine.calculate_net_rr(
            entry_price=100.0, stop_loss=98.0, take_profit=103.0, code="2330", shares=200_000
        )
        with_impact = TradingFrictionEngine.calculate_net_rr(
            entry_price=100.0,
            stop_loss=98.0,
            take_profit=103.0,
            code="2330",
            shares=200_000,
            adv_shares=1_000_000,
            daily_volatility=0.03,
        )
        assert with_impact.total_roundtrip_friction > base.total_roundtrip_friction
        assert with_impact.net_rr < base.net_rr

class TestExecutionCostEngineUsesTheSharedModel:
    """容量/bps 引擎不得保留第二套校準，也不得在缺波動時編造數字。"""

    def _engine(self):
        from core.execution_cost_engine import ExecutionCostEngine

        return ExecutionCostEngine

    def test_missing_volatility_is_the_documented_unavailable_state(self):
        E = self._engine()
        res = E.calculate_market_impact("2330", 4_000_000, 2405.0, 23_407_574)
        assert res.available is False
        assert res.status == "DATA_UNAVAILABLE"
        assert res.unavailable_reason == "MISSING_VOLATILITY"
        assert res.temporary_impact_bps is None
        assert res.permanent_impact_bps is None
        assert res.half_spread_bps is None
        assert res.total_expected_slippage_bps is None
        # 容量上限只依賴 ADV，仍必須可用 (優化器要能繼續渲染)
        assert res.capped_notional is not None
        assert res.max_safe_single_order_shares is not None

    def test_no_hardcoded_volatility_default_remains(self):
        """掃描實際的預設值，而不是文件字串裡的舉例。"""
        offenders = []
        for name in ("execution_cost_engine.py", "trading_friction.py"):
            path = WORKSPACE / "core" / name
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    a = node.args
                    defaults = [None] * (len(a.args) - len(a.defaults)) + list(a.defaults)
                    for arg, default in zip(a.args, defaults):
                        if "vol" in arg.arg.lower() and isinstance(default, ast.Constant) and default.value in (0.022, 0.025):
                            offenders.append(f"{name}:{node.lineno} {node.name}({arg.arg}={default.value})")
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                    for target in node.targets:
                        if (
                            isinstance(target, ast.Name)
                            and "vol" in target.id.lower()
                            and node.value.value in (0.022, 0.025)
                        ):
                            offenders.append(f"{name}:{node.lineno} {target.id}={node.value.value}")
        assert not offenders, f"仍有衝擊路徑以常數代打波動: {offenders}"

    def test_missing_adv_is_unavailable_and_has_no_capacity_numbers(self):
        E = self._engine()
        res = E.calculate_market_impact("2330", 1_000_000, 100.0, 0, daily_volatility=0.02)
        assert res.status == "DATA_UNAVAILABLE"
        assert res.unavailable_reason == "MISSING_ADV"
        assert res.capped_notional is None
        assert res.max_safe_single_order_shares is None

    def test_total_bps_equals_the_shared_al_per_share_model(self):
        E = self._engine()
        price, adv, sigma = 2405.0, 23_407_574.0, 0.0189
        res = E.calculate_market_impact(
            "2330", 4_000_000, price, adv, daily_volatility=sigma
        )
        assert res.available is True and res.status == "success"
        expected = TaiwanFrictionEngine().calculate_market_impact_slippage(
            price, res.target_shares, adv, sigma
        )
        assert res.total_expected_slippage_bps == round(expected / price * 10000.0, 2)
        parts = res.half_spread_bps + res.temporary_impact_bps + res.permanent_impact_bps
        assert abs(parts - res.total_expected_slippage_bps) < 0.02
        assert res.half_spread_bps > 0

    def test_no_second_calibration_remains(self):
        E = self._engine()
        assert E.ETA_TEMP == tc.IMPACT_ETA
        assert E.ALPHA_PERM == 0.5 * tc.IMPACT_GAMMA

    def test_capacity_caps_are_volatility_independent(self):
        E = self._engine()
        # 100 元 × 1,000,000 股 = 1 億；ADV 1,000,000 → 2% 上限 20,000 股
        res = E.calculate_market_impact("2330", 100_000_000, 100.0, 1_000_000)
        assert res.is_liquidity_capped is True
        assert res.capped_shares == 20_000.0
        assert res.capped_notional == 2_000_000.0
        assert res.available is False

    def test_portfolio_weights_do_not_depend_on_volatility(self):
        E = self._engine()
        args = dict(
            symbols=["2330", "2454"],
            weights=[0.5, 0.5],
            prices=[2405.0, 4150.0],
            adv_20_shares=[23_407_574.0, 7_425_692.0],
            portfolio_capital=10_000_000.0,
        )
        w_with, info_with = E.apply_portfolio_liquidity_constraints(
            **args, daily_volatilities=[0.02, 0.05]
        )
        w_without, info_without = E.apply_portfolio_liquidity_constraints(**args)
        assert w_with == w_without, "波動率不應改變 ADV 容量約束下的權重"
        assert info_with["impact_details"][0]["available"] is True
        assert info_without["impact_details"][0]["available"] is False
        assert info_without["impact_details"][0]["total_expected_slippage_bps"] is None

    def test_optimizer_surfaces_impact_status(self):
        import random

        from core.portfolio_optimizer import InstitutionalPortfolioOptimizer

        rng = random.Random(7)
        rets = [[rng.gauss(0.0005, 0.01) for _ in range(80)] for _ in range(2)]
        opt = InstitutionalPortfolioOptimizer(
            symbols=["2330", "2454"],
            historical_returns=rets,
            sector_map={"2330": "半導體業", "2454": "半導體業"},
            max_sector_weight=35.0,
            risk_free_rate=0.016,
        )
        res = opt.optimize(
            objective="MAX_SHARPE",
            prices=[2405.0, 4150.0],
            adv_20_shares=[23_407_574.0, 7_425_692.0],
            portfolio_capital=10_000_000.0,
        )
        rows = {row["symbol"]: row for row in res.weight_table}
        for sym in ("2330", "2454"):
            assert rows[sym]["slippage_impact_status"] == "success"
            assert rows[sym]["slippage_impact_bps"] > 0

    def test_futures_tax_is_not_hardcoded_in_odd_lot(self):
        import core.odd_lot_arbitrage as odd

        source = inspect.getsource(odd)
        assert "0.00002" not in source
        assert "INDEX_FUTURES_TAX_RATE" in source
