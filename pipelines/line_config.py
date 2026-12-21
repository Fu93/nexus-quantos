# -*- coding: utf-8 -*-
"""
line_config.py - LINE Messaging API 通知設定
優先讀取系統環境變數，確保正式上線與開源環境下敏感憑證安全
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os
try:
    import core.config  # 自動載入根目錄 .env
except Exception:
    pass

def _require_env(name: str) -> str:
    """從環境變數讀取必要凭證；未設定時明確拋出錯誤，杜絕靜默使用明文預設值。"""
    val = os.getenv(name)
    if not val:
        raise EnvironmentError(
            f"[line_config] 環境變數 {name!r} 未設定。\n"
            f"請複製 .env.example 為 .env 並填入正確憑證，或在 Shell 中執行：\n"
            f"  set {name}=your_value_here  (Windows)\n"
            f"  export {name}=your_value_here  (Linux/macOS)"
        )
    return val

LINE_CHANNEL_ID     = _require_env("LINE_CHANNEL_ID")
LINE_CHANNEL_SECRET = _require_env("LINE_CHANNEL_SECRET")
LINE_USER_ID        = _require_env("LINE_USER_ID")
