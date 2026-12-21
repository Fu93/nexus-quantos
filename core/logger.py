import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

# Ensure logs directory exists
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _resolve_log_dir() -> Path:
    """決定日誌目錄。

    2026-10-03: 新增 `QUANTOS_LOG_DIR` 覆寫。理由是**測試隔離**——
    `crypto_futures` 改用本 logger 之後，跑測試會把 ERROR 寫進正式的
    `logs/error.log`（`tests/test_crypto_risk_wiring.py` 刻意測推播失敗路徑）。
    那與「測試污染正式帳本」是同一類問題，只是污染物是日誌。

    conftest.py 會在 pytest_configure 把此變數指向一個臨時目錄，
    因此測試的日誌輸出不會進到生產日誌；未設定時行為與從前完全相同。
    """
    override = os.environ.get("QUANTOS_LOG_DIR")
    return Path(override) if override else (PROJECT_ROOT / "logs")


LOG_DIR = _resolve_log_dir()
LOG_DIR.mkdir(parents=True, exist_ok=True)

def setup_logger(name: str) -> logging.Logger:
    """
    配置並返回一個標準化的 Logger。
    支援 Console 輸出與 RotatingFile 檔案輸出。
    """
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    # 如果此 logger 已經配置過專屬 handler，直接返回避免重複 log
    if logger.handlers:
        return logger
    
    # Formatter
    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s:%(lineno)d | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    
    # 1. Console Handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)
    
    # 2. File Handler (Rotating)
    log_file = LOG_DIR / "strategy.log"
    file_handler = RotatingFileHandler(
        log_file, maxBytes=10*1024*1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    
    # 3. Error File Handler
    error_file = LOG_DIR / "error.log"
    error_handler = RotatingFileHandler(
        error_file, maxBytes=10*1024*1024, backupCount=5, encoding="utf-8"
    )
    error_handler.setLevel(logging.ERROR)
    error_handler.setFormatter(formatter)
    logger.addHandler(error_handler)
    
    # 避免日誌向 upload
    logger.propagate = False
    
    return logger

# Global default logger
logger = setup_logger("taiwan_strategy")
