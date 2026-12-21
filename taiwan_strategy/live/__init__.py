"""
即時掃描模組 (Live)
===================
負責每日全市場掃描、訊號紀錄與通知。
"""
from .scanner import scan_market

__all__ = ["scan_market"]
