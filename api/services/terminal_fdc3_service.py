# -*- coding: utf-8 -*-
"""
api/services/terminal_fdc3_service.py
================================================================================
T-Terminal FDC3 2.0 桌面金融互操作性服務 (Terminal FDC3 Service)
================================================================================
職責：
- FINOS FDC3 2.0 系統色彩頻道管理 (System & User Channels)
- Context 廣播與即時狀態查詢 (fdc3.instrument, fdc3.chart)
- FDC3 Intent 解析調度 (ViewChart, ViewQuote, ViewOptionsSurface)
"""
import logging
from typing import Optional, Dict, Any

logger = logging.getLogger("twquant.api.terminal.fdc3")


class TerminalFDC3Service:
    @staticmethod
    def get_channels() -> Dict[str, Any]:
        """查詢 FINOS FDC3 2.0 系統色彩頻道狀態與當前綁定 Context"""
        from core.fdc3_desktop_bus import get_fdc3_bus
        bus = get_fdc3_bus()
        return {"status": "success", "channels": bus.get_all_channels()}

    @staticmethod
    def broadcast(channel: str, context: Dict[str, Any], sender_id: Optional[str] = "MAIN_TERMINAL") -> Dict[str, Any]:
        """廣播 FDC3 2.0 Context 至指定色彩頻道"""
        from core.fdc3_desktop_bus import get_fdc3_bus
        bus = get_fdc3_bus()
        return bus.broadcast(channel_id=channel, context=context, sender_id=sender_id)

    @staticmethod
    def get_channel_context(channel_id: str) -> Dict[str, Any]:
        """獲取指定色彩頻道目前最新的 Context"""
        from core.fdc3_desktop_bus import get_fdc3_bus
        bus = get_fdc3_bus()
        ctx = bus.get_current_context(channel_id)
        return {"status": "success", "channel": channel_id, "context": ctx}

    @staticmethod
    def raise_intent(intent: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """解析並調度 FDC3 2.0 Intent"""
        from core.fdc3_desktop_bus import get_fdc3_bus
        bus = get_fdc3_bus()
        return bus.resolve_intent(intent=intent, context=context)
