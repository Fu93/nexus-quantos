# -*- coding: utf-8 -*-
"""
core/module_manifest.py
========================================================================================
Nexus QuantOS — 全模組生命週期清冊與職責矩陣 (Module Manifest & Tier Taxonomy)
========================================================================================
職責：
  將核心量化模組（含 core/oms/ 子模組）依照執行時機與職責分層，
  杜絕「假死碼」與「靜默孤兒」，並作為 CI 自動化架構迴歸測試的單一事實來源 (SSOT)。

四大時態層級 (Tiers)：
  1. Tier 1: LIVE_ORCHESTRATOR
     六維情報總線、中央作戰大腦、機構級執行管線及 22 個底層情報引擎。
     在每一次 Omni 閉環作戰 (run_cycle) 中必須被真實調用。
  2. Tier 2: LIVE_EXECUTION_AND_RISK
     OMS 撮合、動態風控閘門、Barra 多因子風險模型、凸優化配置及事後 TCA。
  3. Tier 3: LIVE_DATA_AND_INFRA
     實時行情路由、交易日曆、湖倉存儲、事件匯流排、無偏快取與健康追蹤器。
  4. Tier 4: SHADOW_AND_AUXILIARY
     特種戰術雷達（可轉債套利、配對交易、高頻微秒盤口、夜盤連動）及終端專屬服務模組。
========================================================================================
"""

from typing import Dict, List, Set, Any
from enum import Enum


class ModuleTier(str, Enum):
    LIVE_ORCHESTRATOR = "tier1_live_orchestrator"
    LIVE_EXECUTION_AND_RISK = "tier2_live_execution_risk"
    LIVE_DATA_AND_INFRA = "tier3_live_data_infra"
    SHADOW_AND_AUXILIARY = "tier4_shadow_auxiliary"


MODULE_TIER_MAPPING: Dict[ModuleTier, List[str]] = {
    # -------------------------------------------------------------------------
    # Tier 1: 六維情報與閉環指揮中樞
    # -------------------------------------------------------------------------
    ModuleTier.LIVE_ORCHESTRATOR: [
        "omni_master_orchestrator",
        "omni_feature_bus",
        "omni_intelligence_brain",
        "alpha_to_execution_pipeline",
        "engine_health",
        # 總線直接掛載之 22 個底層量化情報引擎
        "data_router",
        "disposal_stock_engine",
        "broker_chip",
        "tdcc_shareholder_engine",
        "geo_branch_engine",
        "whale_syndicate_engine",
        "broker_win_rate_engine",
        "margin_chip_engine",
        "cb_arbitrage_engine",
        "tw_etf_rebalance_engine",
        "taifex_macro_engine",
        "revenue_engine",
        "wyckoff_fsm",
        "macd_strategy_engine",
        "pattern_facade",
        "anchored_vwap_engine",
        "volume_cost_anchor",
        "analyst_consensus_engine",
        "sector_engine",
        "twse_industries",
        "corporate_event_calendar",
        "darkhorse_engine",
        "valuation"
    ],

    # -------------------------------------------------------------------------
    # Tier 2: 組合優化、硬風控與執行拆單
    # -------------------------------------------------------------------------
    ModuleTier.LIVE_EXECUTION_AND_RISK: [
        # core/oms 子模組
        "oms.policy",
        "oms.risk_gate",
        "oms.router",
        "oms.paper_ledger",
        "oms.settlements",
        "oms.algo_executor",
        "oms.order",
        "oms.state_machine",
        "oms.capital_allocator",
        "oms.defense_listener",
        "oms.crypto_broker",
        "oms.event_log",
        # core 根模組
        "optimal_execution_trajectory",
        "post_trade_tca_engine",
        "execution_cost_engine",
        "limit_fill_engine",
        "circuit_breaker",
        "barra_risk_model",
        "return_risk",
        "portfolio_optimizer",
        "hrp_optimizer",
        "market_spec",
        "regime_sizing_engine",
        "regulatory_guardrail",
        "deflated_sharpe",
        "anti_overfitting",
        "tail_risk_allocator",
        "risk_budget",
        "risk_control",
        "concentration_guard",
        "factor_orthogonalization",
        "factor_risk_model",
        "institutional_cost_engine",
        "institutional_friction_engine"
    ],

    # -------------------------------------------------------------------------
    # Tier 3: 行情基礎設施、日曆與數據湖倉
    # -------------------------------------------------------------------------
    ModuleTier.LIVE_DATA_AND_INFRA: [
        "module_manifest",
        "data_loader",
        "data_provider",
        "portfolio_history",
        "frozen_prices",
        "portfolio_review",
        "risk_inputs",
        "market_beta",
        "db_helper",
        "logger",
        "config",
        "paths",
        "market_time",
        "trading_calendar",
        "trading_constants",
        "trading_friction",
        "dividend_calendar",
        "market_data_sync",
        "daily_data_chain",
        "fundamental_coverage",
        "mops_fundamentals",
        "quarterly_quality",
        "quarterly_storage",
        "revenue_archive",
        "sector_sessions",
        "revenue_history",
        "margin_history",
        "recall_notices",
        "institutional_flows",
        "exchange_quotes",
        "taiwan_board",
        "taiwan_branch_archive",
        "taiwan_branch_supplement",
        "taiwan_branches",
        "taiwan_coverage",
        "taiwan_history",
        "taiwan_sales",
        "taiwan_statements",
        "taiwan_stream",
        "taiwan_tape",
        "stock_history",
        "taiex_gap",
        "taiex_history",
        "fundamentals_backfill",
        "lakehouse_manager",
        "partitioned_lakehouse",
        "tick_lakehouse",
        "tick_mesh",
        "shared_memory_ring_buffer",
        "ring_buffer",
        "forming_bar_fix",
        "board_registry",
        "securities_master",
        "market_breadth_engine",
        "causal_detector",
        "base_strategy_fsm",
        "master_patterns",
        "indicators",
        "channel_squeeze",
        "staged_entry",
        "market_pe_calculator",
        "runtime_guard"
    ],

    # -------------------------------------------------------------------------
    # Tier 4: 特種戰術雷達、終端服務與待整合外圍
    # -------------------------------------------------------------------------
    ModuleTier.SHADOW_AND_AUXILIARY: [
        "source_health",
        "product_readiness",
        "pure_factors_engine",
        "taiwan_structural_factors",
        "macro_hedging_engine",
        "macro_params",
        "backtest_score_validator",
        "empirical_tracker",
        "prediction_settlement",
        "chart_data_service",
        "chart_engine",
        "chart_observations",
        "hedge_engine",
        "cross_asset_orchestrator",
        "cross_market_arbitrage_engine",
        "cb_arbitrage_advanced",
        "convertible_bond_engine",
        "convertible_quotes",
        "derivatives_engine",
        "etf_basket_arbitrage",
        "event_pipeline",
        "fdc3_desktop_bus",
        "footprint_engine",
        "funding_rate_term_structure",
        "liquidity_heatmap_engine",
        "macro_arbitrage",
        "macro_cross_asset",
        "macro_data_fetcher",
        "market_microstructure_engine",
        "market_streamer",
        "mbo_orderbook_engine",
        "microstructure_factors",
        "model_cache",
        "night_session_arbitrage",
        "novice_formatter",
        "odd_lot_arbitrage",
        "option_chain",
        "options_greeks_engine",
        "order_flow_engine",
        "order_flow_toxicity_engine",
        "pairs_arbitrage_engine",
        "pit_engine",
        "portfolio_attribution",
        "replay_attribution",
        "technical_replay",
        "position_advice",
        "position_lifecycle_engine",
        "pre_market_engine",
        "quote_observations",
        "realtime_orderbook_engine",
        "realtime_twse",
        "sanity_arbitration",
        "shioaji_connection_pool",
        "signals",
        "signal_lifecycle",
        "streaming_ipc_gateway",
        "svi_volatility_surface",
        "taifex_fetcher",
        "taifex_futures",
        "taifex_public",
        "taifex_options_sync",
        "taifex_weekly_options_engine",
        "task_progress",
        "tick_lakehouse_worker",
        "twse_tmp_parser",
        "tw_mandatory_recall_engine",
        "unified_engine",
        "decision_policy",
        "card_publication",
        "scan_review",
        "scan_inputs",
        "atomic_storage",
        "valuation_calibration",
        "valuation_tracker",
        "whales_screener",
        "broker_shioaji",
        "funnel_screener",
        "short_picks",
        "alert_dispatcher",
        "broker_branch_pipeline",
        "dividend",
        "technical_engine"
    ]
}


def get_all_manifest_modules() -> Set[str]:
    """獲取清冊內所有模組集合"""
    res = set()
    for mods in MODULE_TIER_MAPPING.values():
        res.update(mods)
    return res


def get_tier_modules(tier: ModuleTier) -> List[str]:
    """獲取指定層級之模組清單"""
    return list(MODULE_TIER_MAPPING.get(tier, []))


def verify_manifest_integrity(core_dir: str) -> Dict[str, Any]:
    """檢驗清冊完整性：確認 core/ 及 core/oms/ 下所有 .py 檔皆已被分類，且無重複登記"""
    import os
    core_files = {
        f[:-3] for f in os.listdir(core_dir)
        if f.endswith(".py") and f != "__init__.py"
    }
    oms_dir = os.path.join(core_dir, "oms")
    if os.path.exists(oms_dir):
        oms_files = {
            f"oms.{f[:-3]}" for f in os.listdir(oms_dir)
            if f.endswith(".py") and f != "__init__.py"
        }
    else:
        oms_files = set()

    all_files = core_files | oms_files
    all_manifest = get_all_manifest_modules()
    missing_in_manifest = sorted(list(all_files - all_manifest))
    extra_in_manifest = sorted(list(all_manifest - all_files))
    
    # 檢查重複登記
    seen = set()
    duplicates = set()
    for mods in MODULE_TIER_MAPPING.values():
        for m in mods:
            if m in seen:
                duplicates.add(m)
            seen.add(m)
            
    return {
        "total_source_files": len(all_files),
        "total_manifest_entries": len(seen),
        "missing_in_manifest": missing_in_manifest,
        "extra_in_manifest": extra_in_manifest,
        "duplicates": sorted(list(duplicates)),
        "is_complete": len(missing_in_manifest) == 0 and len(extra_in_manifest) == 0 and len(duplicates) == 0
    }
