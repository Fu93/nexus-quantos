# -*- coding: utf-8 -*-
"""
api/services/terminal_cb_service.py
================================================================================
T-Terminal 可轉換公司債與選擇權希臘字母服務 (Terminal CB & Greeks Service)
================================================================================
職責：
- 查詢個股可轉債 (CB) 平價 Parity、溢價率與純債底價
- 全市場可轉債 (CB) 監控看板與折價套利雷達
- 計算可轉債 BSM 選擇權 Greeks 與 Delta 中性避險方案
"""
from typing import Dict, Any, Optional
import logging
from fastapi import HTTPException

logger = logging.getLogger("twquant.api.terminal.cb")


class TerminalCBService:
    @staticmethod
    def get_convertible_bonds(code: str) -> Dict[str, Any]:
        """查詢個股可轉換公司債 (CB) 平價 Parity、溢價率與純債底價"""
        from core.convertible_bond_engine import ConvertibleBondEngine
        clean_code = code.replace(".TWO", "").replace(".TW", "").strip()
        engine = ConvertibleBondEngine()
        cbs = engine.get_cbs_for_underlying(clean_code)
        return {
            "status": "success",
            "code": clean_code,
            "count": len(cbs),
            "convertible_bonds": cbs
        }

    @staticmethod
    def get_market_dashboard() -> Dict[str, Any]:
        """全市場可轉換公司債 (CB) 監控看板與折價套利雷達"""
        from core.convertible_bond_engine import ConvertibleBondEngine
        engine = ConvertibleBondEngine()
        return engine.get_market_cb_dashboard()

    @staticmethod
    def compute_cb_greeks(
        code: str,
        cb_code: Optional[str] = None,
        conversion_price: Optional[float] = None,
        holding_cb_bonds: int = 10,
        volatility: float = 0.30
    ) -> Dict[str, Any]:
        """計算可轉債 BSM 選擇權 Greeks 與 Delta 中性避險方案"""
        from core.cb_arbitrage_engine import AdvancedCBArbitrageEngine
        from core.data_provider import DataProvider
        from core.convertible_bond_engine import ConvertibleBondEngine

        clean_code = code.replace(".TWO", "").replace(".TW", "").strip()
        kline = DataProvider.get_kline(clean_code, days=5)
        if not kline or not kline.closes:
            raise HTTPException(status_code=404, detail=f"標的 {clean_code} 查無歷史行情，無法計算可轉債 Greeks")
        base_s = float(kline.closes[-1])

        cb_engine = ConvertibleBondEngine()
        matched_cbs = cb_engine.get_cbs_for_underlying(clean_code)
        target_item = None
        if matched_cbs:
            if cb_code:
                for item in matched_cbs:
                    if str(item.get("cb_code", "")).strip() == str(cb_code).strip():
                        target_item = item
                        break
            if not target_item:
                target_item = matched_cbs[0]

        if not target_item and (conversion_price is None or float(conversion_price) <= 0):
            raise HTTPException(status_code=404, detail=f"標的 {clean_code} 查無可轉換公司債 (CB) 發行資料 (DATA_UNAVAILABLE)")

        target_cb = target_item.get("cb_code") if target_item else str(cb_code)
        if conversion_price and float(conversion_price) > 0:
            conv_px = float(conversion_price)
        elif target_item and target_item.get("conversion_price") and float(target_item["conversion_price"]) > 0:
            conv_px = float(target_item["conversion_price"])
        else:
            raise HTTPException(status_code=400, detail=f"標的 {clean_code} 查無有效轉股價格 (conversion_price)")

        engine = AdvancedCBArbitrageEngine()
        days_to_mat = float(target_item.get("days_to_maturity", 365)) if target_item else 365.0
        ttm_years = max(0.01, round(days_to_mat / 365.0, 3))

        plan = engine.compute_delta_neutral_hedge_plan(
            symbol=clean_code,
            cb_code=target_cb,
            holding_cb_bonds=max(1, int(holding_cb_bonds)),
            stock_price=base_s,
            conversion_price=conv_px,
            time_to_maturity_years=ttm_years,
            volatility=max(0.01, float(volatility))
        )
        return {"status": "success", "data": plan}
