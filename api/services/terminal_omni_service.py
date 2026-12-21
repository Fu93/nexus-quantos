# -*- coding: utf-8 -*-
"""
api/services/terminal_omni_service.py
========================================================================================
Nexus QuantOS — 終端全維情報大腦與閉環作戰服務層 (Terminal Omni Intelligence Service)
========================================================================================
為 FastAPI 終端路由提供最新的全模組六維情報雷達數據、動態體制權重、Barra 風險暴露及
Almgren-Chriss 拆單執行日誌。
========================================================================================
"""

import os
import json
from pathlib import Path
from typing import Dict, Any, List, Optional

BASE_DIR = str(Path(__file__).resolve().parent.parent.parent)
DATA_DIR = os.path.join(BASE_DIR, "data")
REPORTS_DIR = os.path.join(BASE_DIR, "reports")
from core.engine_health import EngineHealthTracker
from core.omni_intelligence_brain import OmniIntelligenceCIOBrain
from core.omni_feature_bus import OmniFeatureBus


class TerminalOmniService:
    """
    終端全維情報大腦業務服務
    """

    @staticmethod
    def get_latest_omni_cycle() -> Dict[str, Any]:
        """讀取最近一次全模組閉環作戰結果"""
        cycle_file = os.path.join(REPORTS_DIR, "latest_omni_cycle.json")
        if os.path.exists(cycle_file):
            try:
                with open(cycle_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {
            "status": "NO_CYCLE_RUN",
            "message": "尚未執行全模組情報閉環作戰",
            "decision_cards": []
        }

    @staticmethod
    def get_symbol_intelligence(symbol: str) -> Dict[str, Any]:
        """即時計算或查詢單一標的之六維全景情報評分與雷達數據"""
        bus = OmniFeatureBus()
        feat, px = bus.harvest_symbol_features(symbol)
        report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            symbol=symbol,
            current_price=px,
            raw_dim_data=feat
        )
        return {
            "symbol": report.symbol,
            "perfect_storm_score": round(report.perfect_storm_score, 2),
            "strategic_action": report.strategic_action,
            "target_position_pct": report.target_position_pct,
            "is_hard_veto": report.is_hard_veto_triggered,
            "veto_reasons": report.veto_reasons,
            "regime_name": report.regime_name,
            "dimension_scores": report.dimension_scores,
            "orthogonal_alphas": report.orthogonal_alphas,
            "dynamic_weights": report.dynamic_weights,
            "resonance_boosters": report.resonance_boosters,
            "key_verdicts": report.key_verdicts,
            "unavailable_dims": report.unavailable_dims,
            "imputed_dims": report.imputed_dims,
            "pit_context": report.pit_context,
            "engine_health_gate": report.engine_health_gate,
            "current_price": px,
            "engine_health": bus.health.to_dict()
        }

    @staticmethod
    def get_omni_health() -> Dict[str, Any]:
        """取得情報總線底層 18+ 個子引擎的即時健康度與完整性"""
        bus = OmniFeatureBus()
        # 探針抽樣
        bus.harvest_symbol_features("2330")
        return bus.health.to_dict()
