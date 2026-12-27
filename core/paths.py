"""
Unified Project Path Constants for Nexus QuantOS / Taiwan Stock Strategy
"""

from pathlib import Path
import os

_quant_home = os.getenv("QUANT_HOME")
if _quant_home and os.path.isdir(_quant_home):
    _PROJECT_ROOT = Path(_quant_home).resolve()
else:
    _PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Runtime data can be disposable while code and bundled static assets stay in place.
FROZEN_DEMO = os.getenv("QUANTOS_FROZEN_DEMO") == "1"
if FROZEN_DEMO and (not _quant_home or not Path(_quant_home).is_dir()):
    raise RuntimeError("Start an isolated demo with quantos demo")
RUNTIME_ROOT = _PROJECT_ROOT if FROZEN_DEMO else Path(__file__).resolve().parents[1]
DATA_DIR = RUNTIME_ROOT / "data"

# Trade records
TRADE_RECORDS = _PROJECT_ROOT / "data" / "cache" / "trade_records.csv"

# Cache dirs
PRICE_CACHE_DIR = _PROJECT_ROOT / "price_cache"
CACHE_DIR = _PROJECT_ROOT / "data" / "cache"

# Logs
AUTO_UPDATE_LOG_FILE = CACHE_DIR / "auto_update.log"
LOGS_DIR = _PROJECT_ROOT / "data" / "logs"

# Daily scan results
DAILY_SCAN_DIR = _PROJECT_ROOT / "data" / "results" / "daily_scan"

# Fundamental caches
FIN_CACHE_FILE = CACHE_DIR / "finance_cache.csv"
REV_CACHE_FILE = CACHE_DIR / "revenue_cache.csv"
HOLD_CACHE_FILE = CACHE_DIR / "holders_cache.csv"
VAL_CACHE_FILE = CACHE_DIR / "valuation_cache.csv"

# SQLite Strategy DB (supports QUANTOS_STRATEGY_DB_PATH override for persistent Docker volumes)
_strategy_db_env = os.getenv("QUANTOS_STRATEGY_DB_PATH")
STRATEGY_DB_PATH = (
    Path(_strategy_db_env).resolve()
    if _strategy_db_env
    else (_PROJECT_ROOT / "strategy.db")
)

# Ensure dirs exist
os.makedirs(PRICE_CACHE_DIR, exist_ok=True)
os.makedirs(CACHE_DIR, exist_ok=True)
os.makedirs(DAILY_SCAN_DIR, exist_ok=True)
os.makedirs(LOGS_DIR, exist_ok=True)


def file_revision(path):
    """Identify replacements and writes by independent CLI/server processes."""
    if path is None:
        return None
    try:
        path = Path(path)
        stat = path.lstat()
        return str(path.absolute()), stat.st_ino, stat.st_mtime_ns, stat.st_size
    except OSError:
        return None
