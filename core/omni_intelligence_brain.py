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
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Dict, Any, List, Optional, Tuple
import numpy as np


def _num(value: Any) -> Optional[float]:
    """嚴格數值解析：None/空字串/NaN/inf 一律回 None（代表 unknown），不做中性補值。"""
    if value is None or value == "":
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _int_or_none(value: Any) -> Optional[int]:
    v = _num(value)
    return None if v is None else int(v)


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
    imputed_dims: List[str] = field(default_factory=list)  # 呼叫端未提供輸入、以 legacy 中性 50 計分的維度（非不可用）
    pit_context: Dict[str, Any] = field(default_factory=dict)  # as_of 截點、實際使用 K 棒數、被 PIT 排除的引擎
    engine_health_gate: Dict[str, Any] = field(default_factory=dict)  # 引擎健康度閘門與降級原因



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
        "dim6_fundamental_auction": ([
            "revenue_engine", "wyckoff_fsm", "macd_strategy_engine", "pattern_facade",
            "anchored_vwap_engine", "volume_cost_anchor", "analyst_consensus_engine",
            "corporate_event_calendar", "darkhorse_engine", "valuation_engine", "sector_engine"], 0.5),
    }
    # 可用維度少於此數 → 整體 DATA_UNAVAILABLE，禁止產生交易決策
    MIN_AVAILABLE_DIMS = 4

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
    def _load_observable_regime_inputs(cls) -> Dict[str, Any]:
        """讀取可觀測的市場體制輸入（只讀本地真實落盤資料）。

        來源：
          - TAIEX 日線收盤：price_cache/TAIEX.csv（由 data_loader 同步的真實加權指數）
          - 市場寬度：institutional.db 的 market_breadth_daily（TWSE/TPEx 官方漲跌家數）
        缺任何一項都回 None，不以預設值代替。
        """
        out: Dict[str, Any] = {
            "taiex_change_pct": None,
            "adr_breadth_pct": None,
            "tsmc_change_pct": None,
            "market_margin_maintenance_ratio": None,
            "as_of": None,
            "taiex_as_of": None,
            "sources": {},
        }

        # 先讀市場寬度取得基準日，再以同一日對齊 TAIEX 漲跌，避免兩個不同日期的資料混用。
        try:
            from core.market_breadth_engine import get_latest_market_breadth
            mb = get_latest_market_breadth()
            if mb:
                out["adr_breadth_pct"] = _num(mb.get("adr_pct"))
                out["tsmc_change_pct"] = _num(mb.get("tsmc_change_pct"))
                out["as_of"] = mb.get("date")
                if out["adr_breadth_pct"] is not None:
                    out["sources"]["adr_breadth_pct"] = "market_breadth_daily"
                if out["tsmc_change_pct"] is not None:
                    out["sources"]["tsmc_change_pct"] = "market_breadth_daily"
        except Exception:
            pass

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        taiex_path = os.path.join(root, "price_cache", "TAIEX.csv")
        try:
            rows = []
            with open(taiex_path, "r", encoding="utf-8-sig", newline="") as f:
                for r in csv.DictReader(f):
                    c = _num((r or {}).get("close"))
                    if c is not None and c > 0:
                        rows.append((str(r.get("date", "")), c))
            as_of = out.get("as_of")
            if as_of:
                rows = [r for r in rows if r[0] <= str(as_of)]
            if len(rows) >= 2:
                (_, prev), (last_date, last) = rows[-2], rows[-1]
                if prev > 0:
                    out["taiex_change_pct"] = (last - prev) / prev * 100.0
                    out["taiex_as_of"] = last_date
                    out["sources"]["taiex_change_pct"] = taiex_path
        except Exception:
            pass

        return out

    @classmethod
    def detect_market_regime(
        cls,
        taiex_change_pct: Optional[float] = None,
        adr_breadth_pct: Optional[float] = None,
        tsmc_change_pct: Optional[float] = None,
        market_margin_maintenance_ratio: Optional[float] = None,
        is_disposal_frenzy_active: Optional[bool] = None
    ) -> Dict[str, Any]:
        """
        動態市場體制感知器 (Macro & Micro Regime Switcher)

        2026-10-17 (P0 決策鏈): 參數未提供時，改為讀取真實落盤市場資料（TAIEX 日線、
        market_breadth_daily），不再以 0.5% / 55% / 0.6% / 165% 等常數代入。
        關鍵輸入不足時回 regime=DATA_UNAVAILABLE / risk_multiplier=0.0，由呼叫端 fail closed。
        """
        observed = cls._load_observable_regime_inputs()

        taiex_pct = _num(taiex_change_pct)
        adr_pct = _num(adr_breadth_pct)
        tsmc_pct = _num(tsmc_change_pct)
        margin_ratio = _num(market_margin_maintenance_ratio)
        if taiex_pct is None:
            taiex_pct = observed["taiex_change_pct"]
        if adr_pct is None:
            adr_pct = observed["adr_breadth_pct"]
        if tsmc_pct is None:
            tsmc_pct = observed["tsmc_change_pct"]
        if margin_ratio is None:
            margin_ratio = observed["market_margin_maintenance_ratio"]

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
        data = raw_dim_data or {}
        clean_code = str(symbol).replace('.TW', '').replace('.TWO', '').strip()

        # 1. 感知當前市場總體制（無真實輸入 → DATA_UNAVAILABLE，不假裝 RANGE_CHOP）
        regime_ctx = cls.detect_market_regime()
        if market_regime_override:
            if market_regime_override not in cls.REGIME_WEIGHT_MAP:
                raise ValueError(f"UNKNOWN_REGIME_OVERRIDE: {market_regime_override}")
            regime = market_regime_override
            cfg = cls.REGIME_WEIGHT_MAP[regime]
            # override 必須連權重一起換；舊碼只改標籤，分數不變。
            weights = {k: cfg[k] for k in cls.DIMENSION_KEYS}
            risk_mul = cfg["risk_multiplier"]
        else:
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
        # 2026-10-17: 明確 None = 引擎失敗/資料不可用（OmniFeatureBus 一律顯式寫入 None）→ 維度不可用。
        #   欄位完全缺席 = 呼叫端未提供該維度（舊契約），仍以基準值評分，避免破壞既有呼叫端。
        _micro_keys_present = ("ofi_normalized" in data) or ("vpin_toxicity" in data)
        ofi_norm = _num(data.get("ofi_normalized")) if _micro_keys_present else 0.0
        vpin_val = _num(data.get("vpin_toxicity")) if _micro_keys_present else 0.20
        is_toxic_sell = bool(data.get("is_toxic_sell_hazard", False))
        is_toxic_buy = bool(data.get("is_toxic_buy_momentum", False))
        flow_dir = _str_or_empty(data.get("vpin_flow_direction"))

        # Dim 1 打分：若為買方主導推進則正面加分，若為知情拋盤則嚴厲扣分。
        # 2026-10-17: 缺 OFI/VPIN 時回 None（不可用），不再以 0.0/0.20 充當中性。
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
            if is_toxic_sell or (vpin_val >= 0.42 and flow_dir == "SELL_DOMINANT") or (vpin_val >= 0.45 and flow_dir != "BUY_DOMINANT"):
                veto_reasons.append(f"VPIN 毒性高達 {vpin_val:.2f} 且遭遇知情有害逆向拋盤，觸發風控一票否決！")
            elif is_toxic_buy or (vpin_val >= 0.40 and flow_dir == "BUY_DOMINANT"):
                verdicts.append(f"【知情大單爆發吃貨·買盤主導推升 VPIN={vpin_val:.2f}】")

            if ofi_norm >= 0.60:
                verdicts.append(f"【委託簿 OFI 爆發·五檔買方主導 +{ofi_norm*100:.0f}%】")
        if dim1_score is None:
            veto_reasons.append("DATA_UNAVAILABLE: 微觀流動性（OFI/VPIN）不可用，禁止以中性值參與評分")


        # ----------------------------------------------------------------------
        # Dim 2: 法規制度邊界 (處置股 5分/20分盤, 出關倒貨 DI30)
        # ----------------------------------------------------------------------
        # 同上：欄位缺席 → 未提供（tier 0）；鍵存在但值為 None → 引擎失敗，維度不可用。
        disposal_tier = _int_or_none(data.get("disposition_tier")) if "disposition_tier" in data else 0
        is_disposed_raw = data.get("is_disposed")
        is_disposed = (disposal_tier or 0) > 0 if is_disposed_raw is None else bool(is_disposed_raw)
        days_rem = _int_or_none(data.get("disposal_days_remaining"))
        di_30 = _num(data.get("unfreeze_dump_index"))
        dim2_score = 50.0
        imputed_dims: List[str] = []

        # 三態契約：
        #   key 存在 + 值 None → 引擎失敗，維度不可用（下列 dim2_score=None）。
        #   key 存在 + 值 0   → 真實「無處置」，中性 50 是計算結果。
        #   key 不存在        → 呼叫端未提供（legacy），仍以 50 計分，但必須明示。
        if "disposition_tier" not in data:
            imputed_dims.append("dim2_regulatory_boundary")
            verdicts.append(
                "DATA_PROVENANCE: Dim2 處置資料未由呼叫端提供（非引擎回報無資料），以 legacy 中性基準 50 計分"
            )

        if data.get("regulatory_status") in ("DISPOSITION", "WARNING", "DATA_UNAVAILABLE"):
            dim2_score = 15.0 if data["regulatory_status"] == "DISPOSITION" else None
            veto_reasons.append({
                "DISPOSITION": "公告處置期間不新增部位",
                "WARNING": "注意股票僅供觀察",
                "DATA_UNAVAILABLE": "當日監管清單未能確認",
            }[data["regulatory_status"]])
        elif disposal_tier is None:
            dim2_score = None
        elif disposal_tier >= 2:
            dim2_score = 15.0
            veto_reasons.append("二次處置，暫停新增部位。撮合與預收條件以原公告為準")
        elif is_disposed and days_rem is not None and days_rem <= 2:
            # 處置股即將出關：必須有真實 30 分鐘微結構才算倒貨指數
            if di_30 is None:
                dim2_score = None
                verdicts.append("【處置即將出關·30 分鐘逐筆資料不可用，無法判定倒貨指數】")
            elif di_30 >= 0.60:
                dim2_score = 25.0
                veto_reasons.append(f"處置即將出關但倒貨指數高達 {di_30:.2f} (>=0.60)，面臨巨量拋壓假突破")
            elif 0.0 < di_30 <= 0.25:
                dim2_score = 85.0
                verdicts.append("【處置即將出關·換手真突破接力噴發動能確立】")
            else:
                dim2_score = 45.0
                verdicts.append("【處置即將出關·量能溫和換手中】")
        elif disposal_tier == 1:
            dim2_score = 40.0
            verdicts.append("【第一次處置，實際撮合頻率以公告為準】")
        else:
            dim2_score = 50.0

        # ----------------------------------------------------------------------
        # Dim 3: 分點與主力穿透 (地緣分點, 合謀網絡, TDCC千張大戶, 常勝券商)
        # ----------------------------------------------------------------------
        is_geo_accumulating = bool(data.get("is_geo_accumulating", False))
        syndicate_score = _num(data.get("syndicate_score"))
        is_syndicate_pumping = bool(
            data.get("is_syndicate_pumping", False)
            or (syndicate_score is not None and syndicate_score >= 70.0)
        )
        tdcc_whale_change_pct = _num(data.get("tdcc_whale_change_pct"))
        if tdcc_whale_change_pct is None:
            tdcc_whale_change_pct = _num(data.get("whale_pct_weekly_change"))
        top_broker_win_rate = _num(data.get("top_broker_win_rate"))
        has_trap = bool(data.get("has_contrarian_trap", False))

        dim3_score = 50.0
        if is_geo_accumulating:
            dim3_score += 20.0
            verdicts.append("【地緣分點異常急買·內部人 15km 內暗中吸籌】")
        if is_syndicate_pumping:
            dim3_score += 15.0
            verdicts.append("【做手集團合謀拉抬·多帳戶協同點火】")
        if tdcc_whale_change_pct is not None and tdcc_whale_change_pct >= 0.50:
            dim3_score += 10.0
            verdicts.append(f"【集保千張大戶持股單週激增 +{tdcc_whale_change_pct:.2f}%】")
        if top_broker_win_rate is not None and top_broker_win_rate >= 65.0:
            dim3_score += 15.0
            verdicts.append(f"【常勝分點高勝率背書·波段勝率高達 {top_broker_win_rate:.1f}%】")
        elif has_trap and top_broker_win_rate is not None and top_broker_win_rate <= 38.0:
            dim3_score -= 10.0
            verdicts.append("【反指標套牢分點聚集·警惕散戶接刀多殺多】")
        dim3_score = float(np.clip(dim3_score, 0.0, 100.0))

        # ----------------------------------------------------------------------
        # Dim 4: 信用槓桿踩踏 (融資斷頭階梯, 股東會融券逼空)
        # ----------------------------------------------------------------------
        mmr_status = _str_or_empty(data.get("mmr_status"))
        true_squeeze_index = _num(data.get("true_squeeze_index"))
        mandatory_recall_days = _int_or_none(data.get("mandatory_recall_days"))
        margin_util = _num(data.get("margin_utilization_pct"))

        dim4_score = 50.0
        if "mmr_status" not in data:
            # legacy：呼叫端未提供 Dim4 輸入。明示而非默默以 50 參與加權。
            imputed_dims.append("dim4_credit_margin_squeeze")
            verdicts.append(
                "DATA_PROVENANCE: Dim4 融資資料未由呼叫端提供（非引擎回報無資料），以 legacy 中性基準 50 計分"
            )
        elif not mmr_status or mmr_status in ("DATA_UNAVAILABLE", "UNAVAILABLE"):
            # 引擎明確回報「無融資資料」時，不得以 50 分中性值參與加權。
            # (AUDIT 2026-10-18: 舊碼只認 LIQUIDATION_CASCADE / MARGIN_CALL_WARNING，
            #  其餘狀態一律 50，讓無資料的標的看起來「剛好中性」。)
            dim4_score = None
            veto_reasons.append("DATA_UNAVAILABLE: 融資維持率引擎回報無資料，Dim4 不參與評分")
        elif mmr_status == "LIQUIDATION_CASCADE":
            dim4_score = 85.0  # 融資斷頭洗淨後的超跌黃金坑
            verdicts.append("【散戶融資大斷頭·籌碼洗淨浮額沉澱買點】")
        elif mmr_status == "MARGIN_CALL_WARNING":
            dim4_score = 30.0
            verdicts.append("【逼近 130% 融資追繳線·隨時有斷頭賣壓】")
        squeeze_signal = true_squeeze_index is not None and true_squeeze_index >= 75.0
        recall_signal = (
            mandatory_recall_days is not None and 0 < mandatory_recall_days <= 10
            and margin_util is not None and margin_util >= 20.0
        )
        if dim4_score is not None and (squeeze_signal or recall_signal):
            dim4_score = max(dim4_score, 90.0)
            squeeze_txt = f"{true_squeeze_index:.1f}" if true_squeeze_index is not None else "N/A"
            recall_txt = str(mandatory_recall_days) if mandatory_recall_days is not None else "N/A"
            verdicts.append(f"【真·逼空指數高達 {squeeze_txt} (強制回補剩餘 {recall_txt} 日)·融券無差別踩踏軋空】")
        if dim4_score is not None:
            dim4_score = float(np.clip(dim4_score, 0.0, 100.0))

        # ----------------------------------------------------------------------
        # Dim 5: 衍生品、被動資金與宏觀期貨 (CBAS, 千億ETF, 週選, 期交所大額未平倉)
        # ----------------------------------------------------------------------
        cb_near_130 = bool(data.get("cb_near_130_target", data.get("cb_near_130", False)))
        etf_passive_flow_days = _num(data.get("etf_passive_flow_days"))
        foreign_tx_net_oi = _int_or_none(data.get("foreign_tx_net_oi"))
        macro_bias = _str_or_empty(data.get("macro_bias"))

        dim5_score = 50.0
        if cb_near_130:
            dim5_score += 15.0
            verdicts.append("【可轉債逼近 130 元強贖門檻·主力具強烈拉抬達標誘因】")
        if etf_passive_flow_days is not None and etf_passive_flow_days >= 3.0:
            dim5_score += 20.0
            verdicts.append(f"【千億高股息 ETF 預估被動買盤佔 ADV {etf_passive_flow_days:.1f} 天·確定性推升】")
        if foreign_tx_net_oi is not None and foreign_tx_net_oi <= -35000:
            dim5_score -= 15.0
            verdicts.append(f"【期交所外資期貨淨空單高達 {abs(foreign_tx_net_oi):,} 口·宏觀壓制沉重】")
        elif foreign_tx_net_oi is not None and foreign_tx_net_oi >= 5000:
            dim5_score += 15.0
            verdicts.append(f"【期交所外資期貨淨多單 +{foreign_tx_net_oi:,} 口·宏觀多頭共振】")
        dim5_score = float(np.clip(dim5_score, 0.0, 100.0))

        # ----------------------------------------------------------------------
        # Dim 6: 基本面與波段拍賣 (營收, 威科夫, 因果MACD, 形態學, AVWAP, 共識, 題材, 事件, 河流圖, 黑馬)
        # ----------------------------------------------------------------------
        revenue_mom_yoy_high = bool(data.get("revenue_mom_yoy_high", False))
        wyckoff_spring = bool(data.get("wyckoff_spring", False))
        macd_golden_cross = bool(data.get("macd_golden_cross", False))
        pattern_name = _str_or_empty(data.get("pattern_name"))
        pattern_quality = _num(data.get("pattern_quality"))
        pattern_confirmed = bool(data.get("pattern_confirmed", False))
        ttm_squeeze_fired = bool(data.get("ttm_squeeze_fired", False))
        avwap_breakout = bool(data.get("avwap_breakout", False))
        analyst_surprise = _str_or_empty(data.get("analyst_surprise"))
        analyst_upside_pct = _num(data.get("analyst_upside_pct"))
        theme_name = _str_or_empty(data.get("theme_name"))
        event_status = _str_or_empty(data.get("event_status"))
        pe_band_position = _num(data.get("pe_band_position"))
        darkhorse_tier = _str_or_empty(data.get("darkhorse_tier"))
        dividend_yield = _num(data.get("dividend_yield"))
        volume_anchor_hold = bool(data.get("volume_anchor_hold", False))

        dim6_score = 50.0
        if revenue_mom_yoy_high:
            dim6_score += 12.0
            verdicts.append("【單月營收創歷史新高·PEAD 盈餘漂移爆發動能】")
        if wyckoff_spring:
            dim6_score += 12.0
            verdicts.append("【威科夫 Phase C Spring 破底翻·空頭陷阱吸籌確立】")
        if macd_golden_cross:
            dim6_score += 8.0
            verdicts.append("【因果 MACD 零軸上突破·趨勢主升浪啟動】")
        if pattern_confirmed and pattern_quality is not None and pattern_quality >= 60.0:
            dim6_score += 15.0
            verdicts.append(f"【{pattern_name}·形態質量 {pattern_quality:.0f}分 突破確立】")
        elif pattern_name and pattern_quality is not None and pattern_quality >= 75.0:
            dim6_score += 6.0
            verdicts.append(f"【{pattern_name}·蓄勢構建中 (質量 {pattern_quality:.0f}分)】")
        if ttm_squeeze_fired:
            dim6_score += 5.0
            verdicts.append("【TTM Squeeze 能量擠壓釋放·波動率爆發】")
        if avwap_breakout:
            dim6_score += 8.0
            verdicts.append("【機構主力成本 AVWAP 突破·站上主力成本防守線】")
        if volume_anchor_hold:
            dim6_score += 5.0
            verdicts.append("【成交量密集換手籌碼牆·大戶密集區支撐守穩】")
        if analyst_surprise == "BIG_BEAT":
            dim6_score += 8.0
            _upside_txt = f"·目標價潛在空間 +{analyst_upside_pct:.1f}%" if analyst_upside_pct is not None else ""
            verdicts.append(f"【法人營收預期差爆發 BIG_BEAT{_upside_txt}】")
        elif analyst_surprise == "BEAT":
            dim6_score += 4.0
            _upside_txt = f"·目標價潛在空間 +{analyst_upside_pct:.1f}%" if analyst_upside_pct is not None else ""
            verdicts.append(f"【法人營收優於預期 BEAT{_upside_txt}】")
        if theme_name:
            verdicts.append(f"【{theme_name} 核心概念題材·供應鏈主力聚焦點】")
        if event_status == "PRE_EVENT_DRIFT":
            dim6_score += 8.0
            verdicts.append("【法說會重大事件日曆窗口·主力提前卡位營運指引】")
        elif event_status == "IMMINENT_RISK":
            verdicts.append("【未來 3 日內召開法說會·重大指引二元波動，禁止市價追高】")
        if pe_band_position is not None and pe_band_position <= 25.0:
            dim6_score += 8.0
            verdicts.append(f"【歷史本益比河流圖低估帶 (分位 {pe_band_position:.0f}%)·高度安全邊際】")
        if darkhorse_tier in ("S", "A"):
            dim6_score += 10.0
            verdicts.append(f"【黑馬起漲動能爆發 (評級 {darkhorse_tier})·低檔出量突破均線糾結帶】")
        if dividend_yield is not None and dividend_yield >= 6.0:
            dim6_score += 6.0
            verdicts.append(f"【現金殖利率高達 {dividend_yield:.1f}%·高股息買盤強力護城河】")

        dim6_score = float(np.clip(dim6_score, 0.0, 100.0))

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

        # 2. 地緣主力 + 籌碼洗淨/軋空乘數
        if is_geo_accumulating and (
            (true_squeeze_index is not None and true_squeeze_index >= 75.0)
            or mmr_status == "LIQUIDATION_CASCADE"
        ):
            boost *= 1.40
            boosters["GEO_SQUEEZE_RESONANCE_BOOST"] = 1.40

        # 3. 基本面新高 + 微觀 OFI 點火乘數
        if revenue_mom_yoy_high and ofi_norm is not None and ofi_norm >= 0.50:
            boost *= 1.25
            boosters["FUNDAMENTAL_OFI_IGNITION_BOOST"] = 1.25

        # 4. 技術分析三大體系三位一體共振乘數 (形態突破 + 威科夫吸籌 + 因果 MACD)
        if (
            (pattern_confirmed or (pattern_quality is not None and pattern_quality >= 70.0))
            and wyckoff_spring and macd_golden_cross
        ):
            boost *= 1.20
            boosters["TECHNICAL_TRIFECTA_BOOST"] = 1.20
            verdicts.append("【技術分析三大體系共振·形態X拍賣X動能三位一體爆發】")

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
            verdicts.append("【法人全景共振·機構成本突破X預期差爆發X營收創高】")

        # 6. 黑馬出量起漲乘數 (黑馬起漲 + 形態確認 + OFI買盤)
        if (
            darkhorse_tier in ("S", "A")
            and (pattern_confirmed or (pattern_quality is not None and pattern_quality >= 70.0))
            and ofi_norm is not None and ofi_norm >= 0.30
        ):
            boost *= 1.20
            boosters["DARKHORSE_VOLUME_BREAKOUT_BOOST"] = 1.20
            verdicts.append("【黑馬突破爆發共振·低檔黑馬X微觀OFI買壓X形態確認】")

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
        if available_dims:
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
        is_veto = len(veto_reasons) > 0 or (risk_mul <= 0.0)
        action = "AVOID_HOLD"
        target_pos = 0.0

        if not is_veto:
            if final_pss >= 85.0:
                action = "ALPHA_CONVICTION_BUY"
                target_pos = round(0.20 * risk_mul, 3)  # 單一標的最高上限 20%
            elif true_squeeze_index is not None and true_squeeze_index >= 80.0:
                action = "SQUEEZE_LONG"
                target_pos = round(0.15 * risk_mul, 3)
            elif final_pss >= 70.0:
                action = "TACTICAL_BUY"
                target_pos = round(0.10 * risk_mul, 3)

        # 載體建議 (若有活躍個股期且價位足夠，優先走 SSF 享 0.002% 稅率)
        has_ssf = bool(data.get("has_ssf", False))
        if has_ssf and current_price >= 100.0:
            carrier = "SSF"
        elif target_pos > 0.0 and (current_price * 1000 > 500_000):  # 高價股若資金受限走零股
            carrier = "ODD_LOT"
        else:
            carrier = "ROUND_LOT"

        # 特種作戰部隊調度閉環 (Tactical Operations Command)
        is_flow_veto = bool(
            vpin_val is not None and ofi_norm is not None
            and (vpin_val >= 0.45 or (vpin_val > 0.38 and ofi_norm < -0.30))
        )
        flow_veto_msg = (
            f"VPIN 毒性高達 {vpin_val:.2f} 且盤口賣壓失衡 (OFI={ofi_norm:+.2f})，觸發知情交易逆向選擇風控"
            if is_flow_veto else ""
        )
        tactical_ops: Dict[str, Any] = {
            "direct_attack": {
                "action": action,
                "target_position_pct": target_pos,
                "carrier": carrier,
                "friction_advantage": "0.002% 期交稅 (節省 85% 現貨摩擦力)" if carrier == "SSF" else "0.3% 證券交易稅"
            },
            "vpin_toxicity": vpin_val,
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
                **(data.get("_pit") or {}),
                "unavailable_dims": list(unavailable_dims),
                "pit_excluded_engines": list(data.get("_pit_excluded_engines") or []),
            },
            engine_health_gate=health_gate,
        )
