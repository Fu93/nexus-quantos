# -*- coding: utf-8 -*-
"""
api/routers/signals.py
Quant signals, trade execution, walk-forward, factor research, and crypto signals.
Zero-emoji compliant.
"""
import os
import sys
import json
import time
import math
import asyncio
import logging
import threading
from datetime import datetime, date as _date
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple

from fastapi import APIRouter
from api.database import db_query
from core.paths import STRATEGY_DB_PATH, DAILY_SCAN_DIR, PRICE_CACHE_DIR

logger = logging.getLogger("twquant.api")
router = APIRouter(tags=["signals"])

_MIN_IC_DATES = 5
_MIN_IC_STOCKS = 10
_IC_HORIZON = 5

_FACTORS_CACHE = {"ts": 0.0, "result": None}
_FACTORS_TTL = 300

_WALKWOFOR_CACHE = {"ts": 0.0, "result": None}
_WALKWOFOR_TTL = 600

_performance_cache = None
_performance_cache_mtime = None

#: 2026-10-21 (靜默失效 BUILD): 下列狀態讓「讀取失敗」與「真的沒有資料」在回應上
#:   可以區分。舊碼這些路徑全部 `except Exception: pass`，失敗一律退化成乾淨的空值/
#:   預設值，前端因此只能顯示「今日無訊號」「尚無記錄」。
_SIGNAL_CACHE_STATE = {"status": "OK", "reason": None}
_ML_CAPABILITY_STATE = {"status": "UNAVAILABLE", "reason": "NOT_PROBED"}
_MACD_PERSIST_STATE = {"status": "MISSING", "reason": None}
_FACTOR_SNAPSHOT_STATE = {"source": None, "fallback_reason": None}
_PRICE_COVERAGE_STATE = {"requested": 0, "loaded": 0, "skipped": []}


def _ml_enhanced_available() -> bool:
    """ML 推論能力是否真的可用（模型檔存在不代表 xgboost 可載入）。

    2026-10-21: 探測失敗不再只是回 False（等於「能力不存在」），而是同步寫入
    _ML_CAPABILITY_STATE，讓 /api/signals 的回應能區分「未載入」與「探測壞掉」。
    """
    try:
        from taiwan_strategy.ml.alpha_model import model_capability
        cap = model_capability() or {}
        _ML_CAPABILITY_STATE["status"] = "OK" if cap.get("available") else "UNAVAILABLE"
        _ML_CAPABILITY_STATE["reason"] = cap.get("reason") or cap.get("status")
        return bool(cap.get("available"))
    except Exception as exc:
        _ML_CAPABILITY_STATE["status"] = "ERROR"
        _ML_CAPABILITY_STATE["reason"] = f"{type(exc).__name__}: {exc}"
        logger.warning("[signals] ML 能力探測失敗: %s: %s", type(exc).__name__, exc)
        return False


def _load_latest_short_signals():
    from core.trading_calendar import previous_trading_day

    _SIGNAL_CACHE_STATE["status"] = "OK"
    _SIGNAL_CACHE_STATE["reason"] = None

    scan_dir = DAILY_SCAN_DIR
    files = sorted(scan_dir.glob("daily_short_signals_*.csv"), reverse=True) if scan_dir.exists() else []

    if not files:
        repo_root = Path(__file__).resolve().parent.parent.parent
        cards_file = repo_root / "reports" / "latest_cards.json"
        if cards_file.exists():
            try:
                with open(cards_file, "r", encoding="utf-8") as f:
                    cards = json.load(f)
                signals = []
                ml_enhanced_available = _ml_enhanced_available()
                for c in cards:
                    code = str(c.get("code") or c.get("stock_id") or "")
                    name = str(c.get("name") or "")
                    score = float(c.get("alpha_score", 0.0) or 0.0)
                    close_p = float(c.get("close", 0) or 0)
                    dc = c.get("decision_card") or {}
                    real_conf = float(dc.get("confidence") or score)
                    dims = dc.get("dimensions") or []

                    def _dim_score(keyword, default=0.0):
                        for d in dims:
                            if keyword in str(d.get("name", "")):
                                try:
                                    return float(d.get("score"))
                                except Exception:
                                    return default
                        return default

                    val_score = _dim_score("Valuation", 0.0)
                    fund_score = _dim_score("基本面", score) or score
                    tech_score = _dim_score("技術", score) or score
                    action = str(dc.get("action", "") or "")
                    is_short = ("放空" in action) or ("做空" in action) or ("short" in action.lower())
                    # 2026-10-18 修復(AUDIT A-15): 舊碼固定 supertrend_dir=1，前端永遠顯示「多頭」。
                    #   改讀卡片真實值；缺值回 None（前端顯示「未取得」），不偽造方向。
                    raw_card = dc.get("raw_data") or {}
                    st_dir = dc.get("supertrend_dir")
                    if st_dir is None:
                        st_dir = raw_card.get("supertrend_dir")
                    if st_dir is not None:
                        try:
                            st_dir = int(float(st_dir))
                        except (TypeError, ValueError):
                            st_dir = None
                    # 2026-10-21: 卡片是 UnifiedAssetEngine 的輸出；把它的可用性狀態一併帶進
                    #   訊號面板，否則「引擎 fail-closed」在畫面上與「正常卡片」完全一樣。
                    engine_health = raw_card.get("engine_health") or {}
                    data_status = raw_card.get("data_status") or {}
                    signals.append({
                        "stock_id": f"{code} {name}".strip() if name else code,
                        "fund_score": fund_score,
                        "score": score,
                        "confidence": real_conf,
                        "confidence_effective": real_conf,
                        "direction": "SHORT" if is_short else "LONG",
                        "short": -1 if is_short else 1,
                        "tech_reason": f"量化多因子精選 ({c.get('track_type', 'ALPHA')})",
                        "valuation_position": str(val_score),
                        "signal_details": {
                            "close": close_p,
                            "fund_score": fund_score,
                            "supertrend_dir": st_dir,
                            "ml_enhanced": ml_enhanced_available,
                            "tech_score": tech_score,
                            "regime_label": raw_card.get("regime_label"),
                            "regime_multiplier": raw_card.get("regime_multiplier"),
                            "plan_status": raw_card.get("plan_status"),
                            "engine_health": engine_health,
                            "data_status": data_status,
                        },
                    })
                # 2026-10-11 修復(P2-7, 深度審計): 舊碼硬編碼 return signals, "2026-09-27", False，
                #   使 latest_cards.json（實測為活路徑）永遠回報同一個掃描日且 is_stale 恆為 False
                #   → 前端永遠看不到「快照已過期」。改由檔案 mtime 推導真實掃描日，並與下方 CSV
                #   路徑採同一 previous_trading_day 新鮮度判準。
                scan_date_iso = datetime.fromtimestamp(cards_file.stat().st_mtime).strftime("%Y-%m-%d")
                try:
                    is_stale_cards = _date.fromisoformat(scan_date_iso) < previous_trading_day(_date.today())
                except Exception as exc:
                    # 無法判定新鮮度時不得宣稱最新（fail closed：標成過期）。
                    is_stale_cards = True
                    _SIGNAL_CACHE_STATE["status"] = "STALE_CHECK_ERROR"
                    _SIGNAL_CACHE_STATE["reason"] = f"{type(exc).__name__}: {exc}"
                return signals, scan_date_iso, is_stale_cards
            except Exception as exc:
                # 卡片解析失敗時改走 CSV 路徑（真實資料仍在），但必須記下這次失敗：
                # 否則「卡片損毀」與「根本沒有卡片」在回應上完全一樣。
                _SIGNAL_CACHE_STATE["status"] = "CARDS_PARSE_ERROR"
                _SIGNAL_CACHE_STATE["reason"] = f"{type(exc).__name__}: {exc}"
                logger.warning("[signals] latest_cards.json 解析失敗，改走 CSV: %s: %s",
                               type(exc).__name__, exc)
        return None, None, False

    latest = files[0]
    scan_date = latest.stem.split("_")[-1]
    try:
        scan_date_iso = f"{scan_date[:4]}-{scan_date[4:6]}-{scan_date[6:8]}"
    except Exception:
        scan_date_iso = None

    try:
        import pandas as pd
        df = pd.read_csv(latest, encoding="utf-8-sig")
    except Exception:
        try:
            import pandas as pd
            df = pd.read_csv(latest, encoding="utf-8")
        except Exception as exc:
            # 回傳 None 代表「快取不可用」→ 端點改跑即時掃描，但失敗原因必須跟著回應走。
            _SIGNAL_CACHE_STATE["status"] = "SCAN_CSV_READ_ERROR"
            _SIGNAL_CACHE_STATE["reason"] = f"{type(exc).__name__}: {exc}"
            logger.warning("[signals] 掃描快取讀取失敗 %s: %s: %s", latest, type(exc).__name__, exc)
            return None, scan_date_iso, False
    if df is None or df.empty:
        return [], scan_date_iso, False

    def _finite_float_or_none(val):
        if val is None:
            return None
        try:
            fv = float(val)
            return fv if math.isfinite(fv) else None
        except (TypeError, ValueError):
            return None

    def _clean_str_or_empty(val):
        if val is None:
            return ""
        try:
            if isinstance(val, float) and math.isnan(val):
                return ""
        except (TypeError, ValueError):
            pass
        s = str(val).strip()
        return "" if s.lower() == "nan" else s

    signals = []
    for _, r in df.iterrows():
        short_raw = _finite_float_or_none(r.get("short"))
        short_val = int(short_raw) if short_raw is not None else None
        mid_raw = _finite_float_or_none(r.get("mid"))
        long_raw = _finite_float_or_none(r.get("long"))
        dir_raw = _clean_str_or_empty(r.get("direction")).upper()
        if dir_raw in ("LONG", "SHORT", "NEUTRAL"):
            direction_val = dir_raw
        elif short_val == -1 or (mid_raw is not None and mid_raw < 0) or (long_raw is not None and long_raw < 0):
            direction_val = "SHORT"
        elif short_val == 1 or (mid_raw is not None and mid_raw > 0) or (long_raw is not None and long_raw > 0):
            direction_val = "LONG"
        else:
            direction_val = None
        fund_score = _finite_float_or_none(r.get("fund_score"))
        if fund_score is None:
            fund_score = _finite_float_or_none(r.get("score"))
        tech_score = _finite_float_or_none(r.get("tech_score"))
        conf_val = _finite_float_or_none(r.get("confidence"))
        conf_eff_val = _finite_float_or_none(r.get("confidence_effective"))
        if conf_eff_val is None:
            conf_eff_val = conf_val
        close_val = _finite_float_or_none(r.get("entry_price"))
        tech_reason = _clean_str_or_empty(r.get("tech_reason")) or "多因子趨勢強勢"
        val_pos = _clean_str_or_empty(r.get("valuation_position")) or None
        st_raw = _finite_float_or_none(r.get("supertrend_dir"))
        st_dir = int(st_raw) if st_raw is not None else None
        ml_raw = _finite_float_or_none(r.get("ml_enhanced"))
        ml_enhanced = bool(ml_raw) if ml_raw is not None else False
        signals.append({
            "stock_id": _clean_str_or_empty(r.get("stock_id")),
            "fund_score": fund_score,
            "score": fund_score,
            "confidence": conf_val,
            "confidence_effective": conf_eff_val,
            "direction": direction_val,
            "short": short_val,
            "tech_reason": tech_reason,
            "valuation_position": val_pos,
            "signal_details": {
                "close": close_val,
                "fund_score": fund_score,
                "supertrend_dir": st_dir,
                "ml_enhanced": ml_enhanced,
                "tech_score": tech_score,
            },
        })

    # 未知新鮮度 = 不可宣稱最新；只有成功比對且不早於前一交易日才算 fresh。
    is_stale = True
    if scan_date_iso:
        try:
            scan_d = _date.fromisoformat(scan_date_iso)
            latest_close = previous_trading_day(_date.today())
            is_stale = scan_d < latest_close
        except Exception as exc:
            _SIGNAL_CACHE_STATE["status"] = "STALE_CHECK_ERROR"
            _SIGNAL_CACHE_STATE["reason"] = f"{type(exc).__name__}: {exc}"

    return signals, scan_date_iso, is_stale


def _run_scan_with_timeout(timeout_sec: int = 120):
    """執行即時掃描；回傳 (signals, timed_out, error)。

    2026-10-18 修復(訊號假陰性): 舊碼把 worker 例外吞成空陣列，端點再回
    ``success + []``，前端因此把「掃描掛掉」顯示成「今日無觸發訊號」。
    這裡把例外與逾時都變成可回報的失敗原因，讓上層能區分三種狀態。
    """
    box = {"signals": [], "timed_out": False, "error": None}

    def _worker():
        try:
            from taiwan_strategy.facade import generate_signals
            result = generate_signals(ignore_regime=True)
            if result is None:
                raise RuntimeError("generate_signals returned None")
            normalized = []
            for item in result:
                if isinstance(item, dict):
                    row = dict(item)
                    if "direction" not in row or row["direction"] not in ("LONG", "SHORT", "NEUTRAL"):
                        s_v = row.get("short")
                        m_v = row.get("mid")
                        l_v = row.get("long")
                        if s_v == -1 or (m_v is not None and float(m_v) < 0) or (l_v is not None and float(l_v) < 0):
                            row["direction"] = "SHORT"
                        elif s_v == 1 or (m_v is not None and float(m_v) > 0) or (l_v is not None and float(l_v) > 0):
                            row["direction"] = "LONG"
                        else:
                            row["direction"] = None
                    normalized.append(row)
                else:
                    normalized.append(item)
            box["signals"] = normalized
        except Exception as exc:
            box["signals"] = []
            box["error"] = f"{type(exc).__name__}: {exc}"

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    t.join(timeout=timeout_sec)
    if t.is_alive():
        box["timed_out"] = True
    return box["signals"], box["timed_out"], box["error"]


@router.get("/api/signals")
async def get_signals():
    cached, scan_date, is_stale = await asyncio.to_thread(_load_latest_short_signals)
    if cached is not None:
        return {
            "status": "success",
            "data": cached,
            "meta": {
                "source": "cache",
                "scan_date": scan_date,
                "is_stale": is_stale,
                # 快取路徑失敗（卡片損毀 / CSV 讀不到）會退回即時掃描；此處揭露曾發生的失敗。
                "cache_state": dict(_SIGNAL_CACHE_STATE),
                "ml_capability": dict(_ML_CAPABILITY_STATE),
            },
        }

    signals, timed_out, scan_error = await asyncio.to_thread(_run_scan_with_timeout, 120)
    meta = {
        "source": "live",
        "scan_date": datetime.now().strftime("%Y-%m-%d"),
        "timed_out": timed_out,
        "scan_failed": bool(scan_error),
        "cache_state": dict(_SIGNAL_CACHE_STATE),
        "ml_capability": dict(_ML_CAPABILITY_STATE),
    }

    # 逾時或 worker 例外都不得回 success + 空陣列；空陣列只代表「真的沒有訊號」。
    if timed_out or scan_error:
        if timed_out:
            reason = "掃描逾時（超過 120 秒未完成）"
            if scan_error:
                reason = f"{reason}；{scan_error}"
        else:
            reason = f"掃描失敗：{scan_error}"
        meta["reason"] = reason
        if scan_error:
            meta["error"] = scan_error
        return {"status": "error", "data": None, "meta": meta}

    return {"status": "success", "data": signals, "meta": meta}

_MACD_CANDIDATES_CACHE = {"ts": 0.0, "data": None, "meta": None}
_MACD_CANDIDATES_TTL = 300.0
_MACD_CACHE_FILE = Path("data/cache/latest_macd_candidates.json")


def _load_persisted_macd_candidates(max_age_hours: float = 24.0) -> Optional[Tuple[List[Dict[str, Any]], Dict[str, Any]]]:
    """讀取持久化 MACD 候選快照 (校驗當日新鮮度，防止舊資料永久霸佔)

    2026-10-21 (靜默失效 BUILD): 舊碼 `except Exception: pass` 讓「檔案損毀」與
    「尚無快取」同形——端點直接重算並回 success。現在失敗會寫入 _MACD_PERSIST_STATE，
    隨回應的 meta 一併揭露。
    """
    if not _MACD_CACHE_FILE.exists():
        _MACD_PERSIST_STATE["status"] = "MISSING"
        _MACD_PERSIST_STATE["reason"] = None
        return None
    try:
        if _MACD_CACHE_FILE.exists():
            # 校驗檔案修改時間
            mtime = _MACD_CACHE_FILE.stat().st_mtime
            age_hours = (time.time() - mtime) / 3600.0
            with open(_MACD_CACHE_FILE, "r", encoding="utf-8") as f:
                payload = json.load(f)
            data = payload.get("data")
            meta = payload.get("meta", {})
            if isinstance(data, list):
                # 若超過 max_age_hours，標註 is_stale
                meta["is_stale"] = bool(age_hours > max_age_hours)
                _MACD_PERSIST_STATE["status"] = "OK"
                _MACD_PERSIST_STATE["reason"] = None
                return data, meta
            _MACD_PERSIST_STATE["status"] = "CORRUPT"
            _MACD_PERSIST_STATE["reason"] = "payload.data 不是 list"
            logger.warning("[macd] 持久化快取格式異常，改為現場重算: %s", _MACD_CACHE_FILE)
    except Exception as exc:
        _MACD_PERSIST_STATE["status"] = "READ_ERROR"
        _MACD_PERSIST_STATE["reason"] = f"{type(exc).__name__}: {exc}"
        logger.warning("[macd] 持久化快取讀取失敗: %s: %s", type(exc).__name__, exc)
    return None


def refresh_macd_candidates_cache(limit_universe: int = 300, persist: bool = True, max_workers: int = 8) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    全市場/Universe MACD 候選批次掃描與快取預熱函式。
    採用 ThreadPoolExecutor 多執行緒並行運算（將冷啟動 20 秒壓制至 2 秒內）。
    """
    global _MACD_CANDIDATES_CACHE
    from concurrent.futures import ThreadPoolExecutor
    from core.data_provider import UnifiedDataProvider
    from core.macd_strategy_engine import MACDStrategyEngine

    nm = UnifiedDataProvider.get_name_map()
    codes_to_scan = list(nm.keys())[:limit_universe]

    scan_errors: List[Dict[str, str]] = []

    def _scan_one(code: str) -> Optional[Dict[str, Any]]:
        try:
            k = UnifiedDataProvider.get_kline(code, days=90)
            if not k or len(k.closes) < 45:
                return None
            res = MACDStrategyEngine.scan_symbol(
                k.dates, list(k.opens), list(k.highs), list(k.lows), list(k.closes), list(k.volumes)
            )
            stock_name = nm[code].get("name", code)
            st = res.get("symbol_status", "FLAT")
            if st in ("SIGNAL_PENDING", "LONG"):
                return {
                    "symbol": f"{code} {stock_name}",
                    "code": code,
                    "name": stock_name,
                    "current_close": res.get("current_close"),
                    "entry_trigger": res.get("entry_trigger"),
                    "key_high": res.get("key_high"),
                    "key_low": res.get("key_low"),
                    "stop_price": res.get("stop_price"),
                    "atr": res.get("atr"),
                    "active_strategies": res.get("active_strategies", []),
                    "symbol_status": st,
                    "age": res.get("age", 1),
                    "max_age": res.get("max_age", 5),
                    "tp1_1_5r": res.get("tp1_1_5r"),
                    "tp2_2_5r": res.get("tp2_2_5r"),
                    "invalidation_condition": res.get("invalidation_condition"),
                    "macd": res.get("macd"),
                    "signal": res.get("signal"),
                    "histogram": res.get("histogram"),
                    "ema50": res.get("ema50"),
                    "confirmation_hint": res.get("confirmation_hint")
                }
        except Exception as e:
            # 單一標的失敗在掃描中可接受（跳過），但失敗數必須揭露：否則
            # “全市場都炸掉”與“今天沒有候選”在回應上完全一樣。
            logger.warning("MACD scan skipped for %s: %s: %s", code, type(e).__name__, e)
            scan_errors.append({"code": code, "error": type(e).__name__})
            return None
        return None

    all_candidates = []
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        results = executor.map(_scan_one, codes_to_scan)
        for r in results:
            if r is not None:
                all_candidates.append(r)

    meta = {
        "source": "live_lakehouse",
        "scan_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total_pending": len(all_candidates),
        "scanned_universe": len(codes_to_scan),
        "failed_symbols": len(scan_errors),
        "failed_symbol_details": scan_errors[:20],
        "is_stale": False,
        "persist_error": None,
    }

    _MACD_CANDIDATES_CACHE["ts"] = time.time()
    _MACD_CANDIDATES_CACHE["data"] = all_candidates
    _MACD_CANDIDATES_CACHE["meta"] = meta

    if persist:
        try:
            _MACD_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            import threading
            tmp_f = f"{_MACD_CACHE_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp_f, "w", encoding="utf-8") as f:
                json.dump({"data": all_candidates, "meta": meta}, f, ensure_ascii=False, indent=2)
            os.replace(tmp_f, _MACD_CACHE_FILE)
            _MACD_PERSIST_STATE["status"] = "OK"
            _MACD_PERSIST_STATE["reason"] = None
        except Exception as exc:
            # 寫不回磁碟不影響本次回應（記憶體快取仍有效），但下次冷啟動會少了這份快照。
            meta["persist_error"] = f"{type(exc).__name__}: {exc}"
            _MACD_PERSIST_STATE["status"] = "WRITE_ERROR"
            _MACD_PERSIST_STATE["reason"] = meta["persist_error"]
            logger.warning("[macd] 持久化快取寫入失敗: %s: %s", type(exc).__name__, exc)

    return all_candidates, meta


def _macd_response_meta(meta: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把持久化快取狀態附在 meta 上，讓「快取損毀」與「尚無快取」可辨識。"""
    out = dict(meta or {})
    out["persisted_cache"] = dict(_MACD_PERSIST_STATE)
    return out


@router.get("/api/signals/macd_candidates")
async def get_macd_candidates(status: Optional[str] = "SIGNAL_PENDING", limit: int = 50):
    """
    [規格打通] 獲取依據《MACD 技術分析與交易策略規格》之最新全市場候選與關鍵K線追蹤訊號。
    輸出包含: 突破觸發價 entry_trigger, 防守停損 stop_price, 關鍵K高低點, 策略清單, 1.5R/2.5R階梯與操作提示。
    """
    global _MACD_CANDIDATES_CACHE
    now = time.time()

    # 1. 記憶體快取命中 (TTL 300s)
    if (
        _MACD_CANDIDATES_CACHE["data"] is not None
        and (now - _MACD_CANDIDATES_CACHE["ts"]) < _MACD_CANDIDATES_TTL
    ):
        data = _MACD_CANDIDATES_CACHE["data"]
        meta = _macd_response_meta(_MACD_CANDIDATES_CACHE["meta"])
        filtered = data if status == "all" else [d for d in data if d.get("symbol_status") == status]
        return {"status": "success", "data": filtered[:limit], "meta": meta}

    # 2. 持久化磁碟快取命中 (校驗新鮮度)
    persisted = await asyncio.to_thread(_load_persisted_macd_candidates, 24.0)
    if persisted is not None:
        p_data, p_meta = persisted
        if not p_meta.get("is_stale", False):
            _MACD_CANDIDATES_CACHE["ts"] = now
            _MACD_CANDIDATES_CACHE["data"] = p_data
            _MACD_CANDIDATES_CACHE["meta"] = p_meta
            filtered = p_data if status == "all" else [d for d in p_data if d.get("symbol_status") == status]
            return {"status": "success", "data": filtered[:limit], "meta": _macd_response_meta(p_meta)}

    # 3. 冷啟動或快取過期現場計算並持久化 (多執行緒並行秒開)
    all_candidates, meta = await asyncio.to_thread(refresh_macd_candidates_cache, 250, True)
    meta = _macd_response_meta(meta)
    filtered = all_candidates if status == "all" else [d for d in all_candidates if d.get("symbol_status") == status]

    # 2026-10-21 (靜默失效 BUILD): 全數失敗 / 宇宙為空 都不得回 success + []。
    scanned = int(meta.get("scanned_universe") or 0)
    failed = int(meta.get("failed_symbols") or 0)
    if scanned == 0:
        meta["reason"] = "掃描宇宙為空（UnifiedDataProvider.get_name_map() 無可用標的）"
        return {"status": "unavailable", "data": None, "meta": meta}
    if failed >= scanned:
        meta["reason"] = f"{failed}/{scanned} 檔掃描失敗，本次沒有任何一檔完成計算"
        return {"status": "error", "data": None, "meta": meta}
    if failed:
        meta["partial"] = True
    return {
        "status": "success",
        "data": filtered[:limit],
        "meta": meta
    }


def _performance_unavailable(reason: str, remedy: str) -> dict:
    logger.warning("[api/performance] 無法供應績效曲線: %s", reason)
    return {
        "status": "unavailable",
        "message": reason,
        "remedy": remedy,
        "data": {"equity_curve": [], "metrics": {}},
    }


@router.get("/api/performance")
def get_performance():
    global _performance_cache, _performance_cache_mtime
    import pandas as pd

    _repo_root = Path(__file__).resolve().parent.parent.parent
    _default_cache_dir = _repo_root / "price_cache"
    _cwd_taiex = Path("price_cache/TAIEX.csv")
    if PRICE_CACHE_DIR.resolve() != _default_cache_dir.resolve():
        taiex_path = PRICE_CACHE_DIR / "TAIEX.csv"
    elif _cwd_taiex.exists():
        taiex_path = _cwd_taiex
    else:
        taiex_path = PRICE_CACHE_DIR / "TAIEX.csv"
    from core.paths import STRATEGY_DB_PATH
    strat_db_p = Path(STRATEGY_DB_PATH)
    strat_wal_p = Path(f"{strat_db_p}-wal")
    try:
        current_mtime = (
            str(taiex_path.resolve()),
            taiex_path.stat().st_mtime,
            strat_db_p.stat().st_mtime if strat_db_p.exists() else 0.0,
            strat_wal_p.stat().st_mtime if strat_wal_p.exists() else 0.0,
        )
    except FileNotFoundError:
        current_mtime = None

    if (
        _performance_cache is not None
        and current_mtime is not None
        and current_mtime == _performance_cache_mtime
    ):
        return {"status": "success", "data": _performance_cache}

    if not taiex_path.exists() or taiex_path.stat().st_size == 0:
        try:
            from tools.fetch_taiex_cache import fetch_taiex_history
            rows = fetch_taiex_history()
            if rows:
                taiex_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_taiex = taiex_path.with_suffix(".tmp")
                with open(tmp_taiex, "w", encoding="utf-8") as f:
                    f.write("date,close\n")
                    for d, c in rows:
                        f.write(f"{d},{c}\n")
                os.replace(tmp_taiex, taiex_path)
        except Exception as exc:
            # 下載失敗本身不致命（檔案可能已存在），但若後續判定檔案缺失，
            # 原因必須帶進回應，而不是只說「不存在」。
            _taiex_fetch_error = f"{type(exc).__name__}: {exc}"
            logger.warning("[performance] TAIEX 快取下載失敗: %s: %s", type(exc).__name__, exc)
        else:
            _taiex_fetch_error = None
    else:
        _taiex_fetch_error = None

    if not taiex_path.exists():
        _suffix = f"（下載失敗: {_taiex_fetch_error}）" if _taiex_fetch_error else ""
        return _performance_unavailable(
            f"基準行情檔缺失: {taiex_path.as_posix()} 不存在{_suffix}",
            "請確認網路連線或產出 TAIEX 基準價格快取 (price_cache/TAIEX.csv) 後重試。",
        )

    try:
        df = pd.read_csv(taiex_path)
        df["date"] = pd.to_datetime(df["date"])
    except Exception as e:
        return _performance_unavailable(
            f"基準行情檔讀取失敗: {e}", f"請檢查 {taiex_path.as_posix()} 格式與內容。"
        )

    df = df.sort_values("date").drop_duplicates(subset=["date"], keep="last").tail(120).reset_index(drop=True)
    if df.empty:
        return _performance_unavailable(
            f"基準行情檔無可用資料列: {taiex_path.as_posix()}",
            "請先產出 TAIEX 基準價格快取 (price_cache/TAIEX.csv) 後重試。",
        )

    window_start = df.iloc[0]["date"].strftime("%Y-%m-%d")
    window_end = df.iloc[-1]["date"].strftime("%Y-%m-%d")
    trade_rows = db_query(
        "SELECT exit_date, pnl_pct, position_value FROM trade_records "
        "WHERE exit_date IS NOT NULL AND pnl_pct IS NOT NULL "
        "ORDER BY exit_date ASC"
    )
    trade_rows = [
        tr for tr in trade_rows
        if window_start <= str(tr["exit_date"])[:10] <= window_end
    ]

    trade_pnl_by_date = {}
    for tr in trade_rows:
        d = str(tr["exit_date"])[:10]
        val = float(tr["pnl_pct"] or 0.0)
        pos_val = float(tr.get("position_value") or 0.0) if isinstance(tr, dict) else 0.0
        trade_pnl_by_date.setdefault(d, []).append((val, pos_val))

    first_close = df.iloc[0]["close"]
    has_trades = len(trade_rows) > 0
    initial_capital = 1_000_000.0
    portfolio_equity = initial_capital
    strategy_nav = 1.0
    equity_curve = []
    strat_daily_returns = []

    # 2026-10-10 (bugfix): 基準首日收盤為 0/NaN 時整條 benchmark_return 會爆成 inf/nan。
    try:
        first_close_f = float(first_close)
    except (TypeError, ValueError):
        first_close_f = 0.0
    _bench_valid = first_close_f != 0 and not pd.isna(first_close_f)
    for _, row in df.iterrows():
        d_str = row["date"].strftime("%Y-%m-%d")
        b_ret = (row["close"] - first_close_f) / first_close_f * 100.0 if _bench_valid else 0.0

        if d_str in trade_pnl_by_date:
            day_trades = trade_pnl_by_date[d_str]
            day_pnl_twd = 0.0
            for pnl_pct, pos_val in day_trades:
                # 以真實倉位市值計入投組損益；若舊紀錄無 position_value，採保守單倉 10% 權重，
                # 避免把單筆個股漲跌當成 100% 全倉槓桿疊乘。
                notional = pos_val if pos_val > 0 else (portfolio_equity * 0.10)
                day_pnl_twd += notional * (pnl_pct / 100.0)
            prev_eq = max(portfolio_equity, 1.0)
            portfolio_equity = max(portfolio_equity + day_pnl_twd, 1.0)
            day_ret = (portfolio_equity / prev_eq) - 1.0
            strategy_nav = portfolio_equity / initial_capital
            strat_ret = (strategy_nav - 1.0) * 100.0
            strat_daily_returns.append(day_ret)
        else:
            strat_ret = (strategy_nav - 1.0) * 100.0 if has_trades else None
            strat_daily_returns.append(0.0)

        equity_curve.append({
            "date": d_str,
            "benchmark": round(b_ret, 2),
            "strategy": round(strat_ret, 2) if strat_ret is not None else None,
            "benchmark_return": round(b_ret, 2),
            "strategy_return": round(strat_ret, 2) if strat_ret is not None else None,
        })

    strat_total_return = round((strategy_nav - 1.0) * 100.0, 2) if has_trades else None
    bench_total_return = round(equity_curve[-1]["benchmark_return"], 2)
    alpha = (
        round(strat_total_return - bench_total_return, 2)
        if strat_total_return is not None
        else None
    )

    if has_trades and len(strat_daily_returns) > 1:
        s_s = pd.Series(strat_daily_returns)
        mean_r = s_s.mean()
        std_r = s_s.std()
        sharpe = round(float((mean_r / std_r) * (252 ** 0.5)), 2) if std_r > 0 else 0.0
        nav_series = pd.Series([1.0 + r["strategy_return"] / 100.0 for r in equity_curve])
        peak = nav_series.cummax()
        dd = (nav_series - peak) / peak
        max_dd = round(float(dd.min()) * 100.0, 2)
    else:
        sharpe = None
        max_dd = None

    _performance_cache = {
        "equity_curve": equity_curve,
        "metrics": {
            "total_return": strat_total_return,
            "benchmark_return": bench_total_return,
            "alpha": alpha,
            "sharpe_ratio": sharpe,
            "max_drawdown": max_dd,
            "trade_count": len(trade_rows),
        },
    }
    _performance_cache_mtime = current_mtime
    return {"status": "success", "data": _performance_cache}


@router.get("/api/execution")
def get_execution(start: str = "", end: str = ""):
    where_sql, params = "", []
    if start:
        where_sql += " WHERE date >= ?"
        params.append(start)
    if end:
        where_sql += (" AND " if where_sql else " WHERE ") + " date <= ?"
        params.append(end)

    trades_db = db_query(
        f"""SELECT stock_id, date, entry_price, atr_at_entry, stop_multiplier,
                  exit_date, exit_price, exit_reason, pnl_pct, regime_at_entry, confidence, confidence_effective,
                  short, mid, long
           FROM trade_records{where_sql} ORDER BY date DESC, id DESC""",
        tuple(params),
    )

    def _trade_direction_period(t):
        short_s = t.get("short", 0) or 0
        mid_s = t.get("mid", 0) or 0
        long_s = t.get("long", 0) or 0
        direction = 1 if (short_s > 0 or mid_s > 0 or long_s > 0) else -1
        period = "long" if long_s != 0 else ("mid" if mid_s != 0 else "short")
        return direction, period

    trades = []
    for t in trades_db:
        entry = t.get("entry_price")
        exit_p = t.get("exit_price")
        pnl = t.get("pnl_pct")
        direction, period = _trade_direction_period(t)

        status = "CLOSED" if t.get("exit_date") else "OPEN"
        pnl_val = None
        # 2026-10-21 (靜默失效 BUILD): 舊碼在取不到現價時給 pnl_pct=None，前端一律顯示
        #   「未平倉」—— 報價讀取失敗與「還沒結算」同形。此處補上 pnl_status/reason。
        pnl_status = "OK"
        pnl_reason = None
        if pnl is not None:
            pnl_val = round(float(pnl), 2)
        elif status == "OPEN" and entry:
            sid = str(t.get("stock_id", "")).split()[0]
            cp_file = PRICE_CACHE_DIR / f"{sid}.csv"
            last_close = None
            if cp_file.exists():
                try:
                    import pandas as pd
                    pdf = pd.read_csv(cp_file)
                    last_close = float(pdf.iloc[-1]["close"])
                except Exception as exc:
                    last_close = None
                    pnl_reason = f"PRICE_CACHE_READ_ERROR:{type(exc).__name__}"
                    logger.warning("[execution] %s 現價快取讀取失敗: %s: %s", sid, type(exc).__name__, exc)

            # 若本地 price_cache 無檔案，動態接上 DataRouter 真實行情數據源
            if last_close is None:
                try:
                    from core.data_router import DataRouter
                    _, _, _, _, closes, _ = DataRouter().get_ohlcv(sid)
                    if closes:
                        last_close = float(closes[-1])
                except Exception as exc:
                    last_close = None
                    pnl_reason = f"DATA_ROUTER_ERROR:{type(exc).__name__}"
                    logger.warning("[execution] %s DataRouter 現價取得失敗: %s: %s", sid, type(exc).__name__, exc)

            if last_close is not None and entry > 0:
                pnl_val = round((last_close - entry) / entry * 100 * direction, 2)
                pnl_status = "MARK_TO_MARKET"
            else:
                pnl_val = None
                pnl_status = "UNAVAILABLE"
                if pnl_reason is None:
                    pnl_reason = "PRICE_NOT_FOUND" if not cp_file.exists() else "PRICE_INVALID"
        elif status == "CLOSED":
            pnl_status = "UNAVAILABLE"
            pnl_reason = "CLOSED_TRADE_WITHOUT_PNL"
        else:
            pnl_status = "UNAVAILABLE"
            pnl_reason = "MISSING_ENTRY_PRICE"

        trades.append({
            "stock_id": t.get("stock_id"),
            "date": t.get("date"),
            "entry_price": entry,
            "exit_price": exit_p,
            "exit_date": t.get("exit_date"),
            "exit_reason": t.get("exit_reason"),
            "pnl_pct": pnl_val,
            "pnl_status": pnl_status,
            "pnl_reason": pnl_reason,
            "status": status,
            "regime": t.get("regime_at_entry"),
            "direction": direction,
            "period": period,
            "confidence": t.get("confidence"),
            "confidence_effective": t.get("confidence_effective"),
            # 前端 Execution.tsx 相容欄位
            "price": entry,
            "exec_price": exit_p,
            "slip_pct": f"{pnl_val:+.1f}%" if pnl_val is not None else "OPEN",
            "slip_type": "gain" if (pnl_val and pnl_val > 0) else ("loss" if (pnl_val and pnl_val < 0) else ("pending" if status == "OPEN" else "neutral")),
            "reason": t.get("exit_reason") or t.get("regime_at_entry") or "",
        })

    return {"status": "success", "data": trades}


@router.get("/api/exec_stats")
def get_exec_stats():
    rows = db_query(
        "SELECT entry_price, exit_price, short, mid, long FROM trade_records WHERE entry_price IS NOT NULL AND exit_price IS NOT NULL"
    )
    cnt_rows = db_query("SELECT COUNT(*) as cnt FROM trade_records")
    trade_count = cnt_rows[0]["cnt"] if cnt_rows else 0

    invalid_rows = 0
    invalid_reasons = []
    if rows:
        returns = []
        for r in rows:
            # 2026-10-10 (bugfix): 髒資料列曾讓本端點 500 —— entry_price=0 除零、
            # short/mid/long 為 NULL 時比較運算 TypeError。無效列直接跳過。
            # 2026-10-21: 跳過必須計數，否則「資料庫全是髒列」與「沒有交易」同形。
            try:
                entry_f = float(r["entry_price"])
                exit_f = float(r["exit_price"])
            except (TypeError, ValueError, KeyError):
                invalid_rows += 1
                invalid_reasons.append("NON_NUMERIC_PRICE")
                continue
            if entry_f == 0:
                invalid_rows += 1
                invalid_reasons.append("ZERO_ENTRY_PRICE")
                continue
            direction = 1 if ((r.get("short") or 0) > 0 or (r.get("mid") or 0) > 0 or (r.get("long") or 0) > 0) else -1
            returns.append((exit_f - entry_f) / entry_f * 100 * direction)
        if returns:
            avg_ret = round(sum(returns) / len(returns), 3)
            avg_slip_str = f"{avg_ret:+.3f}%"
            avg_slip_status = "OK"
        else:
            avg_slip_str = "尚無有效實單記錄"
            avg_slip_status = "NO_VALID_ROWS"
    else:
        avg_slip_str = "尚無實單記錄"
        avg_slip_status = "NO_TRADES"

    slippage_status = "OK"
    slippage_error = None
    try:
        from taiwan_strategy.backtest.engine import SLIPPAGE, ROUND_TRIP_COST
        sys_slip = round(SLIPPAGE * 100, 3)
        round_trip_pct = round(ROUND_TRIP_COST * 100, 3)
    except Exception as exc:
        # 成本常數讀不到時舊碼只留 None，前端顯示 "—"，與「尚無設定」無法區分。
        sys_slip = None
        round_trip_pct = None
        slippage_status = "UNAVAILABLE"
        slippage_error = f"{type(exc).__name__}: {exc}"
        logger.warning("[exec_stats] 摩擦成本常數讀取失敗: %s: %s", type(exc).__name__, exc)

    return {
        "status": "success",
        "data": {
            "trade_count": trade_count,
            "completed_trade_count": len(rows),
            "valid_trade_count": len(rows) - invalid_rows,
            "invalid_trade_count": invalid_rows,
            "invalid_reasons": invalid_reasons[:20],
            "avg_slip": avg_slip_str,
            "avg_slip_status": avg_slip_status,
            "sys_slippage_pct": sys_slip,
            "round_trip_cost_pct": round_trip_pct,
            "slippage_status": slippage_status,
            "slippage_error": slippage_error,
        }
    }


@router.get("/api/walkforward")
def get_walkforward():
    import pandas as pd

    wf_dir = Path("data") / "results" / "walkforward"
    signals_path = wf_dir / "signals.parquet"
    prices_dir = wf_dir / "prices"

    _now = time.time()
    if _WALKWOFOR_CACHE["result"] is not None and (_now - _WALKWOFOR_CACHE["ts"]) < _WALKWOFOR_TTL:
        return _WALKWOFOR_CACHE["result"]

    if not (signals_path.exists() and prices_dir.is_dir()):
        return {
            "status": "unavailable",
            "message": "Walk-Forward cache not populated (expected data/results/walkforward/signals.parquet and prices/).",
            "data": {
                "total_windows": 0,
                "oos_avg_return": None,
                "oos_std_return": None,
                "oos_positive_ratio": None,
                "oos_avg_sharpe": None,
                "avg_overfit_ratio": None,
                "is_overfitted": None,
                "consistency_score": None,
                "recommendation": "DATA_UNAVAILABLE",
                "windows": [],
                "source": "empty",
                "reason": "WALKFORWARD_CACHE_MISSING",
            }
        }

    try:
        signals_df = pd.read_parquet(signals_path)
        price_data = {}
        for pq in sorted(prices_dir.glob("*.parquet")):
            price_data[pq.stem] = pd.read_parquet(pq)

        if signals_df.empty or not price_data:
            return {
                "status": "unavailable",
                "message": "Walk-Forward parquet inputs are empty.",
                "data": {
                    "total_windows": 0,
                    "oos_avg_return": None,
                    "oos_std_return": None,
                    "oos_positive_ratio": None,
                    "oos_avg_sharpe": None,
                    "avg_overfit_ratio": None,
                    "is_overfitted": None,
                    "consistency_score": None,
                    "recommendation": "DATA_UNAVAILABLE",
                    "windows": [],
                    "source": "empty",
                    "reason": "WALKFORWARD_INPUT_EMPTY",
                }
            }

        all_dates = sorted(
            str(d) for pdf in price_data.values() if "date" in pdf.columns for d in pdf["date"].dropna().unique()
        )
        start_d = all_dates[0] if all_dates else "2024-01-01"
        end_d = all_dates[-1] if all_dates else "2026-12-31"

        from taiwan_strategy.backtest.engine import BacktestConfig
        from taiwan_strategy.backtest.walkforward import run_walk_forward

        base_cfg = BacktestConfig(start_date=start_d, end_date=end_d)
        wf_kwargs = {}
        if len(all_dates) < 440 and len(all_dates) >= 150:
            wf_kwargs = {"train_days": 80, "test_days": 30, "step_days": 30}
        wf = run_walk_forward(
            signals_df=signals_df,
            price_data=price_data,
            base_config=base_cfg,
            **wf_kwargs,
        )

        windows_data = [
            {
                "window_id": int(w.window_id),
                "is_start": str(w.is_start),
                "is_end": str(w.is_end),
                "oos_start": str(w.oos_start),
                "oos_end": str(w.oos_end),
                "is_period": f"{w.is_start} ~ {w.is_end}",
                "oos_period": f"{w.oos_start} ~ {w.oos_end}",
                "is_return": round(float(w.is_return), 4),
                "oos_return": round(float(w.oos_return), 4),
                "overfit_ratio": round(float(w.overfit_ratio), 4),
                "status": "OK" if float(w.overfit_ratio) >= 0.5 else "OVERFIT",
                "oos_trades": int(w.oos_trades),
                "best_stop_mult": float(w.best_stop_mult),
                "best_max_hold": int(w.best_max_hold),
            }
            for w in wf.windows
        ]

        resp = {
            "status": "success" if windows_data else "unavailable",
            "data": {
                "total_windows": int(wf.total_windows),
                "oos_avg_return": round(float(wf.oos_avg_return), 4) if windows_data else None,
                "oos_std_return": round(float(wf.oos_std_return), 4) if windows_data else None,
                "oos_positive_ratio": round(float(wf.oos_positive_ratio), 4) if windows_data else None,
                "oos_avg_sharpe": round(float(wf.oos_avg_sharpe), 4) if windows_data else None,
                "avg_overfit_ratio": round(float(wf.avg_overfit_ratio), 4) if windows_data else None,
                "is_overfitted": bool(wf.is_overfitted) if windows_data else None,
                "consistency_score": round(float(wf.consistency_score), 4) if windows_data else None,
                "recommendation": str(wf.recommendation or ""),
                "windows": windows_data,
                "source": "real_backfill" if windows_data else "insufficient",
            }
        }
        _WALKWOFOR_CACHE["ts"] = time.time()
        _WALKWOFOR_CACHE["result"] = resp
        return resp
    except Exception as e:
        from api.middleware.security import sanitize_error_detail
        return {
            "status": "error",
            "message": sanitize_error_detail(logger, "api/walkforward", e),
            "data": {
                "total_windows": 0,
                "oos_avg_return": None,
                "oos_std_return": None,
                "oos_positive_ratio": None,
                "oos_avg_sharpe": None,
                "avg_overfit_ratio": None,
                "is_overfitted": None,
                "consistency_score": None,
                "recommendation": "ERROR",
                "windows": [],
                "source": "error",
                "reason": "WALKFORWARD_INTERNAL_ERROR",
            }
        }


def _load_factor_snapshots_frame():
    """因子快照：DuckDB 優先，失敗時退回 SQLite —— 但必須揭露退回原因。

    2026-10-21 (靜默失效 BUILD): 舊碼 `except Exception: pass`，於是「DuckDB 準備好了
    但查詢炸掉」與「DuckDB 尚未建置」在 /api/factors 的 IC/IR 上完全一樣，使用者只看到
    一組從另一條路徑算出來的數字。
    """
    import pandas as pd
    _FACTOR_SNAPSHOT_STATE["source"] = None
    _FACTOR_SNAPSHOT_STATE["fallback_reason"] = None
    try:
        from taiwan_strategy.db.duckdb_store import query_factor_snapshots, is_factor_duckdb_ready
        if is_factor_duckdb_ready():
            df = query_factor_snapshots()
            if df is not None and not df.empty:
                _FACTOR_SNAPSHOT_STATE["source"] = "duckdb"
                return df
            _FACTOR_SNAPSHOT_STATE["fallback_reason"] = "DUCKDB_EMPTY"
        else:
            _FACTOR_SNAPSHOT_STATE["fallback_reason"] = "DUCKDB_NOT_READY"
    except Exception as exc:
        _FACTOR_SNAPSHOT_STATE["fallback_reason"] = f"DUCKDB_QUERY_ERROR:{type(exc).__name__}"
        logger.warning("[factors] DuckDB 因子快照查詢失敗，退回 SQLite: %s: %s",
                       type(exc).__name__, exc)
    rows = db_query("SELECT * FROM factor_snapshots")
    if not rows:
        return None
    _FACTOR_SNAPSHOT_STATE["source"] = "sqlite"
    return pd.DataFrame(rows)


def _load_snapshot_prices(stock_ids):
    import pandas as pd
    px = {}
    skipped = []
    for sid in stock_ids:
        p = PRICE_CACHE_DIR / f"{sid}.csv"
        if not p.exists():
            skipped.append(str(sid))
            continue
        try:
            pp = pd.read_csv(p)
            pp["date"] = pd.to_datetime(pp["date"], errors="coerce")
            pp = pp.dropna(subset=["date", "close"]).set_index("date").sort_index()
            px[sid] = pp["close"].astype(float)
        except Exception as exc:
            skipped.append(str(sid))
            logger.warning("[factors] %s 現價快取讀取失敗: %s: %s", sid, type(exc).__name__, exc)
    _PRICE_COVERAGE_STATE["requested"] = len(stock_ids)
    _PRICE_COVERAGE_STATE["loaded"] = len(px)
    _PRICE_COVERAGE_STATE["skipped"] = skipped[:20]
    return px


def _compute_factor_ic_ir():
    df = _load_factor_snapshots_frame()
    if df is None:
        return {
            "factor_ic": [],
            "status": "insufficient",
            "note": "factor_snapshots 無任何資料，無法計算 IC/IR。",
            "n_dates": 0,
            "min_dates": _MIN_IC_DATES,
            "source": _FACTOR_SNAPSHOT_STATE["source"],
            "fallback_reason": _FACTOR_SNAPSHOT_STATE["fallback_reason"],
        }

    stock_ids = df["stock_id"].astype(str).unique().tolist()
    px = _load_snapshot_prices(stock_ids)

    factor_cols = {
        "fundamental_score": "基本面綜合評分",
        "pe_percentile": "本益比分位",
        "pb_percentile": "股價淨值比率",
        "rev_yoy": "營收年增率",
        "rsi": "14日RSI",
        "adx": "ADX 趨勢強度",
        "atr_percentile": "ATR 波動防禦",
        "foreign_net_positive": "外資籌碼淨流入",
    }

    from taiwan_strategy.analysis.ic_ir import compute_factor_ic_ir
    ic_payload = compute_factor_ic_ir(
        df,
        px,
        factor_cols,
        min_ic_dates=_MIN_IC_DATES,
        min_ic_stocks=_MIN_IC_STOCKS,
        ic_horizon=_IC_HORIZON,
    )
    # 資料來源與現價覆蓋率（缺價會直接讓 IC 無法計算，必須可辨識）
    ic_payload["source"] = _FACTOR_SNAPSHOT_STATE["source"]
    ic_payload["fallback_reason"] = _FACTOR_SNAPSHOT_STATE["fallback_reason"]
    ic_payload["price_coverage"] = dict(_PRICE_COVERAGE_STATE)
    return ic_payload


@router.get("/api/factor_exposure")
def get_factor_exposure():
    """因子曝險時序。DuckDB 優先，失敗時退回 SQLite —— 但必須揭露退回原因。

    2026-10-20 (靜默失效 BUILD): 舊碼 `except Exception: pass`，於是「DuckDB 說
    準備好了但查詢炸掉」與「DuckDB 尚未建置」在 API 上完全一樣，使用者看到一份
    來自另一條路徑的數字，卻以為是因子庫的結果。
    """
    factor_source = "sqlite"
    factor_fallback_reason = None
    try:
        from taiwan_strategy.db.duckdb_store import query_factor_exposure, is_factor_duckdb_ready
        if is_factor_duckdb_ready():
            return {"status": "success", "data": query_factor_exposure(), "source": "duckdb"}
        factor_fallback_reason = "DUCKDB_NOT_READY"
    except Exception as exc:
        factor_fallback_reason = f"DUCKDB_QUERY_ERROR:{type(exc).__name__}"
        logger.warning("[factor_exposure] DuckDB 查詢失敗，退回 SQLite: %s: %s",
                       type(exc).__name__, exc)
    sql = """
        SELECT date, 
               AVG(fundamental_score) as fundamental_score, 
               AVG(pe_percentile) as pe_percentile, 
               AVG(pb_percentile) as pb_percentile, 
               AVG(rev_yoy) as rev_yoy, 
               AVG(rsi) as rsi, 
               AVG(adx) as adx, 
               AVG(atr_percentile) as atr_percentile,
               AVG(rs_20d) as rs_20d,
               AVG(rs_60d) as rs_60d
        FROM factor_snapshots 
        GROUP BY date 
        ORDER BY date ASC
    """
    rows = db_query(sql)
    return {
        "status": "success",
        "data": rows,
        "source": factor_source,
        "fallback_reason": factor_fallback_reason,
    }


@router.get("/api/factors")
def get_factors():
    _now = time.time()
    if _FACTORS_CACHE["result"] is not None and (_now - _FACTORS_CACHE["ts"]) < _FACTORS_TTL:
        return _FACTORS_CACHE["result"]

    from taiwan_strategy.ml.alpha_model import XGBoostAlphaModel
    ml_model = XGBoostAlphaModel()
    importances = []
    model_loaded = bool(ml_model.load()) and ml_model.model is not None
    importance_status = "OK" if model_loaded else "MODEL_NOT_LOADED"

    if model_loaded:
        try:
            raw_imp = ml_model.model.feature_importances_
            raw_names = getattr(ml_model.model, "feature_names_in_", None)
            model_features = list(raw_names) if raw_names is not None else ml_model.features
            feature_labels = {
                "ret_5d": "5日價格動能",
                "ret_20d": "20日波段動能",
                "vol_20d": "20日年化波動率",
                "vol_ratio_5d": "5日爆量比率",
                "fin_score": "基本面綜合評分",
                "tech_score": "技術面形態評分",
                "chip_score": "籌碼集中度評分",
                "pe_ratio": "本益比分位數",
                "pb_ratio": "股價淨值比分位數",
                "foreign_buy_ratio": "外資連買天數比",
                "trust_buy_ratio": "投信連買天數比",
            }
            imp_map = {f: float(v) for f, v in zip(model_features, raw_imp)}
            sorted_imp = sorted(imp_map.items(), key=lambda x: x[1], reverse=True)
            for f, v in sorted_imp:
                importances.append({
                    "feature_name": feature_labels.get(f, f),
                    "raw_code": f,
                    "importance_pct": round(v * 100, 1)
                })
        except Exception as exc:
            # 模型載入了但特徵權重讀不出來：這不是「無資料」，是讀取失敗。
            # 舊碼裸 pass，回應因此謐稱模型未載入。
            importance_status = f"FEATURE_IMPORTANCE_ERROR:{type(exc).__name__}"
            logger.warning("[factors] 模型特徵權重讀取失敗: %s: %s", type(exc).__name__, exc)

    if not importances:
        importances = []

    feature_importance_note = (
        "特徵權重來自真實模型 (models/alpha_xgboost_v1.json) 的 feature_importances_；"
        "模型未載入時顯示『無資料』，且不輸出推測數值。"
    )

    ic_ir = _compute_factor_ic_ir()
    factor_ic = ic_ir["factor_ic"]
    factor_ic_note = ic_ir["note"]
    factor_ic_status = ic_ir["status"]
    factor_ic_dates = ic_ir.get("n_dates", 0)
    factor_ic_min_dates = ic_ir.get("min_dates", _MIN_IC_DATES)

    from taiwan_strategy.risk.decay_monitor import DecayMonitor
    dm = DecayMonitor(min_win_rate=0.35, min_sharpe=0.0, rolling_window=20)

    db_trades = db_query(
        "SELECT pnl_pct FROM trade_records WHERE pnl_pct IS NOT NULL ORDER BY id DESC LIMIT 20"
    )
    db_trades = db_trades[::-1]
    dm_eval = dm.evaluate_circuit_breaker(db_trades)

    def _clean_val(v):
        if v is None or (isinstance(v, float) and math.isnan(v)):
            return None
        return v

    resp = {
        "status": "success",
        "data": {
            "feature_importance": importances,
            "feature_importance_status": importance_status,
            "feature_importance_note": feature_importance_note,
            "factor_ic": factor_ic,
            "factor_ic_note": factor_ic_note,
            "factor_ic_status": factor_ic_status,
            "factor_ic_dates": factor_ic_dates,
            "factor_ic_min_dates": factor_ic_min_dates,
            "factor_ic_source": ic_ir.get("source"),
            "factor_ic_fallback_reason": ic_ir.get("fallback_reason"),
            "factor_ic_price_coverage": ic_ir.get("price_coverage"),
            "ml_capability": dict(_ML_CAPABILITY_STATE),
            "decay_monitor": {
                "status": dm_eval.get("status"),
                "sample_size": int(dm_eval.get("sample_size", 0) or 0),
                "is_triggered": None if dm_eval.get("status") == "INSUFFICIENT" else dm_eval.get("is_triggered", False),
                "win_rate": _clean_val(dm_eval.get("win_rate")),
                "sharpe": _clean_val(dm_eval.get("sharpe")),
                "reason": dm_eval.get("reason", "無評估資料"),
            }
        }
    }
    _FACTORS_CACHE["ts"] = time.time()
    _FACTORS_CACHE["result"] = resp
    return resp


@router.get("/api/crypto/signals")
def get_crypto_signals_route(limit: int = 50):
    """加密訊號。2026-10-21: 舊碼失敗時回 `{"signals": [], "error": ...}`，
    前端只讀 signals，於是「讀取爆掉」被畫成「目前無觸發訊號」。改為帶 status 的封套，
    同時保留 signals 空陣列給既有呼叫端。"""
    try:
        from api.data_bridge import get_crypto_signals
        payload = get_crypto_signals(limit=limit)
        if isinstance(payload, dict) and payload.get("status") is None:
            payload = dict(payload)
            payload["status"] = "success" if not payload.get("error") else "error"
        return payload
    except Exception as e:
        from api.middleware.security import sanitize_error_detail
        ref = sanitize_error_detail(logger, "crypto/signals", e)
        return {"status": "error", "data": None, "signals": [], "reason": ref, "error": ref}
