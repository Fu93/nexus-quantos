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
import sqlite3
import datetime
from typing import Dict, Any, List, Optional
from core.db_helper import get_db_connection

logger = logging.getLogger("twquant.api.data_bridge")
_SAFE_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
REPORTS_DIR = os.path.join(BASE_DIR, "reports")
LOGS_DIR = os.path.join(BASE_DIR, "logs")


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


def get_crypto_signals(limit: int = 50) -> Dict[str, Any]:
    """Retrieve recent crypto futures signals, funding rates, and streak states."""
    res: Dict[str, Any] = {
        "signals": [],
        "streak_state": {},
        "total_recorded": 0
    }

    # Streak state
    streak_path = os.path.join(DATA_DIR, "crypto_streak_state.json")
    if os.path.exists(streak_path):
        try:
            with open(streak_path, "r", encoding="utf-8") as f:
                res["streak_state"] = json.load(f)
        except Exception:
            pass

    # SQLite signals
    db_path = os.path.join(DATA_DIR, "crypto_signals.db")
    if os.path.exists(db_path):
        try:
            conn = get_db_connection(db_path, readonly=True)
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = [r[0] for r in cur.fetchall()]
            
            target_table = "crypto_sig" if "crypto_sig" in tables else (tables[0] if tables else None)

            if target_table and _SAFE_SQL_IDENT_RE.match(target_table):
                cur.execute(f'SELECT * FROM "{target_table}" ORDER BY rowid DESC LIMIT ?', (limit,))
                raw_rows = [dict(row) for row in cur.fetchall()]
                # Format fields for frontend
                formatted_signals = []
                for r in raw_rows:
                    formatted_signals.append({
                        "symbol": r.get("symbol", "--"),
                        "side": (r.get("direction") or "LONG").upper(),
                        "price": r.get("price"),
                        "pattern": f"Score: {r.get('score', '--')} | Struct: {r.get('struct', '--')}",
                        "sl": r.get("stop"),
                        "tp": r.get("target"),
                        "funding": r.get("funding"),
                        "timestamp": r.get("ts")
                    })
                res["signals"] = formatted_signals
                cur.execute(f'SELECT count(*) FROM "{target_table}"')
                res["total_recorded"] = cur.fetchone()[0]
            conn.close()
        except Exception as e:
            from api.middleware.security import sanitize_error_detail
            res["error"] = sanitize_error_detail(logger, "data_bridge:crypto_signals", e)

    return res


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
