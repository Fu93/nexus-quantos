"""
全域設定（Settings）
====================
集中讀取 .env 環境變數，提供 token / API key 等敏感資訊的單一來源。

使用方式：
    from taiwan_strategy.config.settings import get_settings
    s = get_settings()
    s.TELEGRAM_BOT_TOKEN
"""

import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    _ENV_PATH = Path(__file__).resolve().parents[2] / ".env"
    if _ENV_PATH.exists():
        load_dotenv(_ENV_PATH)
except ImportError:
    pass


class Settings:
    """設定容器（單例）"""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._init()
        return cls._instance

    def _init(self):
        # 資料來源
        self.FINMIND_TOKEN = os.getenv("FINMIND_TOKEN", "")

        # Telegram
        self.TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

        # OpenAI / LLM
        self.OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
        self.OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
        self.OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

        # 系統參數
        self.MAX_REQUESTS_PER_HOUR = int(os.getenv("MAX_REQUESTS_PER_HOUR", "500"))
        self.PRICE_LOOKBACK_DAYS = int(os.getenv("PRICE_LOOKBACK_DAYS", "730"))
        self.PRICE_BATCH_SIZE = int(os.getenv("PRICE_BATCH_SIZE", "4"))

        # 路徑
        _root = Path(__file__).resolve().parents[2]
        self.PROJECT_ROOT = _root
        self.DATA_DIR = _root / "data"
        self.OUTPUT_DIR = _root / "output"
        self.PRICE_CACHE_DIR = _root / "price_cache"
        self.AI_REPORT_DIR = _root / "ai_reports"

        # 預設 CSV 路徑（向後相容）
        self.TRADE_RECORDS = str(_root / "data" / "cache" / "trade_records.csv")
        self.PARAMS_LOG = str(_root / "data" / "cache" / "params_log.csv")
        self.FIN_CACHE_FILE = str(_root / "data" / "cache" / "finance_cache.csv")
        self.REV_CACHE_FILE = str(_root / "data" / "cache" / "revenue_cache.csv")
        self.HOLD_CACHE_FILE = str(_root / "data" / "cache" / "holders_cache.csv")
        self.VAL_CACHE_FILE = str(_root / "data" / "cache" / "valuation_cache.csv")
        self.NOTIFY_LOG_FILE = str(_root / "notify_log.csv")
        self.SUSPENDED_FILE = str(_root / "suspended_stocks.csv")
        self.REGIME_LOG_FILE = str(_root / "regime_log.csv")
        self.REGIME_OFFSETS_FILE = str(_root / "regime_offsets.json")
        self.CHECKPOINT_FILE = str(_root / "scan_checkpoint.json")

        # 衍生旗標
        self.AI_ENABLED = bool(self.OPENAI_API_KEY)
        self.TELEGRAM_ENABLED = bool(self.TELEGRAM_BOT_TOKEN and self.TELEGRAM_CHAT_ID)

        self.CACHE_TTL = {"finance": 30, "revenue": 30, "holders": 3, "valuation": 90}
        self.FINANCIAL_DISCLOSURE_DEADLINES = [(3, 31), (5, 15), (8, 14), (11, 14)]
        self.NOTIFY_COOLDOWN = {"short": 1, "mid": 3, "long": 7}

    def __repr__(self):
        return f"<Settings root={self.PROJECT_ROOT} ai={'on' if self.AI_ENABLED else 'off'} tg={'on' if self.TELEGRAM_ENABLED else 'off'}>"


def get_settings():
    return Settings()
