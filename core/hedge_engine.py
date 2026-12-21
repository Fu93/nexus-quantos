# -*- coding: utf-8 -*-
"""
core/hedge_engine.py
Paper V2 避險交易框架管理器（依據 paper_v2_framework.md 凍結規格）
"""
import os
import csv
import math
import time
from datetime import datetime
from typing import Dict, Any, List, Optional
from .signals import SignalResult, SignalDirection, MarketType, MarketRegime

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
CSV_PATH = os.path.join(DATA_DIR, "paper_v2_log.csv")

CSV_HEADERS = [
    "trigger_ts", "symbol", "entry_price", "sl", "target", "atr7",
    "exit_ts", "exit_price", "exit_reason", "holding_hours", "pnl_pct",
    "short_regime", "ratio_pctl", "ratio_value", "funding_pnl_pct",
    "slippage_pct", "cost_pct", "net_pnl_pct", "note"
]

class PaperV2HedgeManager:
    def __init__(self, log_path: str = CSV_PATH):
        self.log_path = log_path
        self._ensure_csv_exists()

    def _ensure_csv_exists(self):
        os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
        if not os.path.exists(self.log_path):
            with open(self.log_path, mode="w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f)
                writer.writerow(CSV_HEADERS)

    @staticmethod
    def evaluate_short_hedge_signal(
        symbol: str,
        btc_c: List[float],
        account_ratios: List[float],
        current_price: float,
        atr7: float
    ) -> Optional[SignalResult]:
        """
        無前視評估做空避險訊號 (凍結 8 條規則):
        1. 空頭盤: BTC 4h 收盤 < MA200 (前 200 根已收盤)
        2. 多空比極端: 該幣 account-ratio 近 252 根滾動分位 P85 (>= 0.85)
        3. 安全殼: sl = entry + 2.25 * ATR7, target = entry - 2.5 * ATR7
        """
        if len(btc_c) < 200 or current_price <= 0 or atr7 <= 0:
            return None
        
        # 1. 空頭盤 Filter
        btc_ma200 = sum(btc_c[-200:]) / 200.0
        is_bear_regime = btc_c[-1] < btc_ma200
        if not is_bear_regime:
            return None

        # 2. 多空比分位 (Roll P85 over 252 bars)
        if len(account_ratios) < 50:
            return None
        
        window = account_ratios[-min(len(account_ratios), 252):]
        current_ratio = window[-1]
        sorted_window = sorted(window)
        # 計算分位值
        rank = sum(1 for x in sorted_window if x <= current_ratio)
        pctl = rank / len(sorted_window)

        if pctl < 0.85:
            return None

        # 3. 訊號觸發
        sl = current_price + 2.25 * atr7
        tp = current_price - 2.50 * atr7

        return SignalResult(
            symbol=symbol,
            market=MarketType.CRYPTO_FUTURES,
            direction=SignalDirection.SHORT,
            confidence=round(pctl * 100, 1),
            dimension="HEDGE",
            name="PaperV2_ShortHedge",
            entry_hint=current_price,
            sl_hint=sl,
            tp_hint=tp,
            metadata={
                "short_regime": 1,
                "ratio_pctl": round(pctl, 4),
                "ratio_value": round(current_ratio, 4),
                "atr7": round(atr7, 4),
                "holding_max_hours": 16
            }
        )

    def record_entry(self, sig: SignalResult) -> bool:
        """記錄觸發進場日誌"""
        try:
            trigger_ts = datetime.fromtimestamp(float(sig.timestamp)).strftime("%Y-%m-%d %H:%M")
        except (TypeError, ValueError, OSError, OverflowError):
            trigger_ts = datetime.now().strftime("%Y-%m-%d %H:%M")

        # Scheduled paper runs may observe the same signal repeatedly. Treat
        # the stable signal timestamp and symbol as an idempotency key.
        if os.path.exists(self.log_path):
            try:
                with open(self.log_path, mode="r", newline="", encoding="utf-8-sig") as f:
                    for existing in csv.DictReader(f):
                        if (existing.get("trigger_ts") == trigger_ts
                                and existing.get("symbol") == sig.symbol):
                            return True
            except (OSError, csv.Error):
                return False

        row = {
            "trigger_ts": trigger_ts,
            "symbol": sig.symbol,
            "entry_price": sig.entry_hint,
            "sl": sig.sl_hint,
            "target": sig.tp_hint,
            "atr7": sig.metadata.get("atr7", 0),
            "exit_ts": "",
            "exit_price": "",
            "exit_reason": "持有中",
            "holding_hours": 0,
            "pnl_pct": 0.0,
            "short_regime": sig.metadata.get("short_regime", 1),
            "ratio_pctl": sig.metadata.get("ratio_pctl", 0.0),
            "ratio_value": sig.metadata.get("ratio_value", 0.0),
            "funding_pnl_pct": 0.0,
            "slippage_pct": 0.10,
            "cost_pct": 0.10,
            "net_pnl_pct": 0.0,
            "note": ""
        }
        try:
            with open(self.log_path, mode="a", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=CSV_HEADERS)
                writer.writerow(row)
            return True
        except Exception:
            return False

    def get_summary_report(self) -> Dict[str, Any]:
        """讀取 CSV 進行樣本統計與指標評估"""
        if not os.path.exists(self.log_path):
            return {"status": "NO_DATA", "count": 0}

        rows = []
        with open(self.log_path, mode="r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            rows = list(reader)

        settled = [r for r in rows if r.get("exit_reason") in ("SL", "TP", "時間止損")]
        if not settled:
            return {
                "status": "ACCUMULATING",
                "total_signals": len(rows),
                "settled_count": 0,
                "msg": "正在累積樣本，未滿評估門檻 (需 >= 50 筆或滿 6 個月)"
            }

        wins = 0
        gross_profit = 0.0
        gross_loss = 0.0
        net_pnls = []

        for r in settled:
            try:
                npnl = float(r.get("net_pnl_pct", 0))
                net_pnls.append(npnl)
                if npnl > 0:
                    wins += 1
                    gross_profit += npnl
                else:
                    gross_loss += abs(npnl)
            except ValueError:
                continue

        win_rate = (wins / len(settled) * 100) if settled else 0.0
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (99.0 if gross_profit > 0 else 0.0)

        return {
            "status": "EVALUATING" if len(settled) >= 50 else "ACCUMULATING",
            "total_signals": len(rows),
            "settled_count": len(settled),
            "win_rate": round(win_rate, 2),
            "net_pf": round(profit_factor, 2),
            "avg_net_pnl": round(sum(net_pnls) / len(net_pnls), 2) if net_pnls else 0.0,
            "gate_passed": len(settled) >= 50 and profit_factor >= 1.10
        }

