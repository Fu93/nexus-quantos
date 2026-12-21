# -*- coding: utf-8 -*-
"""
core/alert_dispatcher.py
統一告警發送模組 (Unified Alert Dispatcher)
支援多通道: console (預設), file log, Telegram Bot, LINE Notify
"""
import os
import logging
import urllib.request
import urllib.parse
from datetime import datetime

logger = logging.getLogger('AlertDispatcher')


class AlertDispatcher:
    """統一告警發送模組 — 支援 console / file / Telegram / LINE Notify"""

    def __init__(self, channels: list = None):
        self.channels = channels or ['console', 'file']
        self.telegram_token = os.environ.get('ALERT_TELEGRAM_TOKEN')
        self.telegram_chat_id = os.environ.get('ALERT_TELEGRAM_CHAT_ID')
        self.line_token = os.environ.get('ALERT_LINE_TOKEN')

        self.base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.data_dir = os.path.join(self.base_dir, 'data')
        self.log_file = os.path.join(self.data_dir, 'alerts.log')

        if 'file' in self.channels:
            os.makedirs(self.data_dir, exist_ok=True)

    def send(self, level: str, title: str, body: str):
        """發送告警訊息到所有已設定的頻道"""
        level = level.upper()
        if 'console' in self.channels:
            self._send_console(level, title, body)
        if 'file' in self.channels:
            self._send_file(level, title, body)
        if 'telegram' in self.channels or self.telegram_token:
            self._send_telegram(level, title, body)
        if 'line' in self.channels or self.line_token:
            self._send_line(level, title, body)

    def _send_console(self, level: str, title: str, body: str):
        """控制台輸出 — CRITICAL 紅色, WARNING 黃色"""
        color_code = '\033[0m'
        if level == 'CRITICAL':
            color_code = '\033[91m'  # RED
        elif level == 'WARNING':
            color_code = '\033[93m'  # YELLOW
        reset_code = '\033[0m'
        print(f"{color_code}[{level}] {title}: {body}{reset_code}")

    def _send_file(self, level: str, title: str, body: str):
        """寫入告警日誌檔案"""
        try:
            timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            with open(self.log_file, 'a', encoding='utf-8') as f:
                f.write(f"[{timestamp}] [{level}] {title}: {body}\n")
        except Exception as e:
            logger.error("寫入告警檔案失敗: %s", e)

    def _send_telegram(self, level: str, title: str, body: str):
        """發送到 Telegram Bot (需設定 ALERT_TELEGRAM_TOKEN + ALERT_TELEGRAM_CHAT_ID)"""
        if not self.telegram_token or not self.telegram_chat_id:
            return
        try:
            url = f"https://api.telegram.org/bot{self.telegram_token}/sendMessage"
            msg = f"*{level}* - {title}\n{body}"
            data = urllib.parse.urlencode({
                'chat_id': self.telegram_chat_id,
                'text': msg,
                'parse_mode': 'Markdown'
            }).encode('utf-8')
            req = urllib.request.Request(url, data=data)
            with urllib.request.urlopen(req, timeout=5):
                pass
        except Exception as e:
            logger.error("Telegram 告警發送失敗: %s", e)

    def _send_line(self, level: str, title: str, body: str):
        """發送到 LINE Notify (需設定 ALERT_LINE_TOKEN)"""
        if not self.line_token:
            return
        try:
            url = "https://notify-api.line.me/api/notify"
            msg = f"\n[{level}] {title}\n{body}"
            data = urllib.parse.urlencode({'message': msg}).encode('utf-8')
            headers = {'Authorization': f'Bearer {self.line_token}'}
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=5):
                pass
        except Exception as e:
            logger.error("LINE Notify 告警發送失敗: %s", e)


_default_dispatcher = None


def get_dispatcher() -> AlertDispatcher:
    """獲取全域單例 AlertDispatcher"""
    global _default_dispatcher
    if _default_dispatcher is None:
        _default_dispatcher = AlertDispatcher()
    return _default_dispatcher
