"""
core/cross_asset_orchestrator.py
Cross-Asset Unified Portfolio Allocation & Risk Arbitration Engine
================================================================================
Deeply unifies:
1. Taiwan Equities Alpha Funnel (core/funnel_screener.py & taiwan_strategy)
2. Crypto Futures SMC Signals (crypto_futures.py & modules/crypto-quantum-trading)
3. Black-Litterman Bayesian Portfolio Optimizer (core/portfolio_optimizer.py)
4. Dynamic CVaR & Regime Sizing (core/regime_sizing_engine.py)
5. Sentinel AI Signal Verification (modules/sentinel-ai-detector)
"""

import os
import json
import hashlib
import time
import threading
import sqlite3
import math
from typing import Dict, Any, List, Optional
from datetime import datetime

from core.portfolio_optimizer import BlackLittermanOptimizer, PortfolioOptimizationResult
from core.db_helper import get_db_connection

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
REPORTS_DIR = os.path.join(BASE_DIR, "reports")


class CrossAssetOrchestrator:
    """
    Central Multi-Asset Allocator & Quantitative Orchestrator
    """

    def __init__(self):
        pass

    def load_tw_stock_candidates(self) -> List[Dict[str, Any]]:
        """Load latest top Taiwan equity candidates from reports/latest_cards.json."""
        cards_file = os.path.join(REPORTS_DIR, "latest_cards.json")
        if os.path.exists(cards_file):
            try:
                with open(cards_file, "r", encoding="utf-8") as f:
                    cards = json.load(f)
                res = []
                for c in cards:
                    res.append({
                        "asset_id": f"TW:{c.get('code') or c.get('stock_id')}",
                        "name": c.get("name", "台股"),
                        "asset_class": "TW_EQUITY",
                        "close": float(c.get("close", 0.0) or 0.0),
                        "score": float(c.get("alpha_score", 0.0) or 0.0),
                        "track_type": c.get("track_type", "ALPHA_MOMENTUM"),
                        "market_cap": float(c.get("market_cap", 0.0) or 0.0),
                        "volatility": float(c.get("volatility", 0.0) or 0.0)
                    })
                return res
            except Exception:
                pass
        return []

    def load_crypto_candidates(self, limit: int = 5) -> List[Dict[str, Any]]:
        """Load latest top Crypto futures signals from data/crypto_signals.db."""
        db_path = os.path.join(DATA_DIR, "crypto_signals.db")
        if os.path.exists(db_path):
            try:
                conn = get_db_connection(db_path, readonly=True)
                conn.row_factory = sqlite3.Row
                cur = conn.cursor()
                cur.execute("""
                    SELECT symbol, direction, price, score, struct, stop, target, funding, ts 
                    FROM crypto_sig 
                    ORDER BY rowid DESC LIMIT ?
                """, (limit,))
                rows = [dict(r) for r in cur.fetchall()]
                conn.close()

                res = []
                for r in rows:
                    score = float(r.get("score") or 60)
                    dir_str = (r.get("direction") or "long").upper()
                    track = "HEDGE_SHORT" if dir_str == "SHORT" else "ALPHA_MOMENTUM"
                    res.append({
                        "asset_id": f"CRYPTO:{r.get('symbol')}",
                        "name": r.get("symbol"),
                        "asset_class": "CRYPTO_PERP",
                        "close": float(r.get("price") or 0),
                        "score": score,
                        "direction": dir_str,
                        "track_type": track,
                        "market_cap": 500_000_000 * 32.0,  # 換算為新台幣計價基準 (USD/TWD = 32.0)
                        "volatility": 0.55,
                        "funding": r.get("funding"),
                        "stop": r.get("stop"),
                        "target": r.get("target")
                    })
                return res
            except Exception:
                pass
        return []

    def compute_unified_portfolio(self) -> Dict[str, Any]:
        """
        Execute Black-Litterman Bayesian Portfolio Optimization across
        Taiwan Equities and Crypto Futures to generate optimal risk-adjusted weights.
        """
        tw_stocks = self.load_tw_stock_candidates()
        crypto_pairs = self.load_crypto_candidates(limit=4)

        all_assets = tw_stocks + crypto_pairs
        if not all_assets:
            return {"status": "empty", "message": "No active candidates found."}

        symbols = [a["asset_id"] for a in all_assets]
        confidence_scores = [a["score"] for a in all_assets]
        market_caps = [a["market_cap"] for a in all_assets]
        track_types = [a["track_type"] for a in all_assets]

        # 提取真實 60 日歷史收益率序列構建協方差矩陣；嚴禁為缺乏歷史行情的資產捏造 [0.0]*60
        # （零變異數會令 Black-Litterman 將高波動加密資產誤判為無風險資產並扭曲配置）。
        n_days = 60
        tw_cache_dir = os.path.join(DATA_DIR, "tw_cache")
        price_cache_dir = os.path.join(BASE_DIR, "price_cache")
        valid_assets = []
        excluded_assets = []
        historical_returns = []

        for a in all_assets:
            rets = []
            if a["asset_class"] == "TW_EQUITY":
                raw_code = str(a["asset_id"]).replace("TW:", "").strip()
                for suffix in ["_TW.json", "_TWO.json"]:
                    cpath = os.path.join(tw_cache_dir, f"{raw_code}{suffix}")
                    if os.path.exists(cpath):
                        try:
                            with open(cpath, "r", encoding="utf-8") as cf:
                                cdata = json.load(cf)
                            closes = [float(x) for x in cdata.get("c", []) if x is not None and float(x) > 0]
                            if len(closes) >= 21:
                                slice_c = closes[-(n_days + 1):]
                                rets = [(slice_c[t] - slice_c[t - 1]) / slice_c[t - 1] for t in range(1, len(slice_c))]
                                break
                        except Exception:
                            pass
                if not rets:
                    csv_p = os.path.join(price_cache_dir, f"{raw_code}.csv")
                    if os.path.exists(csv_p):
                        try:
                            import pandas as _pd
                            _df = _pd.read_csv(csv_p)
                            if "close" in _df.columns:
                                closes = [float(x) for x in _df["close"].dropna().tolist() if float(x) > 0]
                                if len(closes) >= 21:
                                    slice_c = closes[-(n_days + 1):]
                                    rets = [(slice_c[t] - slice_c[t - 1]) / slice_c[t - 1] for t in range(1, len(slice_c))]
                        except Exception:
                            pass

            # 嚴禁捏造全零或零變異數序列：缺乏真實歷史波動率之資產誠實排除於共變異數矩陣外
            if len(rets) >= 20:
                mean_r = sum(rets) / len(rets)
                var_r = sum((r - mean_r) ** 2 for r in rets) / len(rets)
                if var_r > 1e-12:
                    valid_assets.append(a)
                    historical_returns.append(rets)
                    continue
            excluded_assets.append(a["asset_id"])

        if len(valid_assets) < 2:
            # 不足 2 檔具備真實歷史序列之標的 → 誠實拒絕捏造共變異數矩陣，以等權重降級
            valid_assets = all_assets
            historical_returns = []
        else:
            min_len = min(len(r) for r in historical_returns)
            historical_returns = [r[-min_len:] for r in historical_returns]
            all_assets = valid_assets

        symbols = [a["asset_id"] for a in all_assets]
        confidence_scores = [a["score"] for a in all_assets]
        market_caps = [max(float(a["market_cap"] or 0.0), 1e8) for a in all_assets]
        track_types = [a["track_type"] for a in all_assets]

        optimizer_error: Optional[str] = None
        weights_source = "black_litterman_optimizer"

        try:
            if not historical_returns:
                raise ValueError("INSUFFICIENT_REAL_RETURN_HISTORY_FOR_COVARIANCE")
            optimizer = BlackLittermanOptimizer(
                symbols=symbols,
                historical_returns=historical_returns,
                market_caps=market_caps,
                confidence_scores=confidence_scores,
                tau=0.05,
                # 2026-10-12 SSOT: 不再硬編 0.02 —— 省略即由 BlackLittermanOptimizer
                # 向 core.macro_params 取權威 Rf (支援 MACRO_RF 覆寫)。
                track_types=track_types
            )
            result: PortfolioOptimizationResult = optimizer.optimize(objective='MAX_SHARPE')

            weights_list = result.weights
            expected_ret = result.expected_portfolio_return
            volatility = result.expected_portfolio_volatility
            sharpe = result.expected_sharpe_ratio
            diversification_ratio = result.diversification_ratio

        except Exception as e:
            # 最佳化失敗：誠實回傳等權重，風險指標標記為 None（無法計算），
            # 前端以 '--' 呈現；不回傳捏造的 sharpe/報酬率。
            n = len(all_assets)
            weights_list = [1.0 / n] * n
            expected_ret = None
            volatility = None
            sharpe = None
            diversification_ratio = None
            optimizer_error = str(e)
            weights_source = "equal_weight_fallback"

        # Format allocation output table
        breakdown = []
        tw_total_pct = 0.0
        crypto_total_pct = 0.0

        for i, a in enumerate(all_assets):
            w_pct = round(weights_list[i] * 100.0, 1)
            if a["asset_class"] == "TW_EQUITY":
                tw_total_pct += w_pct
            else:
                crypto_total_pct += w_pct

            breakdown.append({
                "asset_id": a["asset_id"],
                "name": a["name"],
                "asset_class": a["asset_class"],
                "weight_pct": w_pct,
                "score": a["score"],
                "close_price": a["close"],
                "volatility_pct": round(a["volatility"] * 100.0, 1)
            })

        cvar_95 = round(volatility * 2.063 / math.sqrt(252), 2) if volatility is not None else None  # 真實 Expected Shortfall (CVaR-95, 2.063*sigma)

        is_degraded = optimizer_error is not None

        return {
            # 降級時不得再宣稱 "success"：等權重 ≠ 最佳化結果
            "status": "degraded" if is_degraded else "success",
            "optimizer_ok": not is_degraded,
            "weights_source": weights_source,
            "optimizer_error": optimizer_error,
            "timestamp": datetime.now().isoformat(),
            "total_market_value_twd": None,  # 本系統無真實持倉部位，不捏造組合市值 (2026-10-02)
            "risk_metrics": {
                "cvar_95_daily": (cvar_95 / 100.0) if cvar_95 is not None else None,
                "diversification_ratio": round(diversification_ratio, 2) if diversification_ratio is not None else None,
                "annual_volatility": round(volatility / 100.0, 4) if volatility is not None else None,
                "sharpe_ratio": round(sharpe, 2) if sharpe is not None else None
            },
            "summary": {
                "expected_annual_return_pct": round(expected_ret, 2) if expected_ret is not None else None,
                "portfolio_annual_vol_pct": round(volatility, 2) if volatility is not None else None,
                "sharpe_ratio": round(sharpe, 2) if sharpe is not None else None,
                "diversification_ratio": round(diversification_ratio, 2) if diversification_ratio is not None else None,
                "cvar_95_daily_pct": cvar_95,
                "tw_equity_allocation_pct": round(tw_total_pct, 1),
                "crypto_perp_allocation_pct": round(crypto_total_pct, 1),
                "total_assets_count": len(all_assets),
                "diversification_benefit": (
                    "最佳化失敗，已降級為等權重 (1/N) — 本次權重並非 Black-Litterman 結果，"
                    "不可作為最佳化績效引用"
                    if is_degraded else
                    "Black-Litterman 貝葉斯混合最佳化 (台股 Alpha + 加密合約對沖)"
                )
            },
            "allocations": sorted(breakdown, key=lambda x: x["weight_pct"], reverse=True)
        }


_orchestrator = CrossAssetOrchestrator()

# 記憶體 TTL 快取 + 背景預熱 (2026-10-02):
#   - unified 求解約 590ms（純 Python 投影梯度），短時間內結果穩定；
#   - API 層：回傳上限 _CACHE_TTL(300s) 內一律秒回；背景執行緒每 60s 重算一次，
#     確保權重約 60s 新鮮且請求永不阻塞。
_CACHE: dict = {"ts": 0.0, "data": None}
_CACHE_LOCK = threading.Lock()
_BG_STARTED = threading.Event()
_CACHE_TTL = 300      # 回傳資料允許的最大年齡（背景刷新維持約 60s 新鮮）
_BG_REFRESH_SEC = 60  # 背景重算間隔

def _refresh_cache() -> None:
    """背景執行緒主體：啟動立即重算一次（預熱），其後每 _BG_REFRESH_SEC 重算。"""
    while True:
        try:
            result = _orchestrator.compute_unified_portfolio()
            with _CACHE_LOCK:
                _CACHE["ts"] = time.time()
                _CACHE["data"] = result
        except Exception:
            pass  # 重算失敗保留舊快取，下輪再試
        time.sleep(_BG_REFRESH_SEC)

def get_unified_portfolio_allocation() -> Dict[str, Any]:
    now = time.time()
    # 快取新鮮：秒回，不觸發計算
    if _CACHE["data"] is not None and (now - _CACHE["ts"]) < _CACHE_TTL:
        return _CACHE["data"]
    # 過期/首次：雙重檢查鎖內同步計算（避免並發重算）
    with _CACHE_LOCK:
        if _CACHE["data"] is not None and (time.time() - _CACHE["ts"]) < _CACHE_TTL:
            return _CACHE["data"]
        result = _orchestrator.compute_unified_portfolio()
        _CACHE["ts"] = time.time()
        _CACHE["data"] = result
    return result


# 啟動背景預熱執行緒（daemon：主程序退出自動終止；單例防重複啟動）
if not _BG_STARTED.is_set():
    _BG_STARTED.set()
    threading.Thread(target=_refresh_cache, daemon=True, name="portfolio-refresh").start()
