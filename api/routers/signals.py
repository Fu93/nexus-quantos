# -*- coding: utf-8 -*-
"""
api/routers/signals.py
Quant signals, trade execution, walk-forward, factor research, and crypto signals.
Zero-emoji compliant.
"""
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
from core.forming_bar_fix import settled_session
from core.market_time import market_now, market_today
from core.trading_calendar import is_trading_day
from core.paths import STRATEGY_DB_PATH, DAILY_SCAN_DIR, PRICE_CACHE_DIR, FROZEN_DEMO, RUNTIME_ROOT

logger = logging.getLogger("twquant.api")
router = APIRouter(tags=["signals"])

_MIN_IC_DATES = 5
_MIN_IC_STOCKS = 10
_IC_HORIZON = 5

_FACTORS_CACHE = {"ts": 0.0, "result": None}
_FACTORS_TTL = 300

_WALKFORWARD_CACHE = {"key": None, "ts": 0.0, "result": None}
_WALKFORWARD_TTL = 600
_WALKFORWARD_LOCK = threading.Lock()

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


def _finite_float_or_none(value):
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _card_direction(action: str, status: str) -> str | None:
    """A defensive decision or an unrecognized card cannot authorize a side."""
    action = action.strip().upper()
    plan = status.upper()
    if (any(k in plan for k in ("ON-HOLD", "DEFENSIVE", "BLOCKED", "暫緩", "禁止掛單"))
            or any(k in action for k in ("嚴禁", "禁止", "觀望", "暫緩", "等待", "等回撤"))
            or action in {"NEUTRAL", "HOLD", "WAIT", "AVOID", "NO TRADE"}):
        return "NEUTRAL"
    short = action in {"SHORT", "SELL SHORT"} or any(k in action for k in ("放空", "做空", "追空", "開空"))
    long = action in {"LONG", "BUY"} or any(k in action for k in ("買進", "做多", "開多"))
    if short == long:
        return None
    return "SHORT" if short else "LONG"


def _card_signal(card: dict) -> dict:
    code = str(card.get("code") or card.get("stock_id") or "").strip()
    if not code:
        raise ValueError("A decision card needs a symbol")
    dc = card.get("decision_card") or {}
    raw = dc.get("raw_data") or {}
    name = str(card.get("name") or "").strip()

    def dimension(keyword):
        for item in dc.get("dimensions") or []:
            if keyword in str(item.get("name", "")):
                return _finite_float_or_none(item.get("score"))
        return None

    plan = str(raw.get("plan_status") or dc.get("plan_status") or "")
    from core.decision_policy import entry_blocked
    from types import SimpleNamespace
    track = str(card.get("track_type") or "").strip().upper()
    explicit_hold = bool(card.get("degraded") or (track and track != "ACTIVE")
                         or entry_blocked(SimpleNamespace(raw_data=raw, plan_status=plan)))
    direction = _card_direction(str(dc.get("action") or ""), plan)
    if dc.get("direction") is not None and dc["direction"] != direction:
        explicit_hold = True
    if explicit_hold:
        direction = "NEUTRAL"
        if track != "ACTIVE" and track:
            plan = track
        elif plan == "ACTIVE":
            plan = "BLOCKED"
    confidence = _finite_float_or_none(dc.get("confidence"))
    evidence = raw.get("evidence") or {}
    scores = evidence.get("scores") or {}
    fund = _finite_float_or_none(scores.get("fundamental")) if scores else dimension("基本面")
    valuation = dimension("Valuation")
    st = _finite_float_or_none(dc.get("supertrend_dir", raw.get("supertrend_dir")))
    price = _finite_float_or_none(card.get("close"))
    # Installed ML capability says nothing about how this historical row was scored.
    ml = raw.get("ml_enhanced", dc.get("ml_enhanced"))
    return {
        "stock_id": f"{code} {name}".strip(),
        "fund_score": fund,
        "score": _finite_float_or_none(card.get("alpha_score")),
        "confidence": confidence,
        "confidence_effective": confidence,
        "direction": direction,
        "short": {"SHORT": -1, "NEUTRAL": 0, "LONG": 1}.get(direction),
        "tech_reason": str(raw.get("tech_reason") or ""),
        "valuation_position": None if valuation is None else str(valuation),
        "signal_details": {
            "close": price if price is not None and price > 0 else None,
            "fund_score": fund,
            "supertrend_dir": int(st) if st in (-1, 0, 1) else None,
            "ml_enhanced": bool(ml) if ml in (0, 1) else None,
            "tech_score": _finite_float_or_none(scores.get("technicals")) if scores else dimension("技術"),
            "observed_weight": _finite_float_or_none(evidence.get("observed_weight")),
            "gate_reasons": (raw.get("plan") or {}).get("reasons", []) if isinstance(raw.get("plan"), dict) else [],
            "regime_label": raw.get("regime_label"),
            "regime_multiplier": 0.0 if explicit_hold else _finite_float_or_none(raw.get("regime_multiplier")),
            "plan_status": plan or None,
            "engine_health": raw.get("engine_health") or {},
            "data_status": raw.get("data_status") or {},
        },
    }


def _scan_is_stale(days, now):
    from core.signal_lifecycle import SignalLifecycleEngine
    try:
        closed = SignalLifecycleEngine.last_closed_session(now)
        return any(_date.fromisoformat(day).isoformat() != closed for day in days)
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        _SIGNAL_CACHE_STATE.update(status="STALE_CHECK_ERROR", reason=f"{type(exc).__name__}: {exc}")
        return True


def _load_latest_short_signals():
    from core.card_publication import CardSnapshot, REVIEW, SOURCE

    _SIGNAL_CACHE_STATE.update(status="OK", reason=None)
    _SIGNAL_CACHE_STATE.pop("screen", None)
    files = sorted(DAILY_SCAN_DIR.glob("daily_short_signals_*.csv"), reverse=True)
    latest = files[0] if files else None
    scan_date = latest.stem.split("_")[-1] if latest else ""
    scan_date_iso = f"{scan_date[:4]}-{scan_date[4:6]}-{scan_date[6:8]}" if latest else None
    folder = RUNTIME_ROOT / "reports"
    now = market_now()
    # An explicit, verified screen supersedes an older or same-session
    # short-signal CSV. Legacy card exports keep the CSV-first convention.
    if (folder / SOURCE).exists() and (not latest or (folder / REVIEW).exists()):
        try:
            snapshot = CardSnapshot.read(folder)
            cards = snapshot.cards
            screen = snapshot.review()
            if not latest or (screen and screen["as_of"] >= scan_date_iso):
                _ml_enhanced_available()
                signals = [_card_signal(card) for card in cards]
                written = datetime.fromtimestamp(snapshot.revision[2] / 1e9, tz=now.tzinfo).date().isoformat()
                if screen:
                    days = [screen["as_of"]]
                    _SIGNAL_CACHE_STATE["screen"] = True
                else:
                    days = [str(c.get("data_date") or written)[:10] for c in cards] or [written]
                return signals, min(days), _scan_is_stale(days, now)
        except (OSError, ValueError, TypeError, KeyError, OverflowError, AttributeError) as exc:
            _SIGNAL_CACHE_STATE.update(status="CARDS_PARSE_ERROR", reason=f"{type(exc).__name__}: {exc}")
            logger.warning("[signals] latest_cards.json 解析失敗 • %s", type(exc).__name__)
    if latest is None:
        return None, None, False

    try:
        import pandas as pd
        df = pd.read_csv(latest, encoding="utf-8-sig", dtype={"stock_id": "string", "stock_name": "string"})
    except Exception:
        try:
            import pandas as pd
            df = pd.read_csv(latest, encoding="utf-8", dtype={"stock_id": "string", "stock_name": "string"})
        except Exception as exc:
            # 回傳 None 代表「快取不可用」→ 端點改跑即時掃描，但失敗原因必須跟著回應走。
            _SIGNAL_CACHE_STATE["status"] = "SCAN_CSV_READ_ERROR"
            _SIGNAL_CACHE_STATE["reason"] = f"{type(exc).__name__}: {exc}"
            logger.warning("[signals] 掃描快取讀取失敗 %s: %s: %s", latest, type(exc).__name__, exc)
            return None, scan_date_iso, False
    if df is None or df.empty:
        return [], scan_date_iso, _scan_is_stale([scan_date_iso], now)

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
        short_val = int(short_raw) if short_raw in (-1, 0, 1) else None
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
        tech_score = _finite_float_or_none(r.get("tech_score"))
        conf_val = _finite_float_or_none(r.get("confidence"))
        conf_eff_val = _finite_float_or_none(r.get("confidence_effective"))
        if conf_eff_val is None:
            conf_eff_val = conf_val
        close_val = _finite_float_or_none(r.get("entry_price"))
        tech_reason = _clean_str_or_empty(r.get("tech_reason"))
        val_pos = _clean_str_or_empty(r.get("valuation_position")) or None
        st_raw = _finite_float_or_none(r.get("supertrend_dir"))
        st_dir = int(st_raw) if st_raw is not None else None
        ml_raw = _finite_float_or_none(r.get("ml_enhanced"))
        ml_enhanced = bool(ml_raw) if ml_raw in (0, 1) else None
        signals.append({
            "stock_id": _clean_str_or_empty(r.get("stock_id")),
            "stock_name": _clean_str_or_empty(r.get("stock_name")) or None,
            "as_of_date": scan_date_iso,
            "avg_turnover": _finite_float_or_none(r.get("avg_turnover")),
            "turnover_basis": _clean_str_or_empty(r.get("turnover_basis")) or None,
            "score_basis": _clean_str_or_empty(r.get("score_basis")) or None,
            "fund_score": fund_score,
            "score": _finite_float_or_none(r.get("score")),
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

    return signals, scan_date_iso, _scan_is_stale([scan_date_iso], now)


_SCAN_READ_LOCK = threading.Lock()


def _saved_scan():
    # Capture the diagnostics on the same worker as the read. A concurrent
    # request must not attach another workspace revision's status to this one.
    with _SCAN_READ_LOCK:
        result = _load_latest_short_signals()
        return result, dict(_SIGNAL_CACHE_STATE), dict(_ML_CAPABILITY_STATE)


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
async def get_signals(cached_only: bool = False):
    (cached, scan_date, is_stale), state, capability = await asyncio.to_thread(_saved_scan)
    if cached is not None:
        return {
            "status": "success",
            "data": cached,
            "meta": {
                "source": "cache",
                "scan_date": scan_date,
                "is_stale": is_stale,
                # 快取路徑失敗（卡片損毀 / CSV 讀不到）會退回即時掃描；此處揭露曾發生的失敗。
                "has_screen": state.pop("screen", False),
                "cache_state": state,
                "ml_capability": capability,
            },
        }

    from core.data_router import _offline
    if cached_only or _offline():
        failed = state.get("status") != "OK"
        missing = "OFFLINE_NO_SCAN" if _offline() else "NO_SAVED_SCAN"
        return {
            "status": "error" if failed else "unavailable",
            "data": None,
            "meta": {
                "source": "none", "scan_date": scan_date, "scan_skipped": True,
                "timed_out": False, "scan_failed": failed,
                "reason": "SCAN_CACHE_UNREADABLE" if failed else missing,
            },
        }

    signals, timed_out, scan_error = await asyncio.to_thread(_run_scan_with_timeout, 120)
    meta = {
        "source": "live",
        "scan_date": market_today().isoformat(),
        "timed_out": timed_out,
        "scan_failed": bool(scan_error),
        "cache_state": state,
        "ml_capability": capability,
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
_MACD_CACHE_FILE = RUNTIME_ROOT / "data/cache/latest_macd_candidates.json"
_MACD_LOCK = threading.RLock()
_MACD_LIMIT = 300


def _load_persisted_macd_candidates(max_age_hours: float = 24.0):
    from api.services.macd_radar import digest

    if not _MACD_CACHE_FILE.is_file() or _MACD_CACHE_FILE.is_symlink():
        _MACD_PERSIST_STATE.update(status="MISSING", reason=None)
        return None
    try:
        age = (time.time() - _MACD_CACHE_FILE.stat().st_mtime) / 3600
        payload = json.loads(_MACD_CACHE_FILE.read_text(encoding="utf-8"))
        data, meta = payload["data"], payload["meta"]
        if (not isinstance(data, list) or not isinstance(meta, dict)
                or digest([data, meta]) != payload.get("checksum")):
            _MACD_PERSIST_STATE.update(status="CORRUPT", reason="INVALID_SNAPSHOT")
            return None
        if not 0 <= age <= max_age_hours:
            _MACD_PERSIST_STATE.update(status="EXPIRED", reason=None)
            return None
        _MACD_PERSIST_STATE.update(status="OK", reason=None)
        return data, meta
    except (TypeError, KeyError, ValueError, OSError) as exc:
        _MACD_PERSIST_STATE.update(status="READ_ERROR", reason=type(exc).__name__)
        logger.warning("MACD snapshot read failed (%s)", type(exc).__name__)
        return None


def refresh_macd_candidates_cache(limit_universe: int = 300, persist: bool = True, max_workers: int = 8):
    """Only publish a screen that used one revision of the underlying quotes."""
    from api.services import macd_radar
    from core.atomic_storage import atomic_write

    with _MACD_LOCK:
        for _ in range(2):
            batch = macd_radar.inputs(limit_universe)
            data, meta = macd_radar.scan(batch, max_workers)
            if batch.revision == macd_radar.inputs(limit_universe).revision:
                break
        else:
            return [], {**meta, "is_stale": True, "reason": "INPUTS_CHANGED"}

        if not meta["completed_symbols"]:
            return data, meta
        if persist and not FROZEN_DEMO:
            try:
                checksum = macd_radar.digest([data, meta])
                raw = json.dumps({"data": data, "meta": meta, "checksum": checksum},
                                 ensure_ascii=False, allow_nan=False).encode("utf-8")
                atomic_write(_MACD_CACHE_FILE, raw)
                _MACD_PERSIST_STATE.update(status="OK", reason=None)
            except (TypeError, ValueError, OSError) as exc:
                meta["persist_error"] = type(exc).__name__
                _MACD_PERSIST_STATE.update(status="WRITE_ERROR", reason=meta["persist_error"])
                logger.warning("MACD snapshot write failed (%s)", type(exc).__name__)
        _MACD_CANDIDATES_CACHE.update(ts=time.time(), data=data, meta=meta)
        return data, meta


def publish_macd_watchlist():
    """A scheduler must not mark a missing or unwritten report as successful."""
    if FROZEN_DEMO:
        raise RuntimeError("READ_ONLY_DEMO")
    _, meta = refresh_macd_candidates_cache(_MACD_LIMIT, persist=True)
    if meta.get("is_stale") or not meta.get("completed_symbols") or meta.get("persist_error"):
        raise RuntimeError(meta.get("reason") or meta.get("persist_error") or "NO_COMPLETE_HISTORIES")
    print(f"[MACD] {meta['as_of_date']} 完成 {meta['completed_symbols']}/{meta['scanned_universe']} 檔，"
          f"待突破 {meta['total_pending']} 檔，當日確認 {meta['total_confirmed']} 檔")


def _macd_snapshot():
    from api.services.macd_radar import inputs

    with _MACD_LOCK:
        batch = inputs(_MACD_LIMIT)

        def valid(meta):
            return (isinstance(meta, dict) and not meta.get("is_stale")
                    and meta.get("revision") == batch.revision
                    and meta.get("as_of_date") == batch.session)

        cache = _MACD_CANDIDATES_CACHE
        if (cache.get("data") is not None and valid(cache.get("meta"))
                and 0 <= time.time() - cache["ts"] < _MACD_CANDIDATES_TTL):
            data, meta = cache["data"], cache["meta"]
        else:
            saved = _load_persisted_macd_candidates()
            if saved is not None and valid(saved[1]):
                data, meta = saved
                cache.update(ts=time.time(), data=data, meta=meta)
            else:
                data, meta = refresh_macd_candidates_cache(_MACD_LIMIT, True)
        public = {k: v for k, v in meta.items() if k != "revision"}
        public["persisted_cache"] = dict(_MACD_PERSIST_STATE)
        return data, public


@router.get("/api/signals/macd_candidates")
async def get_macd_candidates(status: Optional[str] = "SIGNAL_PENDING", limit: int = 50):
    """The same coverage and status rules apply to local, memory and fresh results."""
    if status not in ("all", "LONG", "SIGNAL_PENDING") or type(limit) is not int or limit < 1:
        from fastapi import HTTPException
        raise HTTPException(status_code=422, detail="Invalid MACD status or limit")
    data, meta = await asyncio.to_thread(_macd_snapshot)
    scanned = int(meta.get("scanned_universe") or 0)
    failed = int(meta.get("failed_symbols") or 0)
    completed = int(meta.get("completed_symbols", scanned - failed))
    if meta.get("is_stale") or not scanned or completed <= 0:
        errors = meta.get("failure_counts") or {}
        broken = failed > 0 and (not errors or errors.get("CALCULATION_FAILED", 0) == failed)
        meta.setdefault("reason", "NO_SYMBOLS" if not scanned else "NO_COMPLETE_HISTORIES")
        return {"status": "error" if broken else "unavailable", "data": None, "meta": meta}
    if failed:
        meta["partial"] = True
    filtered = data if status == "all" else [r for r in data if r["symbol_status"] == status]
    return {"status": "success", "data": filtered[:limit], "meta": meta}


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
    from core.data_loader import exchange_history_path, read_exchange_history
    from core.paths import file_revision
    from core.data_router import _offline

    official_path = None if FROZEN_DEMO else exchange_history_path("TAIEX")
    current_mtime = tuple(file_revision(path) for path in (
        taiex_path, official_path, strat_db_p, strat_wal_p,
    ))
    if (_performance_cache is not None and any(current_mtime[:2])
            and current_mtime == _performance_cache_mtime):
        return {"status": "success", "data": _performance_cache}

    # Never combine a share series with a monetary amount or stitch unverified
    # CSV sessions into an exchange-certified import. Use one complete track.
    official = read_exchange_history("TAIEX") if official_path is not None else None
    df = None
    if taiex_path.is_file() and taiex_path.stat().st_size > 0:
        try:
            df = pd.read_csv(taiex_path, usecols=["date", "close"])
            df["date"] = pd.to_datetime(df["date"])
        except (OSError, TypeError, ValueError) as exc:
            logger.warning("[performance] Could not read TAIEX.csv (%s)", type(exc).__name__)
            df = None
            if official is None:
                return _performance_unavailable("加權指數格式無法核對", "請確認 TAIEX.csv 的日期與收盤價。")
    if official is not None and (df is None or df.empty or official["date"].max() >= df["date"].max()):
        df = official
    if df is None or df.empty:
        if FROZEN_DEMO:
            return _performance_unavailable("示範快照缺少加權指數", "請重新建立示範工作區。")
        if not _offline():
            try:
                from tools.fetch_taiex_cache import fetch_taiex_history
                rows = fetch_taiex_history()
                if rows:
                    df = pd.DataFrame(rows, columns=["date", "close"])
                    df["date"] = pd.to_datetime(df["date"])
            except Exception as exc:
                logger.warning("[performance] Benchmark fetch failed (%s)", type(exc).__name__)
                df = None
        if df is None or df.empty:
            return _performance_unavailable(
                "尚無可核對的加權指數收盤價", "請在可連網的終端機執行 quantos sync --type index。"
            )

    from api.services.equity_service import aligned_performance, historical_review

    try:
        if FROZEN_DEMO:
            from core.replay_attribution import verified_replay
            observations, decisions, exits, _ = verified_replay(strat_db_p)
        else:
            observations = db_query(
                "SELECT date, cash, market_value, total_equity FROM portfolio_equity ORDER BY date"
            )
            exits = db_query("SELECT exit_date FROM trade_records WHERE exit_date IS NOT NULL")
        result = aligned_performance(df, observations, exits, frozen=FROZEN_DEMO)
        if FROZEN_DEMO:
            result["review"] = historical_review(observations, decisions, exits)
    except Exception as exc:
        logger.warning("Equity alignment failed (%s): %s", type(exc).__name__, exc)
        return _performance_unavailable("無法核對逐日淨值與基準價格", "請檢查回測批次、交易日期及價格。")
    _performance_cache = result
    _performance_cache_mtime = current_mtime
    return {"status": "success", "data": _performance_cache}


def _trade_side(row):
    signs = {(v > 0) - (v < 0) for v in (row.get(k) for k in ("short", "mid", "long"))
             if isinstance(v, (float, int)) and v and math.isfinite(v)}
    return signs.pop() if len(signs) == 1 else None


def _closing_mark(dates, closes, entered, cutoff):
    """Only a unique, positive closing observation inside the holding period can mark a trade."""
    start = _date.fromisoformat(str(entered)[:10])
    bars = {}
    for day, close in zip(dates, closes, strict=True):
        day = _date.fromisoformat(str(day)[:10])
        if start <= day <= cutoff and is_trading_day(day):
            bars[day] = close if day not in bars else None
    if not bars:
        return None, None
    day = max(bars)
    price = float(bars[day]) if bars[day] is not None else None
    if price is None or not math.isfinite(price) or price <= 0:
        return None, None
    return price, day.isoformat()


@router.get("/api/execution")
def get_execution(start: str = "", end: str = ""):
    where_sql, params = "", []
    if start:
        where_sql += " WHERE date >= ?"
        params.append(start)
    if end:
        where_sql += (" AND " if where_sql else " WHERE ") + " date <= ?"
        params.append(end)

    demo_fields = (
        ", d.signal_date, d.run_id, d.pnl_net, d.costs, d.entry_fill, d.exit_fill, d.exit_reference,"
        " d.fixed_slippage_twd, d.impact_ticks_twd, d.commission_twd, d.tax_twd" if FROZEN_DEMO else ""
    )
    demo_join = " JOIN demo_fills d ON d.trade_id=trade_records.id" if FROZEN_DEMO else ""
    try:
        trades_db = db_query(
            f"""SELECT stock_id, date, entry_price, atr_at_entry, stop_multiplier,
                      exit_date, exit_price, exit_reason, pnl_pct, regime_at_entry, confidence, confidence_effective,
                      short, mid, long, quantity{demo_fields}
               FROM trade_records{demo_join}{where_sql} ORDER BY date DESC, id DESC""",
            tuple(params), strict=True,
        )
    except Exception:
        return {"status": "DATA_UNAVAILABLE", "reason": "LEDGER_UNAVAILABLE", "data": None}

    cutoff = settled_session()
    trades = []
    for t in trades_db:
        entry = t.get("entry_price")
        exit_p = t.get("exit_price")
        pnl = t.get("pnl_pct")
        direction = _trade_side(t)
        period = next((k for k in ("long", "mid", "short") if t.get(k)), None)
        status = "CLOSED" if t.get("exit_date") else ("PENDING" if entry is None else "OPEN")
        pnl_val = mark_date = pnl_reason = None
        pnl_status = "UNAVAILABLE"
        if status == "CLOSED":
            if isinstance(pnl, (float, int)) and math.isfinite(pnl):
                pnl_val, pnl_status = round(pnl, 2), "OK"
            else:
                pnl_reason = "CLOSED_TRADE_WITHOUT_PNL"
        elif status == "PENDING":
            pnl_reason = "AWAITING_ENTRY"
        elif not isinstance(entry, (int, float)) or not math.isfinite(entry) or entry <= 0:
            pnl_reason = "INVALID_ENTRY_PRICE"
        elif direction is None:
            pnl_reason = "UNKNOWN_DIRECTION"
        else:
            sid = str(t.get("stock_id", "")).partition(" ")[0]
            cp_file = PRICE_CACHE_DIR / f"{sid}.csv"
            source = "PRICE_CACHE_READ" if cp_file.exists() else "DATA_ROUTER"
            try:
                if source == "PRICE_CACHE_READ":
                    import pandas as pd
                    frame = pd.read_csv(cp_file, usecols=["date", "close"])
                    days, closes = frame["date"], frame["close"]
                else:
                    from core.data_router import DataRouter
                    days, _, _, _, closes, _ = DataRouter().get_ohlcv(sid)
                close, mark_date = _closing_mark(days, closes, t["date"], cutoff)
                if close is None:
                    pnl_reason = "NO_VALID_MARK"
                else:
                    pnl_val = round((close - entry) / entry * 100 * direction, 2)
                    pnl_status = "MARK_TO_MARKET"
            except Exception as exc:
                pnl_reason = f"{source}_ERROR:{type(exc).__name__}"
                logger.warning("[execution] %s %s", sid, pnl_reason)

        trades.append({
            "stock_id": t.get("stock_id"),
            "date": t.get("date"),
            "signal_date": t.get("signal_date"),
            "run_id": t.get("run_id"),
            "pnl_net": t.get("pnl_net"),
            "costs": t.get("costs"),
            "quantity": t.get("quantity"),
            "entry_price": entry,
            "exit_price": exit_p,
            "exit_date": t.get("exit_date"),
            "exit_reason": t.get("exit_reason"),
            "pnl_pct": pnl_val,
            "pnl_status": pnl_status,
            "mark_date": mark_date,
            "pnl_reason": pnl_reason,
            "status": status,
            "regime": t.get("regime_at_entry"),
            "direction": direction,
            "period": period,
            "confidence": t.get("confidence"),
            "confidence_effective": t.get("confidence_effective"),
            # 前端 Execution.tsx 相容欄位
            "price": t.get("entry_fill", entry),
            "exec_price": t.get("exit_fill", exit_p),
            **({
                "fixed_slippage_twd": t["fixed_slippage_twd"],
                "impact_ticks_twd": t["impact_ticks_twd"],
                "commission_twd": t["commission_twd"],
                "tax_twd": t["tax_twd"],
                "gap_haircut_twd": round(direction * (t["exit_fill"] - t["exit_reference"]) * t["quantity"], 2) if direction else None,
            } if FROZEN_DEMO else {}),
            "slip_pct": f"{pnl_val:+.1f}%" if pnl_val is not None else None,
            "slip_type": "gain" if (pnl_val and pnl_val > 0) else ("loss" if (pnl_val and pnl_val < 0) else ("pending" if status == "OPEN" else "neutral")),
            "reason": t.get("exit_reason") or t.get("regime_at_entry") or "",
        })

    return {"status": "success", "data": trades}


@router.get("/api/exec_stats")
def get_exec_stats():
    try:
        rows = db_query(
            "SELECT entry_price, exit_price, short, mid, long FROM trade_records "
            "WHERE exit_date IS NOT NULL", strict=True,
        )
        trade_count = db_query("SELECT COUNT(*) as cnt FROM trade_records", strict=True)[0]["cnt"]
    except Exception:
        return {"status": "DATA_UNAVAILABLE", "reason": "LEDGER_UNAVAILABLE", "data": None}

    avg_ret = None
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
            direction = _trade_side(r)
            if direction is None or not all(math.isfinite(p) and p > 0 for p in (entry_f, exit_f)):
                invalid_rows += 1
                invalid_reasons.append("UNKNOWN_DIRECTION" if direction is None else "INVALID_PRICE")
                continue
            returns.append((exit_f - entry_f) / entry_f * 100 * direction)
        if returns:
            avg_ret = round(sum(returns) / len(returns), 3)
            avg_slip_status = "NO_REFERENCE_PRICE"
        else:
            avg_slip_status = "NO_VALID_ROWS"
    else:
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
            "avg_gross_return_pct": avg_ret,
            "avg_slip": None,
            "avg_slip_status": avg_slip_status,
            "sys_slippage_pct": sys_slip,
            "round_trip_cost_pct": round_trip_pct,
            "slippage_status": slippage_status,
            "slippage_error": slippage_error,
        }
    }


def _walkforward_unavailable(reason, message, *, error=False):
    from taiwan_strategy.backtest.walkforward import WalkForwardResult, walkforward_summary_to_dict

    data = walkforward_summary_to_dict(WalkForwardResult(recommendation="ERROR" if error else "DATA_UNAVAILABLE"))
    data.update(source="error" if error else "empty", reason=reason)
    return {"status": "error" if error else "unavailable", "message": message, "data": data}


def _walkforward_files(folder: Path):
    inputs = folder / "signals.parquet"
    prices = folder / "prices"
    if not inputs.is_file() or not prices.is_dir():
        return ()
    files = [inputs, *sorted(prices.glob("*.parquet"))]
    signatures = []
    for path in files:
        stat = path.stat()
        signatures.append((path, stat.st_mtime_ns, stat.st_size, stat.st_ino))
    return tuple(signatures)


@router.get("/api/walkforward")
def get_walkforward():
    """Share an expensive fit only while the exact underlying dataset still exists."""
    import pandas as pd
    from taiwan_strategy.backtest.engine import BacktestConfig, REPLAY_CAPITAL_TWD
    from taiwan_strategy.backtest.walkforward import (
        DEFAULT_TRAIN_DAYS, DEFAULT_TEST_DAYS, MIN_WINDOWS, run_walk_forward, walkforward_summary_to_dict,
    )

    folder = Path("data/results/walkforward").resolve()
    try:
        with _WALKFORWARD_LOCK:
            key = _walkforward_files(folder)
            if not key:
                return _walkforward_unavailable(
                    "WALKFORWARD_CACHE_MISSING", "Missing walk-forward signals.parquet or prices/.",
                )
            cache = _WALKFORWARD_CACHE
            if key == cache["key"] and time.monotonic() - cache["ts"] < _WALKFORWARD_TTL:
                return cache["result"]

            signals = pd.read_parquet(key[0][0])
            prices = {p.stem: pd.read_parquet(p) for p, *_ in key[1:]}
            if signals.empty or not prices or not any(len(frame) for frame in prices.values()):
                return _walkforward_unavailable("WALKFORWARD_INPUT_EMPTY", "Walk-forward inputs are empty.")

            # Exclude the indicator warm-up, but keep all sessions after the last signal.
            start = pd.to_datetime(signals.signal_date).min().date().isoformat()
            sessions = {
                day for frame in prices.values()
                for day in pd.to_datetime(frame.date).dt.strftime("%Y-%m-%d") if day >= start
            }
            if not sessions:
                return _walkforward_unavailable("WALKFORWARD_INPUT_EMPTY", "No sessions in the scan interval.")
            cfg = BacktestConfig(start_date=start, end_date=max(sessions), initial_capital=REPLAY_CAPITAL_TWD)
            options = {}
            if len(sessions) < DEFAULT_TRAIN_DAYS + MIN_WINDOWS * DEFAULT_TEST_DAYS:
                options = {"train_days": 80, "test_days": 30, "step_days": 30}
            wf = run_walk_forward(signals, prices, cfg, **options)
            if key != _walkforward_files(folder):
                return _walkforward_unavailable("WALKFORWARD_INPUT_CHANGED", "Inputs changed during validation.")
            data = walkforward_summary_to_dict(wf)
            data.update(initial_capital_twd=cfg.initial_capital, precommitted_open=cfg.locks_open)
            data["source"] = "real_backfill" if wf.windows else "insufficient"
            response = {"status": "success" if wf.windows else "unavailable", "data": data}
            cache.update(key=key, ts=time.monotonic(), result=response)
            return response
    except Exception as exc:
        from api.middleware.security import sanitize_error_detail
        return _walkforward_unavailable(
            "WALKFORWARD_INTERNAL_ERROR", sanitize_error_detail(logger, "api/walkforward", exc), error=True,
        )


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
        "SELECT pnl_pct FROM trade_records WHERE pnl_pct IS NOT NULL AND exit_date IS NOT NULL "
        "ORDER BY exit_date DESC, id DESC LIMIT 20"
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
