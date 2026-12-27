"""Compatibility adapter for CB observations in the chip report and feature bus."""
from pathlib import Path

from core.cb_arbitrage_advanced import AdvancedCBArbitrageEngine
from core.convertible_bond_engine import CB_FILE, INST_DB_PATH, ConvertibleBondEngine, symbol

CB_JSON_PATH = CB_FILE


def _summary(row):
    """A 130% reference price is arithmetic, never evidence of a contractual call."""
    k, spot = row["conversion_price"], row["spot_price"]
    reference = k * 1.30 if k else None
    return {
        **row, "has_analysis": row["premium_pct"] is not None,
        "parity_price": round(row["parity"], 2) if row["parity"] else None,
        "cpr_pct": row["premium_pct"], "net_arbitrage_spread_pct": row["net_arbitrage_yield_pct"],
        "reference_130_price": round(reference, 6) if reference else None,
        "call_trigger_price": None, "dist_to_call_pct": None,
        "is_above_130": spot >= reference if spot and reference else None,
        "state": row["category"], "state_label": row["category_label"], "synergy_score": None,
        "tactics_note": "同日轉換價值僅供比較。提前贖回與可轉換期間須查核各期公開說明書。",
    }


class CBArbitrageEngine:
    def __init__(self, cb_file_path=None, inst_db_path=None, advanced_engine=None):
        self.cb_file_path = Path(cb_file_path or CB_JSON_PATH)
        self.inst_db_path = Path(inst_db_path or INST_DB_PATH)
        self.advanced_engine = advanced_engine or AdvancedCBArbitrageEngine()

    def _source(self):
        # A long-running terminal must observe removed or replaced files too.
        return ConvertibleBondEngine(self.cb_file_path, self.inst_db_path)

    def get_latest_spot_price(self, underlying_code):
        return self._source().latest_spot(underlying_code)

    def analyze_cb(self, cb_dict, spot_price=None):
        return _summary(self._source().evaluate_bond(cb_dict, spot_price))

    def get_cb_analysis_for_stock(self, stock_id):
        code = symbol(stock_id)
        source = self._source()
        rows = [_summary(row) for row in source.get_cbs_for_underlying(code)]
        top = rows[0] if rows else None
        return {
            "stock_id": code, "has_cb": True if rows else None, "cb_count": len(rows) or None,
            "reason": None if rows else source.reason or "NO_MATCHING_PAIR",
            "quote_date": top["quote_date"] if top else None,
            "spot_price": top["spot_price"] if top else None, "cb_list": rows, "top_cb": top,
            "sbl_info": {
                "sbl_balance": None, "sbl_sell": None, "short_balance": None, "short_margin_ratio": None,
                "arbitrage_loop_status": "UNVERIFIED",
                "arbitrage_loop_label": "無法由整體借券統計判定個別避險行為。",
            },
            "summary": (f"{code} 有 {len(rows)} 筆同日股債報價，最近觀察日為 {top['quote_date']}。"
                        if top else f"本地缺少 {code} 的同日股債報價，無法判定流通狀況。"),
        }

    def scan_market_wide_cb_radar(self):
        return [_summary(row) for row in self._source().get_market_cb_dashboard()["bonds"]]

    def calculate_cb_greeks(self, *args, **kwargs):
        return self.advanced_engine.calculate_cb_greeks(*args, **kwargs)

    def compute_delta_neutral_hedge_plan(self, *args, **kwargs):
        return self.advanced_engine.compute_delta_neutral_hedge_plan(*args, **kwargs)


cb_arbitrage_engine = CBArbitrageEngine()
__all__ = ["CBArbitrageEngine", "AdvancedCBArbitrageEngine", "cb_arbitrage_engine"]
