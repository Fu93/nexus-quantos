# -*- coding: utf-8 -*-
"""
core.crypto.notifier
~~~~~~~~~~~~~~~~~~~~
加密貨幣模組推播通知與破位事件統計。
包含:
  - LINE Messaging API 推播與 Access Token 動態換發快取 (notify_line, push_summary)
  - 破位/Sweep/Retest 統計事件 (log_break_event, flush_break_events)
"""

import os
import json
import time
import urllib.request
import urllib.parse
from typing import Optional

from core.db_helper import get_db_connection
from .fetcher import _log_warn, _log_err

_TOKEN_CACHE = {"tok": None, "exp": 0.0}   # 模組級快取，28天有效


def _line_token():
    """用 Channel ID+Secret 動態換 access token(30天有效)。
    模組級快取：28 天內直接重用，避免每次推播都發 HTTP 換 token。"""
    now = time.time()
    if _TOKEN_CACHE["tok"] and now < _TOKEN_CACHE["exp"]:
        return _TOKEN_CACHE["tok"]
    try:
        import line_config
        data = urllib.parse.urlencode({
            'grant_type': 'client_credentials',
            'client_id': line_config.LINE_CHANNEL_ID,
            'client_secret': line_config.LINE_CHANNEL_SECRET
        }).encode()
        req = urllib.request.Request(
            'https://api.line.me/v2/oauth/accessToken',
            data=data,
            headers={'Content-Type': 'application/x-www-form-urlencoded'}
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            tok = json.load(r)['access_token']
        _TOKEN_CACHE["tok"] = tok
        _TOKEN_CACHE["exp"] = now + 28 * 86400   # 28 天保守有效期
        return tok
    except Exception as e:
        _log_warn(f"LINE token 換發失敗: {type(e).__name__}: {e}")
        return None


def notify_line(text: str, max_len: int = 4000) -> bool:
    """發送訊息到 LINE。text 超過 max_len 自動截斷（附截斷提示）。成功回 True。"""
    try:
        import line_config
        tok = _line_token()
        if not tok:
            _log_err("LINE 推播失敗: 無法取得 access token（檢查 .env 的 LINE_CHANNEL_ID / LINE_CHANNEL_SECRET）")
            return False
        if len(text) > max_len:
            text = text[:max_len - 20] + "\n…(訊息已截斷)"
        body = json.dumps({
            'to': line_config.LINE_USER_ID,
            'messages': [{'type': 'text', 'text': text}]
        }).encode()
        req = urllib.request.Request(
            'https://api.line.me/v2/bot/message/push',
            data=body,
            headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {tok}'}
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status == 200
    except Exception as e:
        print(f"  (LINE通知失敗: {e})")
        _log_err(f"LINE 推播失敗: {type(e).__name__}: {e}")
        return False


def push_summary(text: str):
    """封裝: 推送成功與否的訊息回饋"""
    ok = notify_line(text)
    print(f"   LINE推送: {'成功' if ok else '失敗'}")


_REPO_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DB_PATH = os.path.join(_REPO_DIR, "data", "crypto_signals.db")
BREAK_EVENTS = []   # [(ts, symbol, etype)]


def log_break_event(symbol: str, etype: str):
    """記錄破位事件 (ts 釘住 Europe/London 語義)"""
    try:
        from core.market_time import now_str as _mt_now
        BREAK_EVENTS.append((_mt_now(), symbol, etype))
    except Exception:
        pass


def flush_break_events(db_path: Optional[str] = None):
    """將破位事件寫入 crypto_break_events 表(去重: 同幣同型同時段)。供統計破位→回踩出現率"""
    if not BREAK_EVENTS:
        return
    target_db = db_path or _DB_PATH
    try:
        con = get_db_connection(target_db)
        con.execute("""CREATE TABLE IF NOT EXISTS crypto_break_events (
            ts TEXT, symbol TEXT, etype TEXT, UNIQUE(ts,symbol,etype))""")
        for ts, sym, et in BREAK_EVENTS:
            con.execute("INSERT OR IGNORE INTO crypto_break_events VALUES(?,?,?)", (ts, sym, et))
        con.commit()
        con.close()
        print(f"  [統計] 破位事件紀錄 {len(BREAK_EVENTS)} 筆 (破位→回踩出現率可統計)")
    except Exception as e:
        print(f"  (破位事件寫入失敗: {e})")
