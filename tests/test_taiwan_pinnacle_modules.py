# -*- coding: utf-8 -*-
"""
tests/test_taiwan_pinnacle_modules.py
Taiwan Market Pinnacle Microstructure & Institutional Quantitative Suite Tests
Invariants Enforced: Asset Conservation, Zero-Leakage, Friction Realism, Regulatory Ground-Truth
"""

import math
import numpy as np
import pytest
from datetime import date

from core.market_microstructure_engine import (
    TWSEMarketSnapshot,
    TWSEOrderBookMetrics,
    TWSEIcebergAndSpoofDetector,
    TWSEOpeningAuctionFilter,
)
from core.disposal_stock_engine import (
    DisposalStockEngine,
    DisposalWarningStateMachine,
    DisposalUnfreezeDynamics,
)
from core.tw_mandatory_recall_engine import (
    TaiwanMandatoryRecallEngine,
    add_trading_days,
)
from core.odd_lot_arbitrage import OddLotArbitrageEngine


class TestTWSEMicrostructureModels:
    """TWSE 前沿委託簿微觀結構與集合競價模型測試"""

    def test_multi_level_ofi_and_integrated_ofi(self):
        metrics = TWSEOrderBookMetrics(adv_shares=500_000, lambda_decay=0.55)

        # Snapshot 1
        snap1 = TWSEMarketSnapshot(
            timestamp_ms=1000,
            symbol="2330",
            bid_prices=np.array([1000.0, 999.0, 998.0, 997.0, 996.0]),
            bid_volumes=np.array([100.0, 80.0, 60.0, 40.0, 20.0]),
            ask_prices=np.array([1005.0, 1006.0, 1007.0, 1008.0, 1009.0]),
            ask_volumes=np.array([50.0, 70.0, 90.0, 110.0, 130.0]),
            last_trade_price=1000.0,
            last_trade_volume=10.0,
            trade_flag=0,
        )
        ofi_0, i_ofi_0 = metrics.calculate_multi_level_ofi(snap1)
        assert ofi_0 == 0.0
        assert i_ofi_0 == 0.0

        # Snapshot 2: 買一價量提升，賣一撤單 (強烈正向訂單流)
        snap2 = TWSEMarketSnapshot(
            timestamp_ms=1100,
            symbol="2330",
            bid_prices=np.array([1000.0, 999.0, 998.0, 997.0, 996.0]),
            bid_volumes=np.array([150.0, 80.0, 60.0, 40.0, 20.0]),  # +50
            ask_prices=np.array([1005.0, 1006.0, 1007.0, 1008.0, 1009.0]),
            ask_volumes=np.array([30.0, 70.0, 90.0, 110.0, 130.0]),   # -20
            last_trade_price=1005.0,
            last_trade_volume=25.0,
            trade_flag=1,  # 主動買單吃 Ask
        )
        ofi_1, i_ofi_1 = metrics.calculate_multi_level_ofi(snap2)
        assert ofi_1 > 0.0
        assert i_ofi_1 >= ofi_1 + 25.0

    def test_stoikov_micro_price_bounded_in_spread(self):
        metrics = TWSEOrderBookMetrics(adv_shares=1_000_000)
        snap = TWSEMarketSnapshot(
            timestamp_ms=2000,
            symbol="2330",
            bid_prices=np.array([1000.0, 999.0, 998.0, 997.0, 996.0]),
            bid_volumes=np.array([500.0, 200.0, 100.0, 50.0, 20.0]),  # 買方沉重
            ask_prices=np.array([1005.0, 1006.0, 1007.0, 1008.0, 1009.0]),
            ask_volumes=np.array([10.0, 20.0, 30.0, 40.0, 50.0]),     # 賣方稀薄
            last_trade_price=1000.0,
            last_trade_volume=5.0,
            trade_flag=0,
        )
        micro_price = metrics.calculate_stoikov_micro_price(snap)
        mid = (1000.0 + 1005.0) / 2.0
        # 買方大量掛單，micro_price 應向上偏向 Ask (大於 mid)，且不可超過 Ask1 (1005.0)
        assert micro_price > mid
        assert 1000.0 <= micro_price <= 1005.0

    def test_vpin_bucket_conservation(self):
        # 50 桶，每日 ADV = 50,000 -> 桶大小 = 1,000
        metrics = TWSEOrderBookMetrics(adv_shares=50_000)
        assert metrics.bucket_size == 1000.0

        # 注入 30 桶滿額成交量
        vpin_val = None
        for i in range(35):
            # 每輪注入 1,000 股 (700 買, 300 賣)
            metrics.update_vpin(trade_price=100.0, trade_volume=700.0, trade_flag=1)
            vpin_val = metrics.update_vpin(trade_price=100.0, trade_volume=300.0, trade_flag=-1)

        assert vpin_val is not None
        assert 0.0 <= vpin_val <= 1.0
        # 期望失衡度約 (700 - 300) / 1000 = 0.40
        assert math.isclose(vpin_val, 0.40, abs_tol=0.05)

    def test_iceberg_replenishment_detection(self):
        detector = TWSEIcebergAndSpoofDetector(min_peak_size=20.0)

        prev = TWSEMarketSnapshot(
            timestamp_ms=5000,
            symbol="2317",
            bid_prices=np.array([200.0, 199.5, 199.0, 198.5, 198.0]),
            bid_volumes=np.array([50.0, 30.0, 20.0, 10.0, 5.0]),
            ask_prices=np.array([200.5, 201.0, 201.5, 202.0, 202.5]),
            ask_volumes=np.array([20.0, 30.0, 40.0, 50.0, 60.0]),
            last_trade_price=200.0,
            last_trade_volume=0.0,
            trade_flag=0,
        )

        # 發生 40 張主動賣出敲 Bid1，預期剩 10 張，但即時回補至 50 張
        curr = TWSEMarketSnapshot(
            timestamp_ms=5015,
            symbol="2317",
            bid_prices=np.array([200.0, 199.5, 199.0, 198.5, 198.0]),
            bid_volumes=np.array([50.0, 30.0, 20.0, 10.0, 5.0]),  # 瞬間回填
            ask_prices=np.array([200.5, 201.0, 201.5, 202.0, 202.5]),
            ask_volumes=np.array([20.0, 30.0, 40.0, 50.0, 60.0]),
            last_trade_price=200.0,
            last_trade_volume=40.0,
            trade_flag=-1,  # 敲買一
        )

        hidden_vol = detector.inspect_iceberg_replenishment(prev, curr)
        assert hidden_vol == 40.0
        assert detector.hidden_volume_tracker[200.0] == 40.0

    def test_opening_auction_scenario_does_not_impute_cancellation_intent(self):
        auction_filter = TWSEOpeningAuctionFilter(stock_beta=1.2, prev_close=100.0)

        # A model can exclude an outlying indicative price without inferring intent.
        outlier = auction_filter.estimate_fair_opening_price(
            txf_current_return=0.002,       # TXF 僅漲 0.2%
            adr_overnight_return=0.001,     # ADR 漲 0.1%
            simulated_match_price=109.0,    # Indicative move of 9%
            simulated_cancel_ratio_last_min=0.25
        )
        assert outlier["is_fake_pump_detected"] is None
        assert outlier["indicative_price_excluded"] is True
        assert len(outlier["reasons"]) == 2
        assert outlier["estimated_fair_open"] == outlier["macro_fair_anchor"]
        assert outlier["estimated_fair_open"] < 103.0

        # 案例 2：台指期大漲 4%，試撮 105 元 -> 合理正常開盤
        res_valid = auction_filter.estimate_fair_opening_price(
            txf_current_return=0.035,
            adr_overnight_return=0.02,
            simulated_match_price=105.0,
            simulated_cancel_ratio_last_min=0.05
        )
        assert res_valid["is_fake_pump_detected"] is None
        assert res_valid["indicative_price_excluded"] is False
        assert res_valid["estimated_fair_open"] == pytest.approx(104.93)

    def test_volatility_interruption_guard_3_5_pct(self):
        auction_filter = TWSEOpeningAuctionFilter(stock_beta=1.0, prev_close=100.0)

        # 波動 4.0% (超過 3.5%) -> 觸發暫緩收盤 2 分鐘 (順延至 13:33)
        res_closing = auction_filter.detect_volatility_interruption(
            current_simulated_price=104.0,
            previous_simulated_price=100.0,
            is_closing_window=True
        )
        assert res_closing["triggered"] is True
        assert res_closing["delay_minutes"] == 2
        assert res_closing["scheduled_exec_time"] == "13:33:00"

        # 波動 1.5% -> 常態不觸發
        res_normal = auction_filter.detect_volatility_interruption(
            current_simulated_price=101.5,
            previous_simulated_price=100.0,
            is_closing_window=True
        )
        assert res_normal["triggered"] is False
        assert res_normal["scheduled_exec_time"] == "13:30:00"


class TestDisposalStockPinnacle:
    """處置股票狀態機與出關動能測試"""

    def test_attention_conditions_evaluation(self):
        prices = [100.0, 102.0, 105.0, 110.0, 118.0, 126.0, 135.0]  # 6日漲 35%
        volumes = [10_000_000] * 7
        total_shares = 50_000_000  # 單日週轉率 20%

        res = DisposalWarningStateMachine.evaluate_attention_conditions(
            price_series=prices,
            volume_series=volumes,
            total_shares_outstanding=total_shares,
            benchmark_6d_return=0.02
        )
        assert res["is_attention_triggered"] is True
        assert res["attention_score"] > 0.5
        assert any("6日累積漲幅" in r for r in res["attention_reasons"])
        assert any("週轉率過高" in r for r in res["attention_reasons"])

    def test_disposal_escalation_triggers(self):
        # A count threshold cannot establish the actual auction terms.
        esc1 = DisposalWarningStateMachine.evaluate_disposal_escalation_risk(
            consecutive_warning_days=5,
            warning_days_in_last_10=5,
            warning_days_in_last_30=5,
            current_disposal_level=0
        )
        assert esc1["is_escalation_likely"] is True
        assert esc1["predicted_next_level"] == 1
        assert esc1["status"] == "SCENARIO"
        assert esc1["matching_cycle_minutes"] is esc1["pre_collection_requirement"] is None
        assert esc1["disposal_probability_pct"] is None

        # The next level remains a scenario until the exchange posts a notice.
        esc2 = DisposalWarningStateMachine.evaluate_disposal_escalation_risk(
            consecutive_warning_days=5,
            warning_days_in_last_10=6,
            warning_days_in_last_30=12,
            current_disposal_level=1
        )
        assert esc2["predicted_next_level"] == 2
        assert esc2["status"] == "SCENARIO"
        assert esc2["matching_cycle_minutes"] is esc2["pre_collection_requirement"] is None
        assert esc2["disposal_probability_pct"] is None

    def test_unfreeze_dump_index(self):
        # 模擬開盤 30 分鐘大舉出貨：賣壓 80%，VWAP 接近當日最低
        vols = [1000.0, 2000.0, 1500.0]
        pxs = [105.0, 102.0, 100.0]
        dirs = [-1, -1, -1]  # 全數為主動敲賣出
        high_30m = 106.0
        low_30m = 99.0
        vwap_30m = 101.5

        res = DisposalUnfreezeDynamics.calculate_dump_index(
            trade_volumes=vols,
            trade_prices=pxs,
            tick_directions=dirs,
            high_30m=high_30m,
            low_30m=low_30m,
            vwap_30m=vwap_30m
        )
        assert res["dump_index"] >= 0.60
        assert res["regime"] == "HIGH_VOLUME_DUMP"


class TestTaiwanMandatoryRecallEngine:
    """公開發行公司常會及除權息的信用融券情境。"""

    def test_agm_recall_schedule_derivation(self):
        # 股東常會 2026-06-15
        sched = TaiwanMandatoryRecallEngine.derive_agm_recall_schedule("2026-06-15")
        # 公司法第165條，自開會日起算（含當日）60 日。
        assert sched["book_closure_start_date"] == "2026-04-17"
        # 停止過戶前 6 個營業日：2026-04-09
        assert sched["last_recall_date"] == "2026-04-09"
        # 操作辦法第76條，自第六個營業日起停券四日。
        assert sched["halt_short_selling_date"] == "2026-04-09"
        assert sched["halt_short_selling_end_date"] == "2026-04-14"

    def test_ex_dividend_recall_schedule(self):
        sched = TaiwanMandatoryRecallEngine.derive_ex_dividend_recall_schedule("2026-07-20")
        assert sched["book_closure_start_date"] == "2026-07-20"
        # 2026-07-20 為週一，往前推 6 個營業日
        # 第六個原訂營業日 7/10 因颱風全市場休市。停券期間不變，回補順延。
        assert sched["halt_short_selling_date"] == "2026-07-10"
        assert sched["halt_short_selling_end_date"] == "2026-07-15"
        assert sched["last_recall_date"] == "2026-07-13"

    def test_true_squeeze_index_calculation(self):
        # 距離回補僅剩 2 營業日，融券餘額高達 50,000 張 (日均量 10,000 張) -> 5 天成交量
        res = TaiwanMandatoryRecallEngine.calculate_true_squeeze_index(
            symbol="2603",
            margin_short_balance_shares=50_000_000,
            sbl_short_balance_shares=30_000_000,
            free_float_shares=500_000_000,
            adv_20d_shares=10_000_000,
            last_recall_date_str="2026-04-10",
            as_of_date_str="2026-04-08"
        )
        assert res["days_to_cover_trading_days"] == 2
        assert res["margin_short_coverage_days"] == 5.0
        assert res["hypothetical_daily_adv_pct"] == 250.0
        assert res["squeeze_regime"] is None
        assert res["true_squeeze_index"] is None


class TestOddLotArbitragePinnacle:
    """盤中零股 5 秒撮合與 SSF 對沖測試"""

    def test_5s_matching_cycle_and_inventory_guard(self):
        engine = OddLotArbitrageEngine()
        # 查詢價差
        res = engine.calculate_arbitrage_spread("2330", lot_price=1000.0, odd_price=1010.0, shares=1000)
        assert res["matching_cycle"] == "5_SECOND_CALL_AUCTION"
        assert res["inventory_required"] is True
        assert res["day_trading_eligible"] is False

    def test_ssf_hedged_arbitrage_efficiency(self):
        engine = OddLotArbitrageEngine(broker_discount=0.25)
        # 零股 990 元 vs 個股期貨 1000 元 (折價 10 元，一口 = 2000 股)
        res = engine.evaluate_ssf_hedged_arbitrage(
            symbol="2330",
            odd_price=990.0,
            ssf_price=1000.0,
            inventory_shares=2000,
            contracts=1
        )
        assert res["is_profitable"] is True
        assert res["signal"] == "BUY_ODD_SHORT_SSF"
        # 毛利 (1000-990)*2000 = 20,000。零股折價策略最終必須在現貨市場賣出解鎖部位，
        #   故摩擦含：零股買進手續費 ~705 + 現貨平倉手續費 ~713 + 現貨平倉證交稅
        #   0.3% = 6,000 + 期交稅 80 (開/平 2 腿) + 期貨手續費 30 = ~7,528；
        #   淨利 ~12,472。舊門檻 18,000 是不含現貨平倉稅的算法，與 core/odd_lot_arbitrage.py
        #   現行摩擦模型 (含 fee_spot_unwind + tax_spot) 不符。
        assert res["net_profit_twd"] > 12_000.0
