# -*- coding: utf-8 -*-
"""
api/services/terminal_security_service.py
================================================================================
T-Terminal 個股描述、結構性因子與結構防守停損服務 (Terminal Security Service)
================================================================================
職責：
- 彭博經典 Security Description 全方位個股基本面概況 (52週位置、市值、EPS、PE/PB、集保籌碼)
- 台股特有 22 檔結構性 Alpha 因子評估 (TaiwanStructuralFactors)
- 大量換手 K 棒之結構支撐錨點防守停損線計算 (VolumeCostAnchorEngine)
"""
import logging
from typing import Dict, Any, Tuple, Optional

logger = logging.getLogger("twquant.api.terminal.security")


class TerminalSecurityService:
    @staticmethod
    def get_security_description(code: str) -> Dict[str, Any]:
        """彭博經典 Security Description 全方位個股基本面概況"""
        from core.data_provider import DataProvider
        from core.securities_master import SecuritiesMaster
        from core.tdcc_shareholder_engine import get_stock_tdcc_profile

        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        sec = SecuritiesMaster.get().lookup(clean_code)
        name = sec.name if sec else clean_code
        market = sec.market if sec else "TWSE"
        # 無 SecMaster 分類時回傳 None，不自行分類為「一般產業」
        sector = sec.sector if (sec and sec.sector) else None

        kseries = DataProvider.get_cached_close_series(clean_code, days=260)
        closes = kseries[1] if (kseries and len(kseries) > 1 and kseries[1]) else []
        # 2026-10-20 (fail-closed 來源修正): 舊碼無 K 棒時用 curr_price=0.0、
        #   hi=lo=0.0、52週位置=50.0 充當「中性」，使不存在的代號也得到一份
        #   看起來量測過的 Security Description。缺價就是 None，位置也必須 None。
        curr_price = float(closes[-1]) if closes else None
        hi_52w = float(max(closes)) if closes else None
        lo_52w = float(min(closes)) if closes else None
        pct_52w = (
            round(((curr_price - lo_52w) / (hi_52w - lo_52w)) * 100.0, 1)
            if (curr_price is not None and hi_52w is not None and lo_52w is not None and hi_52w > lo_52w)
            else None
        )

        tdcc = get_stock_tdcc_profile(clean_code) or {}
        tot_shares_raw = tdcc.get("total_shares", 0)
        tot_shares = tot_shares_raw * 1000 if (0 < tot_shares_raw < 100_000_000) else tot_shares_raw
        if tot_shares <= 0:
            tot_shares = None

        capital_twd = tot_shares * 10.0 if tot_shares else None
        mcap_twd = (curr_price * tot_shares) if (tot_shares and curr_price) else None
        mcap_usd = (mcap_twd / 32.0) if mcap_twd else None

        fin = DataProvider.get_financials(clean_code)
        eps = float(fin.annualized_eps) if (fin and fin.annualized_eps is not None) else None
        pe_ratio = float(fin.pe_ratio) if (fin and getattr(fin, "pe_ratio", 0.0) > 0) else (round(curr_price / eps, 2) if (eps and eps > 0 and curr_price) else None)
        pb_ratio = float(fin.pb_ratio) if (fin and getattr(fin, "pb_ratio", 0.0) > 0) else (round(curr_price / float(fin.book_value_per_share), 2) if (fin and getattr(fin, "book_value_per_share", None) and float(fin.book_value_per_share) > 0 and curr_price) else None)
        div_yield = float(fin.dividend_yield_pct) if (fin and fin.dividend_yield_pct is not None) else None
        roe = float(fin.roe_pct) if (fin and fin.roe_pct is not None) else None

        whale_holding = float(tdcc["large_1000_ratio"]) if (tdcc and "large_1000_ratio" in tdcc and tdcc["large_1000_ratio"] is not None) else None
        retail_holding = float(tdcc["retail_10_ratio"]) if (tdcc and "retail_10_ratio" in tdcc and tdcc["retail_10_ratio"] is not None) else None
        total_shareholders = int(tdcc["total_shareholders"]) if (tdcc and "total_shareholders" in tdcc and tdcc["total_shareholders"] is not None) else None

        from core.sector_engine import SectorEngine
        sec_engine = SectorEngine()
        prof = sec_engine.get_stock_profile(clean_code) or {}
        niche = prof.get("sub_niche", "")
        chain = prof.get("supply_chain_chain", "")
        tags = prof.get("thematic_tags", [])

        bus_summary = f"{name} 為掛牌之 {sector} 企業" if sector else f"{name}（產業分類未收錄）"
        if niche:
            bus_summary += f"，主營領域涵蓋 {niche}"
        if chain:
            bus_summary += f"，居供應鏈 {chain} 地位"
        bus_summary += "。"

        # 2026-10-20 (AUDIT): 無主題標籤時不得用「{sector}相關業務」冒充營收來源；
        # 空清單 + 明確狀態，前端顯示不可用。
        primary_sources = list(tags) if tags else []
        revenue_sources_status = "SECTOR_ENGINE_THEMATIC_TAGS" if primary_sources else "UNAVAILABLE"

        return {
            "symbol": f"{clean_code}.TW" if market == "TWSE" else f"{clean_code}.TWO",
            "code": clean_code,
            "name": name,
            "exchange": market,
            "sector": sector,
            "currency": "TWD",
            "current_price": curr_price,
            "52w_high": hi_52w,
            "52w_low": lo_52w,
            "52w_position_pct": pct_52w,
            "shares_outstanding": tot_shares,
            "capital_stock_twd": capital_twd,
            "market_cap_twd": mcap_twd,
            "market_cap_usd": mcap_usd,
            "ttm_eps": eps,
            "pe_ratio": pe_ratio,
            "pb_ratio": pb_ratio,
            "dividend_yield_pct": div_yield,
            "roe_pct": roe,
            "whale_holding_ratio": whale_holding,
            "retail_holding_ratio": retail_holding,
            "total_shareholders": total_shareholders,
            "business_summary": bus_summary,
            "primary_revenue_sources": primary_sources,
            "primary_revenue_sources_status": revenue_sources_status
        }

    @staticmethod
    def get_structural_factors(code: str) -> Dict[str, Any]:
        """台股特有 22 檔結構性 Alpha 因子"""
        from core.taiwan_structural_factors import TaiwanStructuralFactors
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        return TaiwanStructuralFactors.evaluate_stock_structural_alpha(clean_code)

    @staticmethod
    def resolve_structural_initial_stop(symbol: str, entry_price: float) -> Tuple[float, Dict[str, Any]]:
        """以「大量換手 K 棒」的結構支撐錨點決定初始防守停損線"""
        fallback = round(float(entry_price) * 0.95, 2)
        code = str(symbol).upper().replace(".TWO", "").replace(".TW", "").strip()
        if not code:
            return fallback, {"source": "fallback", "reason": "無有效標的代號"}

        try:
            from core.data_provider import DataProvider
            from core.volume_cost_anchor import VolumeCostAnchorEngine

            kline = DataProvider.get_kline(code, days=200)
            n = len(getattr(kline, "closes", None) or []) if kline else 0
            if n < 22:
                return fallback, {"source": "fallback", "reason": f"K 棒不足 ({n} < 22)"}

            opens = [float(x) for x in kline.opens] if getattr(kline, "opens", None) else None
            anchor = VolumeCostAnchorEngine.find_structural_cost_anchor(
                highs=[float(x) for x in kline.highs],
                lows=[float(x) for x in kline.lows],
                closes=[float(x) for x in kline.closes],
                volumes=[float(x) for x in kline.volumes],
                opens=opens or None,
                lookback=120,
            )
            if not anchor:
                return fallback, {"source": "fallback", "reason": "未偵測到符合條件的方向性大量 K 棒"}

            stop = float(anchor.get("recommended_initial_stop") or 0.0)
            anchor_meta: Dict[str, Any] = {
                "anchor_type": anchor.get("anchor_type"),
                "bars_ago": anchor.get("bars_ago"),
                "z_score": anchor.get("z_score"),
                "support_anchor": anchor.get("support_anchor"),
                "resistance_anchor": anchor.get("resistance_anchor"),
                "dist_to_support_pct": anchor.get("dist_to_support_pct"),
                "is_healthy_pullback": anchor.get("is_healthy_pullback"),
            }
            if not (0.0 < stop < float(entry_price)):
                return fallback, {
                    "source": "fallback",
                    "reason": f"結構錨點 {stop} 未嚴格低於進場價 {entry_price}",
                    "structural_anchor": anchor_meta,
                }

            stop_dist_pct = (float(entry_price) - stop) / float(entry_price) * 100.0
            if not (2.0 <= stop_dist_pct <= 5.0):
                return fallback, {
                    "source": "fallback",
                    "reason": (f"結構錨點停損距離 {stop_dist_pct:.2f}% 超出安全帶 [2%, 5%]"
                               f"（舊預設 -5%，不得放寬）"),
                    "structural_anchor": anchor_meta,
                    "stop_dist_pct": round(stop_dist_pct, 2),
                }

            return round(stop, 2), {
                "source": "volume_cost_anchor",
                "stop_dist_pct": round(stop_dist_pct, 2),
                "structural_anchor": anchor_meta,
            }
        except Exception as e:
            logger.warning(f"[resolve_structural_initial_stop] 結構錨點計算失敗 {code}: {e}")
            return fallback, {"source": "fallback", "reason": f"計算失敗: {e}"}
