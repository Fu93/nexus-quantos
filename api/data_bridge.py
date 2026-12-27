"""
Data Bridge Layer for Nexus QuantOS
Safely interacts with underlying data stores (SQLite, JSON reports, CSVs)
without modifying any core execution logic or database schemas.
"""

import os
import re
import glob
import json
import logging
import math
import sqlite3
import datetime
from typing import Dict, Any, List, Optional
from core import paths
from core.db_helper import db_session, get_db_connection

logger = logging.getLogger("twquant.api.data_bridge")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = str(paths.DATA_DIR)
REPORTS_DIR = str(paths.RUNTIME_ROOT / "reports")
LOGS_DIR = str(paths.RUNTIME_ROOT / "logs")


def get_system_health() -> Dict[str, Any]:
    """Diagnose core system health, database presence, and module readiness."""
    from core.product_readiness import check_product_readiness

    readiness = check_product_readiness()
    core_dir = os.path.join(BASE_DIR, "core")
    active_module_count = len([
        name for name in os.listdir(core_dir)
        if name.endswith(".py") and name != "__init__.py"
    ]) if os.path.isdir(core_dir) else 0
    health: Dict[str, Any] = {
        "status": "healthy" if readiness["ready"] else "degraded",
        "timestamp": datetime.datetime.now().isoformat(),
        "databases": {},
        "latest_report_date": None,
        "active_modules_count": active_module_count,
        "paper_only": readiness["paper_only"],
        "readiness": readiness,
    }

    # Check key database files
    for db_name in ["signals.db", "crypto_signals.db", "circuit_breaker.db", "market_data.db"]:
        db_path = os.path.join(DATA_DIR, db_name)
        if os.path.exists(db_path):
            try:
                conn = get_db_connection(db_path, readonly=True)
                cur = conn.cursor()
                cur.execute("SELECT count(*) FROM sqlite_master WHERE type='table'")
                table_cnt = cur.fetchone()[0]
                conn.close()
                health["databases"][db_name] = {"available": True, "tables": table_cnt}
            except Exception as e:
                health["databases"][db_name] = {"available": False, "error": f"DB_PROBE_FAILED ({type(e).__name__})"}
        else:
            health["databases"][db_name] = {"available": False, "error": "Not found"}

    # Check latest report directory
    if os.path.exists(REPORTS_DIR):
        date_dirs = sorted([d for d in os.listdir(REPORTS_DIR) if d.startswith("202") and os.path.isdir(os.path.join(REPORTS_DIR, d))])
        if date_dirs:
            health["latest_report_date"] = date_dirs[-1]

    return health


def get_latest_market_scan() -> Dict[str, Any]:
    """Retrieve the most recent multi-factor market scan and regime data."""
    result: Dict[str, Any] = {
        "date": None,
        "regime": "多頭 (Bull)",
        "summary": {},
        "top_stocks": [],
        "pipeline_stages": {}
    }

    if not os.path.exists(REPORTS_DIR):
        return result

    date_dirs = sorted([d for d in os.listdir(REPORTS_DIR) if d.startswith("202") and os.path.isdir(os.path.join(REPORTS_DIR, d))])
    if not date_dirs:
        return result

    latest_date = date_dirs[-1]
    result["date"] = latest_date
    date_path = os.path.join(REPORTS_DIR, latest_date)

    # Search for latest pipeline and dashboard data json files
    pipeline_files = sorted(glob.glob(os.path.join(date_path, "pipeline_*_data.json")))
    dashboard_files = sorted(glob.glob(os.path.join(date_path, "dashboard_*_data.json")))

    if pipeline_files:
        try:
            with open(pipeline_files[-1], "r", encoding="utf-8") as f:
                pdata = json.load(f)
                result["regime"] = pdata.get("regime", result["regime"])
                result["pipeline_stages"] = {
                    "initial": pdata.get("initial", 0),
                    "stage1": pdata.get("stage1", 0),
                    "stage2": pdata.get("stage2", 0),
                    "final": pdata.get("final", 0)
                }
        except Exception:
            pass

    if dashboard_files:
        try:
            with open(dashboard_files[-1], "r", encoding="utf-8") as f:
                ddata = json.load(f)
                result["summary"] = {
                    "regime": ddata.get("regime"),
                    "top_count": ddata.get("top"),
                    "duration_s": ddata.get("duration_s")
                }
        except Exception:
            pass

    # Read decision markdown cards or decision json if available
    md_files = sorted(glob.glob(os.path.join(date_path, "dashboard_*.md")))
    if md_files:
        try:
            with open(md_files[-1], "r", encoding="utf-8") as f:
                result["report_markdown"] = f.read()
        except Exception:
            pass

    return result


def _recorded_signal(row, now):
    """Decode recorder columns without guessing the direction, weights or funding units."""
    stamp = row["ts"]
    when = datetime.datetime.strptime(stamp, "%Y-%m-%d %H:%M")
    if stamp != when.strftime("%Y-%m-%d %H:%M") or when > now:
        raise ValueError("INVALID_SIGNAL_TIME")
    symbol, side = row["symbol"], str(row["direction"]).upper()
    if not isinstance(symbol, str) or not re.fullmatch("[A-Z0-9]{2,16}USDT", symbol) or side not in ("LONG", "SHORT"):
        raise ValueError("INVALID_SIGNAL_IDENTITY")
    for field in ("price", "stop", "target", "funding", "side_score"):
        value = row.get(field)
        if value is None and field != "price":
            continue
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("INVALID_SIGNAL_NUMBER")
        if field in ("price", "stop", "target") and value <= 0:
            raise ValueError("INVALID_SIGNAL_PRICE")
    if row.get("side_score") is not None and not 0 <= row["side_score"] <= 100:
        raise ValueError("INVALID_SIGNAL_SCORE")
    stop, target = row.get("stop"), row.get("target")
    if stop and target and not (stop < target if side == "LONG" else stop > target):
        raise ValueError("INVALID_SIGNAL_BARRIERS")
    return {
        "symbol": symbol, "side": side, "timestamp": stamp, "price": row["price"],
        "sl": stop, "tp": target, "score": row.get("side_score"),
        "funding": row.get("funding"), "funding_pct": row.get("funding"),
        "degraded": bool(row.get("degraded")),
    }


def get_crypto_signals(limit: int = 50) -> Dict[str, Any]:
    """Read dated, locally recorded signals. No archive is bundled with the frozen demo."""
    from core.market_time import now_naive

    def missing(reason):
        return {"status": "DATA_UNAVAILABLE", "reason": reason, "signals": [], "total_recorded": None,
                "streak_state": None, "basis": "RECORDED_HISTORY"}

    if paths.FROZEN_DEMO:
        return missing("NO_DEMO_CRYPTO_HISTORY")
    if type(limit) is not int or not 1 <= limit <= 200:
        return missing("INVALID_SIGNAL_LIMIT")
    db_path = os.path.join(DATA_DIR, "crypto_signals.db")
    if not os.path.isfile(db_path) or os.path.islink(db_path):
        return missing("NO_CRYPTO_ARCHIVE")
    try:
        with db_session(db_path, readonly=True, row_factory=True, commit_on_exit=False) as conn:
            conn.execute("BEGIN")
            columns = {r["name"] for r in conn.execute("PRAGMA table_info(crypto_sig)")}
            if not {"symbol", "direction", "price", "ts"} <= columns:
                return missing("INVALID_CRYPTO_ARCHIVE")
            count = conn.execute("SELECT count(*) FROM crypto_sig").fetchone()[0]
            now = now_naive()
            signals = [_recorded_signal(dict(r), now) for r in conn.execute(
                "SELECT * FROM crypto_sig ORDER BY ts DESC, rowid DESC LIMIT ?", (limit,)
            )]
    except (OSError, ValueError, KeyError, TypeError, OverflowError, sqlite3.Error) as exc:
        logger.warning("Recorded crypto signals unavailable (%s)", type(exc).__name__)
        return missing("INVALID_CRYPTO_ARCHIVE")
    streak = None
    path = os.path.join(DATA_DIR, "crypto_streak_state.json")
    if os.path.isfile(path) and not os.path.islink(path):
        try:
            with open(path, encoding="utf-8") as f:
                obj = json.load(f)
            json.dumps(obj, allow_nan=False)
            if isinstance(obj, dict):
                streak = obj
        except (OSError, ValueError, TypeError, RecursionError):
            logger.warning("Unreadable crypto streak history")
    return {"status": "success", "basis": "RECORDED_HISTORY", "timezone": "Asia/Taipei",
            "signals": signals, "streak_state": streak, "total_recorded": count}


def get_paper_trading_summary() -> Dict[str, Any]:
    """Read paper trading logs and open positions."""
    summary: Dict[str, Any] = {
        "open_positions": [],
        "closed_trades": [],
        "win_rate": 0.0,
        "total_pnl": 0.0,
        "circuit_breaker": {"active": False, "status": "NORMAL"}
    }

    # Circuit breaker state
    cb_path = os.path.join(DATA_DIR, "circuit_breaker.db")
    if os.path.exists(cb_path):
        try:
            conn = get_db_connection(cb_path, readonly=True)
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = [r[0] for r in cur.fetchall()]
            if "circuit_breaker" in tables:
                cur.execute("SELECT * FROM circuit_breaker ORDER BY rowid DESC LIMIT 1")
                row = cur.fetchone()
                if row:
                    summary["circuit_breaker"]["last_state"] = str(row)
            conn.close()
        except Exception:
            pass

    return summary
