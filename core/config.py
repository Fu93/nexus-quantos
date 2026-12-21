# -*- coding: utf-8 -*-
"""
core/config.py - 系統配置與環境變數統一管理
================================================================================
提供全系統安全的設定與憑證載入：
1. 自動載入專案根目錄之 .env 檔案（無須強制依賴第三方套件）。
2. 提供型別安全取得函式（get_str, get_int, get_float, get_bool）。
3. 敏感密鑰遮罩工具，防止日誌與終端意外洩露 API Key。
"""

import os
import sys
from typing import Optional, Any

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def load_dotenv(dotenv_path: Optional[str] = None, override: bool = False) -> bool:
    """
    從 .env 載入環境變數。若系統已安裝 python-dotenv 則優先使用，
    否則採用原生安全解析器。
    
    :param dotenv_path: 指定 .env 路徑；若為 None 則自動尋找根目錄 .env
    :param override: 若環境變數已存在，是否覆蓋 (預設 False)
    :return: 是否成功讀取檔案
    """
    if dotenv_path is None:
        dotenv_path = os.path.join(_ROOT, ".env")
        
    if not os.path.isfile(dotenv_path):
        return False

    try:
        from dotenv import load_dotenv as _ext_load
        return _ext_load(dotenv_path, override=override)
    except ImportError:
        pass

    # 原生解析 fallback
    try:
        with open(dotenv_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    key, val = line.split("=", 1)
                    key = key.strip()
                    val = val.strip()
                    # 處理引號
                    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
                        val = val[1:-1]
                    if override or key not in os.environ:
                        os.environ[key] = val
        return True
    except Exception:
        return False


def get_str(key: str, default: str = "") -> str:
    """取得字串環境變數"""
    return os.getenv(key, default)


def get_int(key: str, default: int = 0) -> int:
    """取得整數環境變數 (支援整數字串與小數字串安全轉換)"""
    val = os.getenv(key)
    if val is None or val.strip() == "":
        return default
    try:
        return int(float(val.strip()))
    except (ValueError, TypeError):
        return default


def get_float(key: str, default: float = 0.0) -> float:
    """取得浮點數環境變數"""
    val = os.getenv(key)
    if val is None or val.strip() == "":
        return default
    try:
        return float(val.strip())
    except ValueError:
        return default


def get_bool(key: str, default: bool = False) -> bool:
    """取得布林環境變數 (支援 1/0, true/false, yes/no)"""
    val = os.getenv(key)
    if val is None:
        return default
    val = val.strip().lower()
    if val in ("1", "true", "yes", "on", "y"):
        return True
    if val in ("0", "false", "no", "off", "n"):
        return False
    return default


def mask_secret(secret: Optional[str], show_start: int = 3, show_end: int = 3) -> str:
    """遮罩敏感字串 (如 API 金鑰或密碼)，用於安全日誌輸出"""
    if not secret:
        return "<EMPTY>"
    length = len(secret)
    if length <= (show_start + show_end):
        return "***"
    return f"{secret[:show_start]}...{secret[-show_end:]}"


# 自動於模組載入時嘗試載入專案根目錄之 .env
load_dotenv()
