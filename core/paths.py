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

# SQLite Strategy DB
STRATEGY_DB_PATH = _PROJECT_ROOT / "strategy.db"

# Ensure dirs exist
os.makedirs(PRICE_CACHE_DIR, exist_ok=True)
os.makedirs(CACHE_DIR, exist_ok=True)
os.makedirs(DAILY_SCAN_DIR, exist_ok=True)
os.makedirs(LOGS_DIR, exist_ok=True)
