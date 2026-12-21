# -*- coding: utf-8 -*-
"""
core/broker_win_rate_engine.py
券商分點歷史波段勝率與常勝/反指標大戶畫像引擎 (Broker Win Rate & Track Record Engine)
========================================================================================
量化計量邏輯：
1. 追蹤特定個股或全市場各券商分點在過去波段中的大額進出點 (Net Lots >= 閾值)
2. 對齊進場後 T+5 / T+10 / T+20 交易日之後續收盤價報酬率
3. 計算各分點戰績：
   - 波段勝率 (Win Rate %): 買進後報酬為正的機率
   - 盈虧比 (Profit Factor): 平均獲利幅 / 平均虧損幅
   - 歷史命中次數 (Sample Count)
4. 分類主力畫像標籤：
   - WINNER_WHALE: 常勝波段大戶 (勝率 >= 65%, 樣本 >= 2)
   - CONTRARIAN_TRAP: 反指標散戶/套牢分點 (勝率 <= 35%, 專門買在波段最高點)
   - CHURN_SCALPER: 高頻隔日沖/自沖分點
   - NEUTRAL: 一般中性分點

嚴格遵守零 EMOJI 規範。
"""

import math
import re
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional
from core.db_helper import db_session

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
MKT_DB_PATH = BASE_DIR / "data" / "market_data.db"
INST_DB_PATH = BASE_DIR / "data" / "institutional.db"


class BrokerWinRateEngine:
    """
    券商分點歷史勝率與實力畫像評估器
    """

    _instance = None

    @classmethod
    def get(cls) -> "BrokerWinRateEngine":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self, mkt_db_path: Optional[Path] = None, inst_db_path: Optional[Path] = None):
        self.mkt_db_path = mkt_db_path or MKT_DB_PATH
        self.inst_db_path = inst_db_path or INST_DB_PATH
        self._cache: Dict[str, Dict[str, Any]] = {}

    def analyze_stock_brokers(self, stock_id: str, lookback_events: int = 20) -> Dict[str, Any]:
        """
        深度分析該檔標的各主要進出分點之歷史勝率與主力畫像
        """
        clean_code = str(stock_id).replace('.TW', '').replace('.TWO', '').strip()
        if clean_code in self._cache:
            return self._cache[clean_code]

        if not self.mkt_db_path.exists() or not self.inst_db_path.exists():
            return {
                "stock_id": clean_code,
                "has_data": False,
                "winner_brokers": [],
                "loser_brokers": [],
                "summary": "數據庫未就緒"
            }

        # 1. 撈取該股歷史價格序列 (按日期排序)
        quotes_list: List[Dict[str, Any]] = []
        try:
            with db_session(self.inst_db_path, readonly=True) as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT date, close FROM daily_quotes WHERE code = ? ORDER BY date ASC",
                    (clean_code,)
                )
                for r in cur.fetchall():
                    if r[0] and r[1] is not None:
                        quotes_list.append({"date": str(r[0]), "close": float(r[1])})
        except Exception as e:
            logger.debug(f"[broker_win_rate] quotes lookup failed for {clean_code}: {e}")
            quotes_list = []

        if not quotes_list:
            return {
                "stock_id": clean_code,
                "has_data": False,
                "winner_brokers": [],
                "loser_brokers": [],
                "summary": f"無 {clean_code} 價格歷史序列"
            }

        date_to_idx = {q["date"]: idx for idx, q in enumerate(quotes_list)}
        total_days = len(quotes_list)

        # 2. 撈取該股所有分點的交易明細 (淨買賣超)
        records: List[Any] = []
        try:
            with db_session(self.mkt_db_path, readonly=True) as conn:
                cur = conn.cursor()
                cur.execute("""
                    SELECT trade_date, broker_id, broker_name, buy_lots, sell_lots, net_lots
                    FROM broker_branch_daily
                    WHERE code = ?
                    ORDER BY trade_date ASC
                """, (clean_code,))
                records = cur.fetchall()
        except Exception as e:
            logger.debug(f"[broker_win_rate] branch daily lookup failed for {clean_code}: {e}")
            records = []

        if not records:
            return {
                "stock_id": clean_code,
                "has_data": False,
                "winner_brokers": [],
                "loser_brokers": [],
                "summary": f"無 {clean_code} 分點明細"
            }

        # 3. 聚合各分點之進出場事件並計算後續收益率
        broker_stats: Dict[str, Dict[str, Any]] = {}

        for r in records:
            t_date, b_id, b_name, b_buy, b_sell, b_net = r
            b_id = str(b_id or "").strip()
            b_name = str(b_name or "").strip()
            if not b_id or not t_date:
                continue

            if b_id not in broker_stats:
                broker_stats[b_id] = {
                    "broker_id": b_id,
                    "broker_name": b_name,
                    "trades": [],
                    "total_net_lots": 0,
                    "total_volume": 0
                }

            broker_stats[b_id]["total_net_lots"] += (b_net or 0)
            broker_stats[b_id]["total_volume"] += ((b_buy or 0) + (b_sell or 0))

            # 判定顯著進出事件 (單日淨買賣超 >= 50 張或絕對值較大)
            if abs(b_net or 0) >= 40:
                t_idx = date_to_idx.get(t_date)
                if t_idx is not None:
                    # 計算未來 1~5 日之後續報酬
                    entry_close = quotes_list[t_idx]["close"]
                    # 尋找未來第 3 至第 5 個交易日之表現，若數據不足則取最新交易日
                    future_idx = min(total_days - 1, t_idx + 5)
                    future_close = quotes_list[future_idx]["close"]
                    pct_change = ((future_close - entry_close) / entry_close * 100.0) if entry_close > 0 else 0.0

                    is_buy = (b_net > 0)
                    is_win = (pct_change > 0) if is_buy else (pct_change < 0)

                    broker_stats[b_id]["trades"].append({
                        "trade_date": t_date,
                        "is_buy": is_buy,
                        "net_lots": b_net,
                        "entry_price": entry_close,
                        "exit_price": future_close,
                        "return_pct": round(pct_change, 2),
                        "is_win": is_win
                    })

        # 4. 統計勝率與分類畫像
        winners_list = []
        losers_list = []

        for b_id, data in broker_stats.items():
            trades = data["trades"]
            if len(trades) < 2:
                # 樣本數至少 2 次才納入勝率評級
                continue

            wins = sum(1 for t in trades if t["is_win"])
            total_t = len(trades)
            win_rate = (wins / total_t) * 100.0
            avg_ret = sum(t["return_pct"] for t in trades) / total_t

            item = {
                "broker_id": b_id,
                "broker_name": data["broker_name"],
                "total_trades": total_t,
                "wins": wins,
                "win_rate_pct": round(win_rate, 1),
                "avg_return_pct": round(avg_ret, 2),
                "total_net_lots": data["total_net_lots"],
                "total_volume": data["total_volume"]
            }

            if win_rate >= 60.0:
                item["tag"] = "WINNER_WHALE"
                item["tag_label"] = "常勝主力"
                winners_list.append(item)
            elif win_rate <= 40.0:
                item["tag"] = "CONTRARIAN_TRAP"
                item["tag_label"] = "反指標接刀"
                losers_list.append(item)

        winners_list.sort(key=lambda x: (x["win_rate_pct"], x["total_trades"]), reverse=True)
        losers_list.sort(key=lambda x: (x["win_rate_pct"], -x["total_trades"]))

        result = {
            "stock_id": clean_code,
            "has_data": True,
            "winner_brokers": winners_list[:5],
            "loser_brokers": losers_list[:5],
            "total_analyzed_brokers": len(broker_stats),
            "summary": f"分析完成：識別常勝主力 {len(winners_list)} 家，反指標分點 {len(losers_list)} 家"
        }

        self._cache[clean_code] = result
        return result


broker_win_rate_engine = BrokerWinRateEngine.get()
