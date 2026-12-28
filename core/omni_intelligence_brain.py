# -*- coding: utf-8 -*-
"""
core/omni_intelligence_brain.py
========================================================================================
六維全景情報神經網絡與動態市場體制感知總裁大腦
(Hexagonal Omni-Intelligence Network & Dynamic Regime-Switching CIO Brain)
========================================================================================
統合台股量化系統全庫 14 大作戰兵種、140+ 核心模組的終極決策中樞：
1. Dim 1 (微觀秒級流動性): Multi-level OFI, Stoikov Micro-price, VPIN 毒性斷路器
2. Dim 2 (法規制度邊界): 處置股狀態機 (5分/20分盤)、出關倒貨 DI30、漲跌幅 10% 價格邊界
3. Dim 3 (分點與主力穿透): 董監事 15km 地緣分點異常、做手集團合謀網絡、常勝分點戰績庫、TDCC 千張大戶
4. Dim 4 (信用槓桿踩踏): 融資 130% 斷頭階梯、股東常會/除權息法規回補日曆、真·逼空指數
5. Dim 5 (衍生品與被動資金): 可轉債 CBAS 130元強贖點火、千億高股息 ETF 換股衝擊、週三台指選擇權 301點 SOQ/Max Pain
6. Dim 6 (基本面與波段拍賣): 月營收歷史新高 PEAD、威科夫 Phase C Spring 破底翻、因果確認 MACD 突破
7. 宏觀體制感知器 (Regime Switcher): 拉積盤、融券踩踏大軋空、處置股狂歡、系統性崩盤動態切換
8. 頂級主升浪「完美風暴打分 (Perfect Storm Score, PSS)」與硬性一票否決
========================================================================================
"""

import csv
import math
import sqlite3
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional
import numpy as np


def _num(value: Any) -> Optional[float]:
    """嚴格數值解析：None/空字串/NaN/inf 一律回 None（代表 unknown），不做中性補值。"""
    if value is None or isinstance(value, (bool, np.bool_)) or (isinstance(value, str) and not value.strip()):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _int_or_none(value: Any) -> Optional[int]:
    v = _num(value)
    return int(v) if v is not None and v.is_integer() else None


def _str_or_empty(value: Any) -> str:
    return "" if value is None else str(value).strip()


@dataclass
class OmniIntelligenceReport:
    """單一標的六維全景情報綜合報告卡"""
    symbol: str
    regime_name: str
    risk_multiplier: float
    dimension_scores: Dict[str, Optional[float]]  # 六維各自原始得分 (0.0 ~ 100.0)；資料不可用為 None
    orthogonal_alphas: Dict[str, float]         # Löwdin 對稱正交化純粹 Alpha (-1.0 ~ +1.0)
    dynamic_weights: Dict[str, float]           # 當前體制下的動態維度權重
    perfect_storm_score: float                  # 完美風暴非線性共振總分 (0.0 ~ 100.0)
    resonance_boosters: Dict[str, float]        # 觸發之共振放大乘數明細
    is_hard_veto_triggered: bool                # 是否觸發硬性一票否決
    veto_reasons: List[str]                     # 一票否決之法規/風控原因
    strategic_action: str                       # ALPHA_CONVICTION_BUY / TACTICAL_BUY / AVOID_HOLD / SQUEEZE_LONG
    target_position_pct: float                  # 建議資產配置比率 (0.0 ~ 0.20)
    carrier_recommendation: str                 # 建議最優金融載體 (SSF / ROUND_LOT / ODD_LOT)
    key_verdicts: List[str]                     # 主力意圖與盤面關鍵判詞
    tactical_operations: Dict[str, Any] = field(default_factory=dict) # 特種作戰部隊調度建議 (配對套利/宏觀對沖/最優載體)
    unavailable_dims: List[str] = field(default_factory=list)  # 因底層引擎失敗而資料不可用的維度 (不參與 PSS 加權)
    imputed_dims: List[str] = field(default_factory=list)  # Compatibility field, no imputation
    pit_context: Dict[str, Any] = field(default_factory=dict)  # as_of 截點、實際使用 K 棒數、被 PIT 排除的引擎
    engine_health_gate: Dict[str, Any] = field(default_factory=dict)  # 引擎健康度閘門與降級原因
    score_coverage: Dict[str, Any] = field(default_factory=dict)



class LowdinSymmetricOrthogonalizer:
    """數值穩定性防護之 Löwdin 對稱正交化引擎"""

    @staticmethod
    def orthogonalize(features: np.ndarray, epsilon_floor: float = 1e-4) -> np.ndarray:
        """
        輸入: (N, K) 標準化特徵矩陣
        回傳: (N, K) 嚴格互相正交、方差守恆之特徵矩陣
        """
        N, K = features.shape
        if N < K or K <= 1:
            return features.copy()

        # 1. 均值中心化與單位方差標準化
        std = np.std(features, axis=0)
        std = np.where(std < 1e-8, 1.0, std)
        Z = (features - np.mean(features, axis=0)) / std

        # 2. 計算特徵相關矩陣 C
        C = np.dot(Z.T, Z) / float(N)
        C = 0.5 * (C + C.T)  # 強制對稱

        # 3. 特徵值分解與下限截斷
        vals, vecs = np.linalg.eigh(C)
        vals_clamped = np.maximum(vals, epsilon_floor)

        # 4. 逆平方根矩陣 C^(-1/2) = V * diag(1/sqrt(lambda)) * V^T
        inv_sqrt = vecs @ np.diag(1.0 / np.sqrt(vals_clamped)) @ vecs.T
        inv_sqrt = 0.5 * (inv_sqrt + inv_sqrt.T)

        Z_ortho = Z @ inv_sqrt
        # 5. 重新標準化至單位方差
        ortho_std = np.std(Z_ortho, axis=0)
        ortho_std = np.where(ortho_std < 1e-8, 1.0, ortho_std)
        return (Z_ortho - np.mean(Z_ortho, axis=0)) / ortho_std


class OmniIntelligenceCIOBrain:
    """
    對沖基金總裁級六維全景情報神經中樞
    """

    # 六大維度標準命名與基礎權重 (常態基準)
    DIMENSION_KEYS = [
        "dim1_micro_liquidity",      # 微觀秒級流動性
        "dim2_regulatory_boundary",  # 法規制度邊界
        "dim3_whale_forensics",      # 分點與主力穿透
        "dim4_credit_margin_squeeze",# 信用槓桿踩踏
        "dim5_derivatives_etf_flow", # 衍生品與被動資金
        "dim6_fundamental_auction"   # 基本面與波段拍賣
    ]

    # 維度 -> (對應底層引擎, 容許失敗比例上限)。失敗比例 > 上限即視為該維度「資料不可用」。
    # 單引擎維度與 Dim1 (價量+微觀) 上限為 0.0: 任何失敗即不可用，避免把「引擎壞了」誤當成「無事件=中性 50」。
    DIM_ENGINE_MAP = {
        "dim1_micro_liquidity": (["data_router_ohlcv", "micro_liquidity_engine"], 0.0),
        "dim2_regulatory_boundary": (["disposal_stock_engine"], 0.0),
        "dim3_whale_forensics": ([
            "broker_chip_engine", "tdcc_shareholder_engine", "geo_branch_engine",
            "whale_syndicate_engine", "broker_win_rate_engine"], 0.5),
        "dim4_credit_margin_squeeze": (["margin_chip_engine"], 0.0),
        "dim5_derivatives_etf_flow": ([
            "cb_arbitrage_engine", "tw_etf_rebalance_engine", "taifex_macro_engine"], 0.5),
        # Sector is a descriptive label only. Excluding it cannot erase price signals.
        "dim6_fundamental_auction": ([
            "revenue_engine", "wyckoff_fsm", "macd_strategy_engine", "pattern_facade",
            "anchored_vwap_engine", "volume_cost_anchor", "analyst_consensus_engine",
            "corporate_event_calendar", "darkhorse_engine", "valuation_engine"], 0.5),
    }
    # 可用維度少於此數 → 整體 DATA_UNAVAILABLE，禁止產生交易決策
    MIN_AVAILABLE_DIMS = 4
    # Do not let a failed producer contribute via another key or a multiplier.
    _INPUTS_BY_ENGINE = {
        "micro_liquidity_engine": ("ofi_normalized", "vpin_toxicity", "vpin_flow_direction",
                                    "is_toxic_sell_hazard", "is_toxic_buy_momentum"),
        "disposal_stock_engine": ("disposition_tier", "is_disposed", "disposal_days_remaining"),
        "disposal_unfreeze_30m": ("unfreeze_dump_index",),
        "geo_branch_engine": ("is_geo_accumulating",),
        "whale_syndicate_engine": ("syndicate_score", "is_syndicate_pumping"),
        "tdcc_shareholder_engine": ("tdcc_whale_change_pct", "whale_pct_weekly_change"),
        "broker_win_rate_engine": ("top_broker_win_rate", "has_contrarian_trap"),
        "margin_chip_engine": ("mmr_status", "true_squeeze_index", "mandatory_recall_days"),
        "cb_arbitrage_engine": ("cb_near_130_target", "cb_near_130"),
        "tw_etf_rebalance_engine": ("etf_passive_flow_days",),
        "taifex_macro_engine": ("foreign_tx_net_oi", "macro_bias"),
        "revenue_engine": ("revenue_mom_yoy_high",),
        "wyckoff_fsm": ("wyckoff_spring",),
        "macd_strategy_engine": ("macd_golden_cross",),
        "pattern_facade": ("pattern_name", "pattern_quality", "pattern_confirmed", "ttm_squeeze_fired"),
        "anchored_vwap_engine": ("avwap_breakout",),
        "volume_cost_anchor": ("volume_anchor_hold",),
        "analyst_consensus_engine": ("analyst_surprise", "analyst_upside_pct"),
        "corporate_event_calendar": ("event_status",),
        "darkhorse_engine": ("darkhorse_tier",),
        "valuation_engine": ("pe_band_position", "dividend_yield"),
        "sector_engine": ("theme_name", "peer_code"),
    }

    @classmethod
    def _observations(cls, raw: dict) -> dict:
        data = {k: bool(v) if isinstance(v, np.bool_) else v for k, v in raw.items()}
        for key, low, high in (
            ("pattern_quality", 0, 100), ("syndicate_score", 0, 100),
            ("top_broker_win_rate", 0, 100), ("tdcc_whale_change_pct", -100, 100),
            ("whale_pct_weekly_change", -100, 100), ("dividend_yield", 0, 100),
            ("pe_band_position", 0, 100), ("true_squeeze_index", 0, 100),
        ):
            value = _num(data.get(key))
            if value is not None and not low <= value <= high:
                data[key] = None
        failed = set(raw.get("_failed_engines") or ()) | set(raw.get("_pit_excluded_engines") or ())
        for dim in cls.resolve_unavailable_dims(raw):
            failed.update(cls.DIM_ENGINE_MAP[dim][0])
        for engine in failed:
            for name in cls._INPUTS_BY_ENGINE.get(engine, ()):
                data[name] = None
        return data

    @classmethod
    def resolve_unavailable_dims(cls, data: Dict[str, Any]) -> List[str]:
        """依 OmniFeatureBus 回報的 _failed_engines 判定資料不可用的維度。"""
        if data.get("_data_unavailable"):
            return list(cls.DIMENSION_KEYS)
        # PIT 排除的 latest-only 引擎與真正失敗的引擎，都必須讓依賴維度不可用。
        failed = set(data.get("_failed_engines") or []) | set(data.get("_pit_excluded_engines") or [])
        if not failed:
            return []
        out: List[str] = []
        for dim, (engines, max_fail_ratio) in cls.DIM_ENGINE_MAP.items():
            n_failed = sum(1 for e in engines if e in failed)
            if engines and (n_failed / len(engines)) > max_fail_ratio:
                out.append(dim)
        return out

    BASE_WEIGHTS = {
        "dim1_micro_liquidity": 0.15,
        "dim2_regulatory_boundary": 0.10,
        "dim3_whale_forensics": 0.25,
        "dim4_credit_margin_squeeze": 0.10,
        "dim5_derivatives_etf_flow": 0.15,
        "dim6_fundamental_auction": 0.25
    }

    # 五大極端市場體制權重映射
    REGIME_WEIGHT_MAP = {
        "RANGE_CHOP": {
            "dim1_micro_liquidity": 0.15, "dim2_regulatory_boundary": 0.10,
            "dim3_whale_forensics": 0.25, "dim4_credit_margin_squeeze": 0.10,
            "dim5_derivatives_etf_flow": 0.15, "dim6_fundamental_auction": 0.25,
            "risk_multiplier": 0.66
        },
        "TSMC_CAMOUFLAGE": {  # 拉積盤
            "dim1_micro_liquidity": 0.25, "dim2_regulatory_boundary": 0.10,
            "dim3_whale_forensics": 0.30, "dim4_credit_margin_squeeze": 0.10,
            "dim5_derivatives_etf_flow": 0.15, "dim6_fundamental_auction": 0.10,
            "risk_multiplier": 0.50
        },
        "SHORT_SQUEEZE_PANIC": {  # 融券踩踏大軋空
            "dim1_micro_liquidity": 0.10, "dim2_regulatory_boundary": 0.35,
            "dim3_whale_forensics": 0.15, "dim4_credit_margin_squeeze": 0.30,
            "dim5_derivatives_etf_flow": 0.05, "dim6_fundamental_auction": 0.05,
            "risk_multiplier": 0.85
        },
        "DISPOSAL_FRENZY": {  # 處置股狂歡
            "dim1_micro_liquidity": 0.30, "dim2_regulatory_boundary": 0.25,
            "dim3_whale_forensics": 0.20, "dim4_credit_margin_squeeze": 0.05,
            "dim5_derivatives_etf_flow": 0.05, "dim6_fundamental_auction": 0.15,
            "risk_multiplier": 0.50
        },
        "SYSTEMIC_MELTDOWN": {  # 系統性崩盤
            "dim1_micro_liquidity": 0.15, "dim2_regulatory_boundary": 0.05,
            "dim3_whale_forensics": 0.05, "dim4_credit_margin_squeeze": 0.45,
            "dim5_derivatives_etf_flow": 0.20, "dim6_fundamental_auction": 0.10,
            "risk_multiplier": 0.00  # 熔斷歸零
        },
        "BULL_EXPANSION": {  # 牛市多頭擴張
            "dim1_micro_liquidity": 0.10, "dim2_regulatory_boundary": 0.05,
            "dim3_whale_forensics": 0.20, "dim4_credit_margin_squeeze": 0.15,
            "dim5_derivatives_etf_flow": 0.25, "dim6_fundamental_auction": 0.25,
            "risk_multiplier": 1.00
        }
    }

    @classmethod
    def _load_observable_regime_inputs(cls, as_of_date: Optional[str] = None) -> Dict[str, Any]:
        """Join breadth and the index on one completed session in this workspace."""
        from core.data_router import _expected_latest_tw_bar_day
        from core.market_breadth_engine import get_latest_market_breadth
        from core.market_time import parse_as_of_date
        from core.paths import DATA_DIR, PRICE_CACHE_DIR
        from core.trading_calendar import current_session_day, has_calendar_coverage, previous_trading_day

        out = {
            "taiex_change_pct": None, "adr_breadth_pct": None,
            "tsmc_change_pct": None, "market_margin_maintenance_ratio": None,
            "as_of": None, "taiex_as_of": None, "sources": {},
        }
        try:
            completed = _expected_latest_tw_bar_day()
            requested = parse_as_of_date(as_of_date) if as_of_date is not None else completed
            if not has_calendar_coverage(requested):
                return out
            day = current_session_day(requested)
            if day > completed:
                return out
            previous = previous_trading_day(day)
            if not (has_calendar_coverage(day) and has_calendar_coverage(previous)):
                return out
            session = day.isoformat()
            mb = get_latest_market_breadth(db_path=str(DATA_DIR / "institutional.db"), target_date=session)
            if not isinstance(mb, dict) or mb.get("date") != session:
                return out
            ratio = _num(mb.get("adr_pct"))
            if ratio is None or not 0 <= ratio <= 100:
                return out
            if "total_advance" in mb or "total_decline" in mb:
                up, down = _int_or_none(mb.get("total_advance")), _int_or_none(mb.get("total_decline"))
                if up is None or down is None or min(up, down) < 0 or up + down == 0:
                    return out
                if abs(ratio - 100 * up / (up + down)) > 0.00501:
                    return out
            out.update(as_of=session, adr_breadth_pct=ratio)
            out["sources"]["adr_breadth_pct"] = "market_breadth_daily"
            change = _num(mb.get("tsmc_change_pct"))
            if change is not None and change > -100:
                out["tsmc_change_pct"] = change
                out["sources"]["tsmc_change_pct"] = "market_breadth_daily"
        except (OSError, ValueError, TypeError, ArithmeticError, sqlite3.Error):
            return out

        # Both consecutive closing prices must be present. No carry-forward,
        # no taking the last two usable rows across a missing session.
        try:
            closes = {}
            with (PRICE_CACHE_DIR / "TAIEX.csv").open(encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    key = row.get("date")
                    if key not in (previous.isoformat(), session):
                        continue
                    close = _num(row.get("close"))
                    if (close is None or close <= 0 or key in closes
                            or (key == previous.isoformat() and session in closes)):
                        return out
                    closes[key] = close
            if len(closes) == 2:
                change = _num((closes[session] / closes[previous.isoformat()] - 1) * 100)
                if change is not None:
                    out["taiex_change_pct"] = change
                    out["taiex_as_of"] = session
                    out["sources"]["taiex_change_pct"] = "price_cache/TAIEX.csv"
        except (OSError, ValueError, csv.Error, ArithmeticError):
            return out
        return out

    @classmethod
    def detect_market_regime(
        cls,
        taiex_change_pct: Optional[float] = None,
        adr_breadth_pct: Optional[float] = None,
        tsmc_change_pct: Optional[float] = None,
        market_margin_maintenance_ratio: Optional[float] = None,
        is_disposal_frenzy_active: Optional[bool] = None,
        *,
        as_of_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        動態市場體制感知器 (Macro & Micro Regime Switcher)

        2026-10-17 (P0 決策鏈): 參數未提供時，改為讀取真實落盤市場資料（TAIEX 日線、
        market_breadth_daily），不再以 0.5% / 55% / 0.6% / 165% 等常數代入。
        關鍵輸入不足時回 regime=DATA_UNAVAILABLE / risk_multiplier=0.0，由呼叫端 fail closed。
        """
        # Explicit scenario inputs remain separate from the local history.
        # An invalid caller value cannot silently select a different session.
        supplied = {
            "taiex_change_pct": taiex_change_pct,
            "adr_breadth_pct": adr_breadth_pct,
            "tsmc_change_pct": tsmc_change_pct,
            "market_margin_maintenance_ratio": market_margin_maintenance_ratio,
        }
        if any(value is not None for value in supplied.values()):
            observed = {**supplied, "as_of": None, "sources": {
                key: "provided" for key, value in supplied.items() if value is not None
            }}
        else:
            observed = cls._load_observable_regime_inputs(as_of_date)
        taiex_pct = _num(observed["taiex_change_pct"])
        adr_pct = _num(observed["adr_breadth_pct"])
        tsmc_pct = _num(observed["tsmc_change_pct"])
        margin_ratio = _num(observed["market_margin_maintenance_ratio"])
        if taiex_pct is not None and taiex_pct <= -100:
            taiex_pct = None
        if adr_pct is not None and not 0 <= adr_pct <= 100:
            adr_pct = None
        if tsmc_pct is not None and tsmc_pct <= -100:
            tsmc_pct = None
        if margin_ratio is not None and margin_ratio <= 0:
            margin_ratio = None

        missing = [
            name for name, val in (
                ("taiex_change_pct", taiex_pct),
                ("adr_breadth_pct", adr_pct),
                ("tsmc_change_pct", tsmc_pct),
                ("market_margin_maintenance_ratio", margin_ratio),
            ) if val is None
        ]
        inputs = {
            "taiex_change_pct": taiex_pct,
            "adr_breadth_pct": adr_pct,
            "tsmc_change_pct": tsmc_pct,
            "market_margin_maintenance_ratio": margin_ratio,
            "is_disposal_frenzy_active": is_disposal_frenzy_active,
        }

        # 必要輸入：大盤漲跌與市場寬度。任一缺失 → 不猜測體制。
        if taiex_pct is None or adr_pct is None:
            return {
                "regime": "DATA_UNAVAILABLE",
                "weights": {k: 0.0 for k in cls.DIMENSION_KEYS},
                "risk_multiplier": 0.0,
                "data_quality": "UNAVAILABLE",
                "inputs": inputs,
                "missing_inputs": missing,
                "as_of": observed.get("as_of"),
                "sources": observed.get("sources", {}),
            }

        # 1. 系統性崩盤檢測 (全市場維持率跌破 135% 或大盤暴跌)
        if (margin_ratio is not None and margin_ratio < 135.0) or taiex_pct <= -2.5:
            regime = "SYSTEMIC_MELTDOWN"
        # 2. 拉積盤檢測 (台積電大漲但全市場漲跌比 ADR <= 35%)
        elif tsmc_pct is not None and tsmc_pct >= 1.2 and adr_pct <= 35.0:
            regime = "TSMC_CAMOUFLAGE"
        # 3. 處置股管制狂歡（需呼叫端明確標記）
        elif is_disposal_frenzy_active is True:
            regime = "DISPOSAL_FRENZY"
        # 4. 牛市強擴張
        elif taiex_pct >= 1.0 and adr_pct >= 65.0:
            regime = "BULL_EXPANSION"
        # 5. 常態震盪
        else:
            regime = "RANGE_CHOP"

        config = cls.REGIME_WEIGHT_MAP.get(regime, cls.REGIME_WEIGHT_MAP["RANGE_CHOP"])
        weights = {k: config[k] for k in cls.DIMENSION_KEYS}
        return {
            "regime": regime,
            "weights": weights,
            "risk_multiplier": config["risk_multiplier"],
            "data_quality": "PARTIAL" if missing else "OBSERVED",
            "inputs": inputs,
            "missing_inputs": missing,
            "as_of": observed.get("as_of"),
            "sources": observed.get("sources", {}),
        }

    @classmethod
    def evaluate_omni_intelligence(
        cls,
        symbol: str,
        current_price: float,
        # 各維度原始指標注入 (允許為 None，系統採真實容錯防護)
        raw_dim_data: Optional[Dict[str, Any]] = None,
        market_regime_override: Optional[str] = None
    ) -> OmniIntelligenceReport:
        """
        針對指定標的執行六維全景情報穿透與完美風暴打分
        """
        data = cls._observations(raw_dim_data or {})
        clean_code = str(symbol).strip().upper().removesuffix(".TWO").removesuffix(".TW")

        # 1. 感知當前市場總體制（無真實輸入 → DATA_UNAVAILABLE，不假裝 RANGE_CHOP）
        from core.forming_bar_fix import settled_session
        from core.market_time import market_today, parse_as_of_date
        from core.trading_calendar import current_session_day, has_calendar_coverage

        pit = data.get("_pit") or {}
        pit_error = None
        if not isinstance(pit, dict):
            pit_error = "INVALID_PIT_CONTEXT"
            pit = {}
        bar = pit.get("latest_bar")
        requested = pit.get("requested_as_of")
        if pit.get("applied") or requested is not None or bar is not None:
            try:
                closing_day = parse_as_of_date(bar)
                cutoff = parse_as_of_date(requested) if requested is not None else closing_day
                if (not has_calendar_coverage(cutoff) or cutoff > market_today()
                        or min(current_session_day(cutoff), settled_session()) != closing_day):
                    pit_error = "PIT_SESSION_MISMATCH"
                if data.get("_closes") and _num(current_price) != _num(data["_closes"][-1]) and requested is not None:
                    pit_error = "PIT_PRICE_MISMATCH"
            except (TypeError, ValueError, IndexError, KeyError):
                pit_error = "INVALID_PIT_CONTEXT"
        regime_ctx = {}
        if pit_error:
            regime = "DATA_UNAVAILABLE"
            weights = {k: 0.0 for k in cls.DIMENSION_KEYS}
            risk_mul = 0.0
            regime_ctx = {"missing_inputs": [pit_error], "data_quality": "UNAVAILABLE"}
        elif market_regime_override:
            if market_regime_override not in cls.REGIME_WEIGHT_MAP:
                raise ValueError(f"UNKNOWN_REGIME_OVERRIDE: {market_regime_override}")
            regime = market_regime_override
            cfg = cls.REGIME_WEIGHT_MAP[regime]
            # override 必須連權重一起換；舊碼只改標籤，分數不變。
            weights = {k: cfg[k] for k in cls.DIMENSION_KEYS}
            risk_mul = cfg["risk_multiplier"]
        else:
            regime_ctx = cls.detect_market_regime(as_of_date=bar)
            regime = regime_ctx["regime"]
            weights = regime_ctx["weights"]
            risk_mul = float(regime_ctx["risk_multiplier"])

        verdicts: List[str] = []
        veto_reasons: List[str] = []
        boosters: Dict[str, float] = {}
        if regime == "DATA_UNAVAILABLE":
            _missing = regime_ctx.get("missing_inputs", [])
            veto_reasons.append(
                "DATA_UNAVAILABLE: 市場體制輸入不足 "
                f"(缺少 {_missing})，不得以中性體制繼續評分"
            )

        # ----------------------------------------------------------------------
        # Dim 1: 微觀秒級流動性 (OFI, VPIN, Microprice)
        # ----------------------------------------------------------------------
        ofi_norm = _num(data.get("ofi_normalized"))
        vpin_val = _num(data.get("vpin_toxicity"))
        if ofi_norm is not None and not -1 <= ofi_norm <= 1:
            ofi_norm = None
        if vpin_val is not None and not 0 <= vpin_val <= 1:
            vpin_val = None
        is_toxic_sell = data.get("is_toxic_sell_hazard") is True
        is_toxic_buy = data.get("is_toxic_buy_momentum") is True
        flow_dir = _str_or_empty(data.get("vpin_flow_direction"))
        if ((is_toxic_buy and (is_toxic_sell or flow_dir == "SELL_DOMINANT"))
                or (is_toxic_sell and flow_dir == "BUY_DOMINANT")):
            vpin_val = None

        flow_veto_msg = ""
        if ofi_norm is None or vpin_val is None:
            dim1_score = None
        else:
            if is_toxic_buy or flow_dir == "BUY_DOMINANT":
                dim1_score = 50.0 + (ofi_norm * 30.0) + (max(0.0, vpin_val - 0.25) * 35.0)
            elif is_toxic_sell or flow_dir == "SELL_DOMINANT":
                dim1_score = 50.0 + (ofi_norm * 35.0) - (max(0.0, vpin_val - 0.25) * 70.0)
            else:
                dim1_score = 50.0 + (ofi_norm * 35.0) - (max(0.0, vpin_val - 0.35) * 40.0)
            dim1_score = float(np.clip(dim1_score, 0.0, 100.0))

            # 做多一票否決判定：僅在知情高毒性且遭遇賣方知情拋盤時觸發
            # Preserve the model's original execution veto at 0.45, including
            # buy-dominant classifications, when deciding whether to size a trade.
            if (is_toxic_sell or vpin_val >= 0.45
                    or (vpin_val >= 0.42 and flow_dir == "SELL_DOMINANT")
                    or (vpin_val > 0.38 and ofi_norm < -0.30)):
                flow_veto_msg = f"VPIN 風險門檻已觸發（{vpin_val:.2f}），暫停新增模擬部位"
                veto_reasons.append(flow_veto_msg)
            elif is_toxic_buy or (vpin_val >= 0.40 and flow_dir == "BUY_DOMINANT"):
                verdicts.append(f"輸入的分類成交量偏向買方，VPIN={vpin_val:.2f}")

            if ofi_norm >= 0.60:
                verdicts.append(f"標準化 OFI 為 {ofi_norm:+.2f}，委託量變動偏向買方")
        if dim1_score is None:
            veto_reasons.append("DATA_UNAVAILABLE: 微觀流動性（OFI/VPIN）不可用，禁止以中性值參與評分")


        # ----------------------------------------------------------------------
        # Dim 2: 法規制度邊界 (處置股 5分/20分盤, 出關倒貨 DI30)
        # ----------------------------------------------------------------------
        # An observed zero is meaningful. An omitted field is not evidence.
        disposal_tier = _int_or_none(data.get("disposition_tier"))
        if disposal_tier is not None and disposal_tier < 0:
            disposal_tier = None
        is_disposed = (disposal_tier or 0) > 0 or data.get("is_disposed") is True
        days_rem = _int_or_none(data.get("disposal_days_remaining"))
        di_30 = _num(data.get("unfreeze_dump_index"))
        if di_30 is not None and not 0 <= di_30 <= 1:
            di_30 = None
        dim2_score = None
        imputed_dims: List[str] = []
        if "disposition_tier" not in data:
            verdicts.append("DATA_PROVENANCE: Dim2 缺少處置資料，不計分")
        if data.get("regulatory_status") in ("DISPOSITION", "WARNING", "DATA_UNAVAILABLE"):
            dim2_score = 15.0 if data["regulatory_status"] == "DISPOSITION" else None
            veto_reasons.append({
                "DISPOSITION": "公告處置期間不新增部位",
                "WARNING": "注意股票僅供觀察",
                "DATA_UNAVAILABLE": "當日監管清單未能確認",
            }[data["regulatory_status"]])
        elif disposal_tier is None or data.get("regulatory_status") not in (None, "NORMAL"):
            veto_reasons.append("DATA_UNAVAILABLE: 無法核實監管資料，暫停新增部位")
        elif disposal_tier >= 2:
            dim2_score = 15.0
            veto_reasons.append("二次處置，暫停新增部位。撮合與預收條件以原公告為準")
        elif is_disposed and days_rem is not None and 0 <= days_rem <= 2:
            # 處置股即將出關：必須有真實 30 分鐘微結構才算倒貨指數
            if di_30 is None:
                dim2_score = None
                verdicts.append("處置即將結束，缺少最後 30 分鐘的逐筆紀錄。")
            elif di_30 >= 0.60:
                dim2_score = 25.0
                veto_reasons.append(f"處置即將結束，30 分鐘賣壓指標 {di_30:.2f} 達到 0.60 門檻。")
            elif 0.0 < di_30 <= 0.25:
                dim2_score = 85.0
                verdicts.append(f"處置即將結束，30 分鐘賣壓指標 {di_30:.2f} 低於或等於 0.25。")
            else:
                dim2_score = 45.0
                verdicts.append("處置即將結束，請確認適用期間與交易條件。")
        elif is_disposed:
            dim2_score = 40.0
            verdicts.append("【第一次處置，實際撮合頻率以公告為準】")
        else:
            dim2_score = 50.0
        if is_disposed and data.get("regulatory_status") != "DISPOSITION" and (disposal_tier or 0) < 2:
            veto_reasons.append("處置期間暫停新增模擬部位")

        # ----------------------------------------------------------------------
        # Dim 3: 分點與主力穿透 (地緣分點, 合謀網絡, TDCC千張大戶, 常勝券商)
        # ----------------------------------------------------------------------
        is_geo_accumulating = data.get("is_geo_accumulating") is True
        syndicate_score = _num(data.get("syndicate_score"))
        is_syndicate_pumping = bool(
            data.get("is_syndicate_pumping") is True
            or (syndicate_score is not None and syndicate_score >= 70.0)
        )
        tdcc_whale_change_pct = _num(data.get("tdcc_whale_change_pct"))
        if tdcc_whale_change_pct is None:
            tdcc_whale_change_pct = _num(data.get("whale_pct_weekly_change"))
        top_broker_win_rate = _num(data.get("top_broker_win_rate"))
        has_trap = data.get("has_contrarian_trap") is True

        dim3_score = 50.0
        if is_geo_accumulating:
            dim3_score += 20.0
            verdicts.append("分點地理篩選條件成立，無法辨識交易人身分。")
        if is_syndicate_pumping:
            dim3_score += 15.0
            verdicts.append("多分點的買入條件同時成立。公開排行無法辨識交易帳戶或意圖。")
        if tdcc_whale_change_pct is not None and tdcc_whale_change_pct >= 0.50:
            dim3_score += 10.0
            verdicts.append(f"集保千張以上持股比率單週增加 {tdcc_whale_change_pct:.2f} 個百分點。")
        if top_broker_win_rate is not None and top_broker_win_rate >= 65.0:
            dim3_score += 15.0
            verdicts.append(f"該分點的歷史正報酬比率為 {top_broker_win_rate:.1f}%。")
        elif has_trap and top_broker_win_rate is not None and top_broker_win_rate <= 38.0:
            dim3_score -= 10.0
            verdicts.append(f"分點歷史正報酬比率 {top_broker_win_rate:.1f}% 低於或等於 38%。")
        has_participant_data = (
            any(type(data.get(key)) is bool for key in ("is_geo_accumulating", "is_syndicate_pumping"))
            or any(value is not None for value in (syndicate_score, tdcc_whale_change_pct, top_broker_win_rate))
        )
        dim3_score = float(np.clip(dim3_score, 0.0, 100.0)) if has_participant_data else None

        # ----------------------------------------------------------------------
        # Dim 4: 信用槓桿踩踏 (融資斷頭階梯, 股東會融券逼空)
        # ----------------------------------------------------------------------
        mmr_status = _str_or_empty(data.get("mmr_status"))
        true_squeeze_index = _num(data.get("true_squeeze_index"))
        mandatory_recall_days = _int_or_none(data.get("mandatory_recall_days"))

        dim4_score = 50.0
        if "mmr_status" not in data:
            verdicts.append("DATA_PROVENANCE: Dim4 缺少融資資料，不計分")
        if not mmr_status or mmr_status in ("DATA_UNAVAILABLE", "UNAVAILABLE"):
            dim4_score = None
            veto_reasons.append("DATA_UNAVAILABLE: 融資維持率引擎回報無資料，Dim4 不參與評分")
        elif mmr_status in ("LIQUIDATION_CASCADE", "MARGIN_CALL_WARNING"):
            dim4_score = 0.0 if mmr_status == "LIQUIDATION_CASCADE" else 30.0
            veto_reasons.append("融資壓力情境低於 140%，暫停新增模擬部位。無法由均價推算實際追繳。")
        elif mmr_status not in ("MMR_SAFE", "MMR_HEALTHY", "MMR_WATCH", "HEALTHY"):
            dim4_score = None
            veto_reasons.append("DATA_UNAVAILABLE: 無法辨識融資情境")

        squeeze_signal = (mmr_status in ("MMR_SAFE", "MMR_HEALTHY", "HEALTHY")
                          and true_squeeze_index is not None and 75.0 <= true_squeeze_index <= 100)
        if mandatory_recall_days is not None and 0 <= mandatory_recall_days <= 10:
            verdicts.append(f"回補情境剩餘 {mandatory_recall_days} 個交易日，無法由時程推論買盤或軋空。")
        if squeeze_signal:
            dim4_score = 90.0
            verdicts.append(f"輸入的回補壓力情境分數 {true_squeeze_index:.1f}。分數不代表發生機率。")
        if dim4_score is not None:
            dim4_score = float(np.clip(dim4_score, 0.0, 100.0))

        # ----------------------------------------------------------------------
        # Dim 5: 衍生品、被動資金與宏觀期貨 (CBAS, 千億ETF, 週選, 期交所大額未平倉)
        # ----------------------------------------------------------------------
        cb_near_130 = data.get("cb_near_130_target", data.get("cb_near_130")) is True
        etf_passive_flow_days = _num(data.get("etf_passive_flow_days"))
        foreign_tx_net_oi = _int_or_none(data.get("foreign_tx_net_oi"))

        dim5_score = 50.0
        if cb_near_130:
            dim5_score += 15.0
            verdicts.append("可轉債接近設定的 130% 觀察線，贖回條件依各檔發行條款而異。")
        if etf_passive_flow_days is not None and etf_passive_flow_days >= 3.0:
            dim5_score += 20.0
            verdicts.append(f"模型估計 ETF 調整量約為 {etf_passive_flow_days:.1f} 天的平均成交量。")
        if foreign_tx_net_oi is not None and foreign_tx_net_oi <= -35000:
            dim5_score -= 15.0
            verdicts.append(f"外資期貨淨空單 {abs(foreign_tx_net_oi):,} 口。")
        elif foreign_tx_net_oi is not None and foreign_tx_net_oi >= 5000:
            dim5_score += 15.0
            verdicts.append(f"外資期貨淨多單 {foreign_tx_net_oi:,} 口。")
        has_flow_data = (
            type(data.get("cb_near_130_target", data.get("cb_near_130"))) is bool
            or etf_passive_flow_days is not None or foreign_tx_net_oi is not None
        )
        dim5_score = float(np.clip(dim5_score, 0.0, 100.0)) if has_flow_data else None

        # ----------------------------------------------------------------------
        # Dim 6: 基本面與波段拍賣 (營收, 威科夫, 因果MACD, 形態學, AVWAP, 共識, 題材, 事件, 河流圖, 黑馬)
        # ----------------------------------------------------------------------
        revenue_mom_yoy_high = data.get("revenue_mom_yoy_high") is True
        wyckoff_spring = data.get("wyckoff_spring") is True
        macd_golden_cross = data.get("macd_golden_cross") is True
        pattern_name = _str_or_empty(data.get("pattern_name"))
        pattern_quality = _num(data.get("pattern_quality"))
        pattern_confirmed = data.get("pattern_confirmed") is True
        ttm_squeeze_fired = data.get("ttm_squeeze_fired") is True
        avwap_breakout = data.get("avwap_breakout") is True
        analyst_surprise = _str_or_empty(data.get("analyst_surprise"))
        analyst_upside_pct = _num(data.get("analyst_upside_pct"))
        theme_name = _str_or_empty(data.get("theme_name"))
        event_status = _str_or_empty(data.get("event_status"))
        pe_band_position = _num(data.get("pe_band_position"))
        darkhorse_tier = _str_or_empty(data.get("darkhorse_tier"))
        dividend_yield = _num(data.get("dividend_yield"))
        volume_anchor_hold = data.get("volume_anchor_hold") is True

        dim6_score = 50.0
        if revenue_mom_yoy_high:
            dim6_score += 12.0
            verdicts.append("月營收達到成長篩選條件。")
        if wyckoff_spring:
            dim6_score += 12.0
            verdicts.append("威科夫形態符合 Phase C Spring 條件。")
        if macd_golden_cross:
            dim6_score += 8.0
            verdicts.append("MACD 出現黃金交叉。")
        if pattern_confirmed and pattern_quality is not None and pattern_quality >= 60.0:
            dim6_score += 15.0
            verdicts.append(f"【{pattern_name}·形態質量 {pattern_quality:.0f}分 突破確立】")
        elif pattern_name and pattern_quality is not None and pattern_quality >= 75.0:
            dim6_score += 6.0
            verdicts.append(f"【{pattern_name}·蓄勢構建中 (質量 {pattern_quality:.0f}分)】")
        if ttm_squeeze_fired:
            dim6_score += 5.0
            verdicts.append("TTM Squeeze 由收斂轉為擴張。")
        if avwap_breakout:
            dim6_score += 8.0
            verdicts.append("【收盤達到或高於近 20 日成交量加權典型價 (AVWAP)】")
        if volume_anchor_hold:
            dim6_score += 5.0
            verdicts.append("收盤達到或高於成交量密集區參考價。")
        if analyst_surprise == "BIG_BEAT":
            dim6_score += 8.0
            _upside_txt = f"·目標價潛在空間 +{analyst_upside_pct:.1f}%" if analyst_upside_pct is not None else ""
            verdicts.append(f"高於分析師預期（BIG_BEAT{_upside_txt}）。")
        elif analyst_surprise == "BEAT":
            dim6_score += 4.0
            _upside_txt = f"·目標價潛在空間 +{analyst_upside_pct:.1f}%" if analyst_upside_pct is not None else ""
            verdicts.append(f"高於分析師預期（BEAT{_upside_txt}）。")
        if theme_name:
            verdicts.append(f"產業分類為 {theme_name}。")
        if event_status == "PRE_EVENT_DRIFT":
            dim6_score += 8.0
            verdicts.append("進入法說會前觀察期。")
        elif event_status == "IMMINENT_RISK":
            verdicts.append("法說會即將召開，請核對公告日期。")
        if pe_band_position is not None and pe_band_position <= 25.0:
            dim6_score += 8.0
            verdicts.append(f"本益比落在歷史第 {pe_band_position:.0f} 百分位。")
        if darkhorse_tier in ("S", "A"):
            dim6_score += 10.0
            verdicts.append(f"動能篩選評級為 {darkhorse_tier}。")
        if dividend_yield is not None and dividend_yield >= 6.0:
            dim6_score += 6.0
            verdicts.append(f"現金殖利率為 {dividend_yield:.1f}%。")

        has_factor_data = (
            any(type(data.get(k)) is bool for k in (
                "revenue_mom_yoy_high", "wyckoff_spring", "macd_golden_cross", "pattern_confirmed",
                "ttm_squeeze_fired", "avwap_breakout", "volume_anchor_hold",
            ))
            or any(v is not None for v in (pattern_quality, pe_band_position, dividend_yield))
            or analyst_surprise in ("BEAT", "BIG_BEAT", "MISS", "BIG_MISS", "IN_LINE")
            or event_status in ("PRE_EVENT_DRIFT", "IMMINENT_RISK")
            or darkhorse_tier in ("S", "A", "B", "C")
        )
        dim6_score = float(np.clip(dim6_score, 0.0, 100.0)) if has_factor_data else None

        # ----------------------------------------------------------------------
        # 整合六維得分與非線性完美風暴計算
        # ----------------------------------------------------------------------
        dim_scores = {
            "dim1_micro_liquidity": dim1_score,
            "dim2_regulatory_boundary": dim2_score,
            "dim3_whale_forensics": dim3_score,
            "dim4_credit_margin_squeeze": dim4_score,
            "dim5_derivatives_etf_flow": dim5_score,
            "dim6_fundamental_auction": dim6_score
        }

        # 資料不可用維度不參與加權: 權重重新正規化到可用維度 (嚴禁把壞掉的引擎當 50 分中性值計入)
        unavailable_dims = cls.resolve_unavailable_dims(data)
        # 分數為 None 的維度也視為不可用（不得回流成 0/50 參與加權）
        available_dims = [
            k for k in cls.DIMENSION_KEYS
            if k not in unavailable_dims and dim_scores[k] is not None
        ]
        for k in cls.DIMENSION_KEYS:
            if dim_scores[k] is None and k not in unavailable_dims:
                unavailable_dims.append(k)
        # 不可用維度對外一律回 None，避免基準 50 分被下游誤讀成真實中性評分。
        for k in unavailable_dims:
            dim_scores[k] = None
        avail_weight_sum = sum(weights[k] for k in available_dims)
        if available_dims and avail_weight_sum > 0:
            weights = {
                k: (weights[k] / avail_weight_sum if k in available_dims else 0.0)
                for k in cls.DIMENSION_KEYS
            }
            base_pss = sum(dim_scores[k] * weights[k] for k in available_dims)
        else:
            weights = {k: 0.0 for k in cls.DIMENSION_KEYS}
            base_pss = 0.0
        if len(available_dims) < cls.MIN_AVAILABLE_DIMS:
            veto_reasons.append(
                f"DATA_UNAVAILABLE: 僅 {len(available_dims)}/{len(cls.DIMENSION_KEYS)} 個維度有真實資料 "
                f"(不可用: {unavailable_dims})，禁止交易"
            )

        # 非線性共振放大倍數 (Resonance Boosters)
        boost = 1.0
        # 1. 制度與被動資金合謀乘數 (ETF 換股 + CBAS 強贖)
        if etf_passive_flow_days is not None and etf_passive_flow_days >= 3.0 and cb_near_130:
            boost *= 1.35
            boosters["ETF_CBAS_CONVEXITY_BOOST"] = 1.35

        # 2. This scenario requires a separate score and a non-stressed margin band.
        if is_geo_accumulating and squeeze_signal:
            boost *= 1.40
            boosters["GEO_SQUEEZE_RESONANCE_BOOST"] = 1.40

        # 3. 基本面新高 + 微觀 OFI 點火乘數
        if revenue_mom_yoy_high and dim1_score is not None and ofi_norm >= 0.50:
            boost *= 1.25
            boosters["FUNDAMENTAL_OFI_IGNITION_BOOST"] = 1.25

        # 4. 技術分析三大體系三位一體共振乘數 (形態突破 + 威科夫吸籌 + 因果 MACD)
        if (
            (pattern_confirmed or (pattern_quality is not None and pattern_quality >= 70.0))
            and wyckoff_spring and macd_golden_cross
        ):
            boost *= 1.20
            boosters["TECHNICAL_TRIFECTA_BOOST"] = 1.20
            verdicts.append("形態、Spring 與 MACD 條件同時成立。")

        # 5.0 被動資金特徵不可用時，明確揭露而不是讓 Dim5 看似「剛好中性」。
        if "etf_passive_flow_days" in data and data.get("etf_passive_flow_days") is None:
            verdicts.append(
                "【ETF 被動資金】缺少個股目標/現行權重、AUM 與 ADV 的實證模型，"
                "Dim5 不計入 ETF 流量（不以外推天數補分）。"
            )

        # 5. 法人全景凸性共振乘數 (機構成本突破 + 預期差大幅超標 + 營收新高)
        if avwap_breakout and analyst_surprise in ("BIG_BEAT", "BEAT") and revenue_mom_yoy_high:
            boost *= 1.25
            boosters["INSTITUTIONAL_ALPHA_CONVEXITY_BOOST"] = 1.25
            verdicts.append("【收盤達到或高於 20 日 AVWAP、獲利優於預期、營收成長創高】")

        # 6. 黑馬出量起漲乘數 (黑馬起漲 + 形態確認 + OFI買盤)
        if (
            darkhorse_tier in ("S", "A")
            and (pattern_confirmed or (pattern_quality is not None and pattern_quality >= 70.0))
            and dim1_score is not None and ofi_norm >= 0.30
        ):
            boost *= 1.20
            boosters["DARKHORSE_VOLUME_BREAKOUT_BOOST"] = 1.20
            verdicts.append("動能、標準化 OFI 與形態條件同時成立。")

        # ----------------------------------------------------------------------
        # 引擎健康度閘門 (AUDIT B-05): 不只用來記錄，而是真實降低/阻止評分與配置。
        # ----------------------------------------------------------------------
        health_ctx = data.get("_engine_health") or {}
        completeness = _num(health_ctx.get("completeness_score"))
        health_gate: Dict[str, Any] = {
            "completeness_score": completeness,
            "threshold": 0.70,
            "critical_threshold": 0.50,
            "factor": 1.0,
            "blocked": False,
            "failed_engines": list(health_ctx.get("failed_engines") or []),
            "reasons": [],
        }
        health_factor = 1.0
        details = health_ctx.get("details") if isinstance(health_ctx.get("details"), dict) else {}
        # 無論是否跨過降級門檻，都把失敗引擎與原因寫進輸出（可觀測）。
        for eng in health_gate["failed_engines"]:
            err = (details.get(eng) or {}).get("error")
            health_gate["reasons"].append(f"{eng}: {err or 'failed'}")
        if completeness is not None and completeness < 0.70:
            health_factor = max(0.0, completeness / 0.70)
            msg = (
                f"ENGINE_HEALTH_DEGRADED: 完整度 {completeness:.0%} < 70%，"
                f"PSS 乘以 {health_factor:.2f}；失敗引擎: {', '.join(health_gate['failed_engines']) or 'none'}"
            )
            if health_gate["reasons"]:
                msg += f" ({'; '.join(health_gate['reasons'])})"
            verdicts.append(msg)
            health_gate["factor"] = round(health_factor, 4)
            health_gate["reasons"].append(msg)
            if completeness < 0.50:
                health_gate["blocked"] = True
                veto_reasons.append(msg + "；低於 50% 硬性門檻，禁止配置資金")

        # 共振乘數只放大「相對中性 50 分的信念邊際」，不放大中性基準本身。
        # 舊碼 final = clip(base * boost)：base 75.7 乘 1.6875 就飽和成 100，
        # 讓兩個實質中性維度也一起被放大成滿分買進；且 100 之後失去鑑別力。
        if avail_weight_sum > 0:
            conviction_edge = base_pss - 50.0
            # 先套共振並封頂，再套健康度降級 —— 與舊版順序一致，差別只在
            # 乘數作用於「高於 50 的邊際」而非中性基準本身。
            boosted_pss = float(np.clip(50.0 + conviction_edge * boost, 0.0, 100.0))
            final_pss = float(np.clip(
                50.0 + (boosted_pss - 50.0) * health_factor, 0.0, 100.0
            ))
        else:
            final_pss = 0.0

        # ----------------------------------------------------------------------
        # 裁決決策動作與最優載體建議
        # ----------------------------------------------------------------------
        if (_num(current_price) or 0) <= 0:
            veto_reasons.append("DATA_UNAVAILABLE: 缺少有效股價")
        else:
            current_price = float(current_price)
        is_veto = len(veto_reasons) > 0 or (risk_mul <= 0.0)
        action = "AVOID_HOLD"
        target_pos = 0.0

        if not is_veto:
            if final_pss >= 85.0:
                action = "ALPHA_CONVICTION_BUY"
                target_pos = round(0.20 * risk_mul, 3)  # 單一標的最高上限 20%
            elif squeeze_signal and true_squeeze_index >= 80.0 and final_pss >= 70.0:
                action = "SQUEEZE_LONG"
                target_pos = round(0.15 * risk_mul, 3)
            elif final_pss >= 70.0:
                action = "TACTICAL_BUY"
                target_pos = round(0.10 * risk_mul, 3)

        # 載體建議 (若有活躍個股期且價位足夠，優先走 SSF 享 0.002% 稅率)
        has_ssf = data.get("has_ssf") is True
        if not target_pos:
            carrier = "NONE"
        elif has_ssf and current_price >= 100.0:
            carrier = "SSF"
        elif target_pos > 0.0 and (current_price * 1000 > 500_000):  # 高價股若資金受限走零股
            carrier = "ODD_LOT"
        else:
            carrier = "ROUND_LOT"

        # 特種作戰部隊調度閉環 (Tactical Operations Command)
        is_flow_veto = bool(flow_veto_msg)
        tactical_ops: Dict[str, Any] = {
            "direct_attack": {
                "action": action,
                "target_position_pct": target_pos,
                "carrier": carrier,
                "friction_advantage": None,  # No comparison without instrument-specific costs.
            },
            "vpin_toxicity": vpin_val if dim1_score is not None else None,
            "vpin_flow_direction": flow_dir if dim1_score is not None else None,
            "is_flow_veto_triggered": is_flow_veto,
            "flow_veto_reason": flow_veto_msg
        }

        # 宏觀動態對沖規劃 (當處於崩盤熔斷或高風險體制時)
        # SYSTEMIC_MELTDOWN 的 risk_mul 為 0（熔斷歸零），仍必須輸出對沖；DATA_UNAVAILABLE 的 0 不得被當成崩盤。
        if regime == "SYSTEMIC_MELTDOWN" or (risk_mul > 0.0 and risk_mul <= 0.5):
            tactical_ops["macro_hedging"] = {
                "status": "HEDGE_REQUIRED",
                "recommended_instrument": "TAIFEX_TXF_MTX_SHORT",
                "hedge_ratio_h": 1.0 if regime == "SYSTEMIC_MELTDOWN" else 0.50,
                "instruction": "大腦感知市場系統性下行風險，建議啟動期貨空單或週選擇權價平 Put Delta 對沖"
            }

        # 配對交易套利窗口提示 (若有同業標的數據)
        peer_code = data.get("peer_code")
        if peer_code and action in ("ALPHA_CONVICTION_BUY", "TACTICAL_BUY"):
            tactical_ops["pairs_arbitrage"] = {
                "long_leg": clean_code,
                "short_hedge_leg": str(peer_code),
                "strategy": "同族群供應鏈協整配對交易 (Long Strong / Short Weak)"
            }

        # 跨市場 ADR 逆基差提示：只在本輪確實取得 ADR 平價資料時輸出。
        # 2026-10-19 (AUDIT): 舊碼對 2330/2303/3711/2454 無條件宣稱
        #   ADR_ARBITRAGE_ACTIVE，即使該標的沒有可驗證的 ADR 換股比或報價。
        adr_ctx = data.get("adr_parity") or {}
        if adr_ctx.get("available"):
            _z = adr_ctx.get("z_score")
            tactical_ops["cross_market_adr"] = {
                "status": "ADR_PARITY_REFERENCE",
                "target": f"{clean_code} TW vs {adr_ctx.get('adr_symbol') or 'ADR'}",
                "premium_pct": adr_ctx.get("premium_pct"),
                "z_score": _z,
                "signal": adr_ctx.get("signal"),
                "baseline_available": adr_ctx.get("baseline_available", False),
                "strategy": "Lead-Lag 時滯卡爾曼濾波逆基差套利（僅供參考，需自行核對換股比）"
            }
            if _z is not None and abs(_z) >= 1.0:
                tactical_ops["cross_market_adr"]["status"] = "ADR_ARBITRAGE_ACTIVE"
        elif clean_code in ("2330", "2303", "3711", "2454"):
            # 2330 有可驗證換股比，但本輪若取不到 ADR 報價/歷史基準，同樣只能
            # 回報不可用；其他三檔連換股比都沒有，不得借用 TSM 推算。
            tactical_ops["cross_market_adr"] = {
                "status": "ADR_PARITY_UNAVAILABLE",
                "reason": (adr_ctx.get("reason") or "NO_VERIFIED_ADR_MAPPING_OR_QUOTE"),
                "target": f"{clean_code} TW" if clean_code != "2330" else "2330 TW vs TSM",
                "strategy": "無可驗證的 ADR 換股比/報價，不產生跨市場套利宣稱。"
            }

        # 夜盤連動策略
        if regime in ("BULL_EXPANSION", "TSMC_CAMOUFLAGE"):
            tactical_ops["night_session"] = {
                "status": "TAIFEX_NIGHT_SESSION_ACTIVE",
                "recommended_strategy": "美股費半/納指開盤傳導動量跟隨"
            }

        # 正交化轉換 (以截面為基準，單票情況下映射為 [-1.0, 1.0])
        ortho_alphas = {
            k: (
                0.0 if (k in unavailable_dims or dim_scores[k] is None)
                else round((dim_scores[k] - 50.0) / 50.0, 3)
            )
            for k in cls.DIMENSION_KEYS
        }

        return OmniIntelligenceReport(
            symbol=clean_code,
            regime_name=regime,
            risk_multiplier=risk_mul,
            dimension_scores=dim_scores,
            orthogonal_alphas=ortho_alphas,
            dynamic_weights=weights,
            score_coverage={
                "available": len(available_dims), "total": len(cls.DIMENSION_KEYS),
                "required": cls.MIN_AVAILABLE_DIMS, "dimensions": available_dims,
                "original_weight": round(avail_weight_sum, 6), "has_score": avail_weight_sum > 0,
            },
            perfect_storm_score=round(final_pss, 1),
            resonance_boosters=boosters,
            is_hard_veto_triggered=is_veto,
            veto_reasons=veto_reasons,
            strategic_action=action,
            target_position_pct=target_pos,
            carrier_recommendation=carrier,
            key_verdicts=verdicts,
            tactical_operations=tactical_ops,
            unavailable_dims=unavailable_dims,
            imputed_dims=imputed_dims,
            pit_context={
                **pit,
                "regime_as_of": regime_ctx.get("as_of"),
                "regime_quality": regime_ctx.get("data_quality", "SCENARIO"),
                "regime_sources": regime_ctx.get("sources", {}),
                "regime_inputs": regime_ctx.get("inputs", {}),
                "unavailable_dims": list(unavailable_dims),
                "pit_excluded_engines": list(data.get("_pit_excluded_engines") or []),
            },
            engine_health_gate=health_gate,
        )
