"""
[T-Terminal Institutional Engine: Phase 3]
Taiwan Intraday Odd-Lot (1-Second Call Auction) Arbitrage & Slippage Engine
(台股盤中零股 1 秒撮合價差滑價與套利清算器)
Zero-Emoji Compliance: Standard financial notation only.
"""

from typing import Dict, Any, List, Optional
import logging
import math
import numpy as np

# 2026-10-11 (摩擦 SSOT, 深度審計 Phase 3): 稅費/費率一律取自單一事實來源，
#   嚴禁各模組自行硬編（見 P1-7 ETF 0.1% vs 個股 0.3% 矛盾）。
from core.trading_constants import (
    sell_tax_rate,
    STATUTORY_COMMISSION_RATE,
    INDEX_FUTURES_TAX_RATE,
)

logger = logging.getLogger(__name__)


class OddLotArbitrageEngine:
    """
    台股盤中零股 (Odd-Lot) 5 秒集合競價價差套利與流動性穿透模型
    依據 2024 年 12 月 2 日臺灣證券交易所新制：
    盤中零股撮合間隔縮短至每 5 秒集合競價一次，大幅提升定價效率與高頻套利可行性。
    """

    def __init__(self, broker_discount: float = 0.28, min_fee_twd: float = 1.0):
        # broker_discount: 券商手續費折讓 (預設 2.8 折)
        self.broker_discount = float(broker_discount)
        self.standard_fee_rate = STATUTORY_COMMISSION_RATE  # 0.1425% (SSOT)
        self.effective_fee_rate = self.standard_fee_rate * self.broker_discount  # ~0.0399%
        # 一般個股基準稅率；實際稅率在 calculate_arbitrage_spread 內依標的別逐檔查表
        # (ETF 0.1% / 當沖 0.15% / 可轉債 0)。
        self.tax_rate_sell = sell_tax_rate()
        self.min_fee_twd = float(min_fee_twd)

    def calculate_arbitrage_spread(
        self,
        symbol: str,
        lot_price: Optional[float] = None,
        odd_price: Optional[float] = None,
        shares: int = 1000
    ) -> Dict[str, Any]:
        """
        精算整股 vs 盤中零股之即時價差、交易成本與淨套利空間
        """
        clean_code = str(symbol).replace(".TWO", "").replace(".TW", "").strip()
        lot_price_source: Optional[str] = "caller" if (lot_price is not None and lot_price > 0) else None
        rejected_sources: List[Dict[str, Any]] = []

        if lot_price is None or lot_price <= 0:
            # 2026-10-17 (P0 盤口誠實性): 只接受 LIVE/SNAPSHOT 價格；
            #   SIMULATED 盤口直接拒絕並記錄，繼續以真實 EOD 收盤價計算。
            try:
                from core.market_streamer import (
                    get_order_book,
                    snapshot_provenance,
                    PROVENANCE_LIVE,
                    PROVENANCE_SNAPSHOT,
                    PROVENANCE_SIMULATED,
                )
                ob = get_order_book(clean_code)
                snap = ob.get_snapshot()
                provenance = snapshot_provenance(snap)
                if provenance == PROVENANCE_SIMULATED:
                    logger.warning(
                        "REJECTED_SIMULATED_MARKET_DATA consumer=odd_lot_arbitrage symbol=%s",
                        clean_code,
                    )
                    rejected_sources.append({
                        "consumer": "odd_lot_arbitrage",
                        "symbol": clean_code,
                        "source": "SIMULATED",
                        "reason": "simulated order book cannot supply lot_price",
                    })
                elif provenance in (PROVENANCE_LIVE, PROVENANCE_SNAPSHOT) and snap.get("current_price", 0) > 0:
                    lot_price = float(snap["current_price"])
                    lot_price_source = "LIVE_ORDER_BOOK" if provenance == PROVENANCE_LIVE else "EOD_SNAPSHOT"
            except Exception:
                pass

        if lot_price is None or lot_price <= 0:
            from core.data_provider import DataProvider
            kline = DataProvider.get_kline(clean_code, days=1)
            if not kline or not kline.closes:
                raise ValueError(f"標的 {clean_code} 查無有效歷史行情，無法計算零股套利空間")
            lot_price = float(kline.closes[-1])
            lot_price_source = "EOD_CLOSE"

        if odd_price is None or odd_price <= 0:
            return {
                "symbol": clean_code,
                "shares": shares,
                "matching_cycle": "5_SECOND_CALL_AUCTION",
                "lot_price": round(float(lot_price), 2),
                "lot_price_source": lot_price_source,
                "rejected_sources": rejected_sources,
                "odd_price": None,
                "odd_price_source": "DATA_UNAVAILABLE",
                "price_diff_twd": 0.0,
                "spread_pct": 0.0,
                "spread_bps": 0.0,
                "friction_breakdown": {
                    "broker_discount": f"{self.broker_discount * 10:.1f}折",
                    "effective_fee_buy_twd": 0.0,
                    "effective_fee_sell_twd": 0.0,
                    "securities_tax_sell_twd": 0.0,
                    "total_friction_twd": 0.0,
                    "total_friction_bps": 0.0
                },
                "net_profit_twd": 0.0,
                "net_spread_bps": 0.0,
                "is_arbitrage_profitable": False,
                "day_trading_eligible": False,
                "inventory_required": True,
                "settlement_constraint": "依臺灣證券交易所規定，盤中零股交易不適用當日沖銷（不得現沖）。執行此套利必須事先備妥現貨底倉或融券額度以供 T+2 交割，嚴禁無底倉裸當沖。",
                "signal": "ODD_PRICE_UNAVAILABLE",
                "action_guidance": f"標的 {clean_code} 零股即時報價目前無法取得，無法計算零股套利空間。"
            }

        # 價差運算 (Spread = Odd - Lot)
        price_diff = round(odd_price - lot_price, 2)
        spread_bps = round((price_diff / lot_price) * 10000.0, 2)
        spread_pct = round((price_diff / lot_price) * 100.0, 3)

        # 單張 1,000 股總額 (TWD)
        lot_turnover = lot_price * shares
        odd_turnover = odd_price * shares

        # 摩擦成本計算 (買進手續費 + 賣出手續費 + 賣出證交稅)
        fee_buy = max(self.min_fee_twd, min(lot_turnover, odd_turnover) * self.effective_fee_rate)
        fee_sell = max(self.min_fee_twd, max(lot_turnover, odd_turnover) * self.effective_fee_rate)
        # 2026-10-11 修復(摩擦 SSOT / 不變量 4): 舊碼一律用 0.0030 → ETF(實為 0.1%)、
        #   當沖個股(0.15%)、可轉債(免稅) 全部被當一般個股課稅。套利訊號在非個股標的上的
        #   「淨套利空間」因此失真（未扣正確摩擦即為假訊號）。改逐標的別查權威稅率表。
        tax_rate_sell = sell_tax_rate(clean_code)
        tax_sell = max(lot_turnover, odd_turnover) * tax_rate_sell
        total_friction_twd = round(fee_buy + fee_sell + tax_sell, 2)
        total_friction_bps = round((total_friction_twd / lot_turnover) * 10000.0, 2)

        # 淨套利空間
        gross_profit_twd = abs(odd_turnover - lot_turnover)
        net_profit_twd = round(gross_profit_twd - total_friction_twd, 2)
        net_spread_bps = round(abs(spread_bps) - total_friction_bps, 2)

        # 套利訊號分類
        if net_profit_twd > 0 and spread_bps > total_friction_bps:
            signal = "ODD_PREMIUM_BUY_LOT_SELL_ODD"
            action_desc = (
                f"零股溢價 {spread_bps:+.1f} bps（高於摩擦成本 {total_friction_bps:.1f} bps）："
                f"買進整股 {lot_price} TWD，於零股市場以 {odd_price} TWD 拆單賣出，鎖定無風險淨利 NT$ {net_profit_twd:,.0f} 元/張"
            )
        elif net_profit_twd > 0 and spread_bps < -total_friction_bps:
            signal = "ODD_DISCOUNT_BUY_ODD_SELL_LOT"
            action_desc = (
                f"零股折價 {spread_bps:+.1f} bps（折讓超越摩擦成本）："
                f"分批吸納零股 {odd_price} TWD 湊滿整張，於整股市場以 {lot_price} TWD 賣出，鎖定無風險淨利 NT$ {net_profit_twd:,.0f} 元/張"
            )
        else:
            signal = "NO_ARBITRAGE_OPPORTUNITY"
            action_desc = (
                f"價差 {spread_bps:+.1f} bps 未突破雙邊手續費與證交稅門檻 ({total_friction_bps:.1f} bps)，處於無套利常態帶"
            )

        return {
            "symbol": clean_code,
            "shares": shares,
            "matching_cycle": "5_SECOND_CALL_AUCTION",
            "lot_price": round(float(lot_price), 2),
            "lot_price_source": lot_price_source,
            "rejected_sources": rejected_sources,
            "odd_price": round(float(odd_price), 2),
            "price_diff_twd": price_diff,
            "spread_pct": spread_pct,
            "spread_bps": spread_bps,
            "friction_breakdown": {
                "broker_discount": f"{self.broker_discount * 10:.1f}折",
                "effective_fee_buy_twd": round(fee_buy, 2),
                "effective_fee_sell_twd": round(fee_sell, 2),
                "securities_tax_sell_twd": round(tax_sell, 2),
                "total_friction_twd": total_friction_twd,
                "total_friction_bps": total_friction_bps
            },
            "net_profit_twd": net_profit_twd,
            "net_spread_bps": net_spread_bps,
            "is_arbitrage_profitable": net_profit_twd > 0,
            "day_trading_eligible": False,
            "inventory_required": True,
            "settlement_constraint": "依臺灣證券交易所規定，盤中零股交易不適用當日沖銷（不得現沖）。執行此套利必須事先備妥現貨底倉或融券額度以供 T+2 交割，嚴禁無底倉裸當沖。",
            "signal": signal,
            "action_guidance": action_desc
        }

    def evaluate_market_odd_lot_radar(
        self,
        symbols: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]:
        """
        掃描台股核心權值與熱門流動性標的之零股套利雷達
        """
        if symbols is None or len(symbols) == 0:
            symbols = ["2330", "2454", "2317", "2382", "2603", "3035", "2308", "2881"]

        radar = []
        for s in symbols:
            res = self.calculate_arbitrage_spread(s)
            radar.append({
                "symbol": res["symbol"],
                "lot_price": res["lot_price"],
                "lot_price_source": res.get("lot_price_source"),
                "rejected_sources": res.get("rejected_sources", []),
                "odd_price": res["odd_price"],
                "spread_bps": res["spread_bps"],
                "total_friction_bps": res["friction_breakdown"]["total_friction_bps"],
                "net_profit_twd": res["net_profit_twd"],
                "net_spread_bps": res["net_spread_bps"],
                "signal": res["signal"],
                "is_profitable": res["is_arbitrage_profitable"]
            })

        # 按淨套利收益率降序排列
        radar.sort(key=lambda x: x["net_spread_bps"], reverse=True)
        return radar

    def evaluate_ssf_hedged_arbitrage(
        self,
        symbol: str,
        odd_price: float,
        ssf_price: float,
        inventory_shares: int = 0,
        contracts: int = 1
    ) -> Dict[str, Any]:
        """
        個股期貨 (SSF) 與盤中零股 (Odd-Lot) 超低摩擦對沖套利模型
        台期交所個股期貨契約乘數：1 口 = 2,000 股現貨
        - 期貨交易稅：十萬分之 2 (0.002%)
        - 券商期貨手續費：約 NT$ 15 元/口
        - 相較現貨賣出證交稅 0.3%，摩擦成本降低 85% 以上！
        """
        clean_code = str(symbol).replace(".TWO", "").replace(".TW", "").strip()
        shares = contracts * 2000
        odd_px = float(odd_price)
        ssf_px = float(ssf_price)

        odd_turnover = odd_px * shares
        ssf_turnover = ssf_px * shares

        # 摩擦成本計算
        # 零股端手續費
        fee_odd = max(self.min_fee_twd, odd_turnover * self.effective_fee_rate)
        # 期貨端：期交稅 0.002% + 手續費 15 元/口
        tax_futures = ssf_turnover * INDEX_FUTURES_TAX_RATE
        fee_futures = float(contracts) * 15.0

        price_diff = round(odd_px - ssf_px, 2)
        spread_bps = round((price_diff / ssf_px) * 10000.0, 2)

        # 零股溢價：買期貨 (SSF) + 賣零股 (需底倉)
        if price_diff > 0:
            tax_spot = odd_turnover * sell_tax_rate(clean_code)
            total_frictions = round(fee_odd + tax_spot + tax_futures + fee_futures, 2)
            gross_profit = (odd_px - ssf_px) * shares
            net_profit = round(gross_profit - total_frictions, 2)
            has_inventory = (inventory_shares >= shares)
            signal = "SELL_ODD_BUY_SSF" if (net_profit > 0 and has_inventory) else "UNPROFITABLE_OR_NO_INVENTORY"
            reason = (
                f"零股溢價 {spread_bps:+.1f} bps：賣出零股並於個股期貨做多對沖，鎖定淨利 NT$ {net_profit:,.0f} 元"
                if (net_profit > 0 and has_inventory) else "價差未達門檻或現券底倉不足"
            )
        else:
            # 零股折價：買零股 + 空期貨 (SSF)
            # 台期交所個股期貨採現金交割，零股現貨部位平倉時必須在現貨市場賣出並繳納證交稅 (0.3% / ETF 0.1%) 與平倉手續費
            tax_spot = ssf_turnover * sell_tax_rate(clean_code)
            fee_spot_unwind = max(self.min_fee_twd, ssf_turnover * self.effective_fee_rate)
            total_frictions = round(fee_odd + fee_spot_unwind + tax_spot + (2.0 * tax_futures) + (2.0 * fee_futures), 2)
            gross_profit = (ssf_px - odd_px) * shares
            net_profit = round(gross_profit - total_frictions, 2)
            signal = "BUY_ODD_SHORT_SSF" if net_profit > 0 else "SPREAD_BELOW_HURDLE"
            reason = (
                f"零股折價 {spread_bps:+.1f} bps：買進零股並放空個股期貨 (含現貨平倉稅費)，鎖定淨利 NT$ {net_profit:,.0f} 元"
                if net_profit > 0 else "折價未達期貨與現貨平倉稅費套利門檻"
            )

        return {
            "symbol": clean_code,
            "contracts": contracts,
            "shares": shares,
            "odd_price": odd_px,
            "ssf_price": ssf_px,
            "price_diff_twd": price_diff,
            "spread_bps": spread_bps,
            "friction_breakdown": {
                "odd_fee_twd": round(fee_odd, 2),
                "spot_tax_twd": round(tax_spot, 2),
                "futures_tax_twd": round(tax_futures, 2),
                "futures_fee_twd": round(fee_futures, 2),
                "total_friction_twd": total_frictions
            },
            "net_profit_twd": net_profit,
            "is_profitable": net_profit > 0,
            "signal": signal,
            "action_guidance": reason,
            "inventory_checked": True,
            "inventory_shares": inventory_shares
        }

