from typing import Optional
import pandas as pd
import numpy as np

TRADING_DAYS_PER_YEAR = 252
DEFAULT_HOLDING_DAYS = 7

IC_PASS_THRESHOLD = 0.05
IC_FAIL_THRESHOLD = -0.10
MIN_MODEL_MULTIPLIER = 0.20
MAX_MODEL_MULTIPLIER = 1.00
MAX_DECAY_EVAL_TRADES = 30
MIN_DECAY_EVAL_TRADES = 10

class DecayMonitor:
    """
    策略失效的主動偵測 (Active Detection of Strategy Decay)
    計算滾動勝率與夏普比率。若跌破底線，觸發斷路器機制。
    """
    def __init__(self, min_win_rate: float = 0.35, min_sharpe: float = 0.0, rolling_window: int = 20):
        self.min_win_rate = min_win_rate
        self.min_sharpe = min_sharpe
        self.rolling_window = rolling_window

    def evaluate_circuit_breaker(self, trades: list) -> dict:
        """
        評估最近的交易歷史，決定是否觸發斷路器。
        使用最近 self.rolling_window 筆交易計算滾動勝率與 Sharpe；
        樣本不足時誠實標記「資料不足」，不冒充健康，也不誤觸發。

        Returns:
            dict: {"is_triggered", "win_rate", "sharpe", "reason", "status", "sample_size"}
        """
        if not trades:
            return {
                "is_triggered": False, "win_rate": None, "sharpe": None,
                "reason": "無交易紀錄，尚未可評估", "status": "INSUFFICIENT", "sample_size": 0,
            }

        # 支援字典(實盤)與物件(回測 Trade)兩種格式
        profits = []
        for t in trades:
            if isinstance(t, dict):
                val = t.get("profit_pct", t.get("pnl_pct"))
            else:
                val = getattr(t, "pnl_pct", getattr(t, "profit_pct", None))
            if val is not None and np.isfinite(float(val)):
                profits.append(float(val))

        if not profits:
            return {
                "is_triggered": False, "win_rate": None, "sharpe": None,
                "reason": "無完整損益資料", "status": "INSUFFICIENT", "sample_size": 0,
            }

        # 只取最近 rolling_window 筆，避免早期歷史稀釋當前的滾動狀態
        profits = profits[-self.rolling_window:]
        sample_size = len(profits)

        # 滾動窗樣本不足：誠實標記「資料不足」（不冒充 HEALTHY，也不誤觸發斷路器）
        if sample_size < self.rolling_window:
            return {
                "is_triggered": False,
                "win_rate": None,
                "sharpe": None,
                "reason": f"交易樣本不足（{sample_size}/{self.rolling_window}），暫不評估策略健康度",
                "status": "INSUFFICIENT",
                "sample_size": sample_size,
            }

        profits_arr = np.array(profits, dtype=float)
        win_rate = (profits_arr > 0).mean()

        mean_p = profits_arr.mean()
        std_p = 0.0 if np.ptp(profits_arr) == 0 else profits_arr.std()

        # 年化 Sharpe：假設每筆交易平均持有 7 個交易日（Risk-free = 0）
        # annualization_factor = sqrt(252 / avg_holding_days)
        annualization_factor = (TRADING_DAYS_PER_YEAR / DEFAULT_HOLDING_DAYS) ** 0.5  # ≈ 6.0

        sharpe = mean_p / std_p * annualization_factor if std_p > 0 else None

        is_triggered = False
        reasons = []
        if win_rate < self.min_win_rate:
            is_triggered = True
            reasons.append(f"滾動勝率 {win_rate*100:.1f}% 低於底線 {self.min_win_rate*100:.1f}%")

        if sharpe is not None and sharpe < self.min_sharpe:
            is_triggered = True
            reasons.append(f"滾動 Sharpe {sharpe:.2f} 低於底線 {self.min_sharpe:.2f}")

        if sharpe is None:
            reasons.append("損益無波動，無法計算 Sharpe")
        return {
            "is_triggered": is_triggered,
            "win_rate": win_rate,
            "sharpe": sharpe,
            "reason": " | ".join(reasons) if reasons else "系統健康",
            "status": "TRIGGERED" if is_triggered else ("INSUFFICIENT" if sharpe is None else "HEALTHY"),
            "sample_size": sample_size,
        }

def calculate_model_decay_multipliers(db_file=None, as_of_date: Optional[str] = None) -> dict:
    """
    計算子模型 (LightGBM, XGBoost, Lorentzian) 的滾動預測相關性 (IC)，
    若某模型表現衰退 (與 forward return 的相關性小於 0.05)，則動態調降其權重。
    傳入 as_of_date 時嚴格只讀取 exit_date <= as_of_date 之已平倉交易，杜絕前視偏誤。
    """
    import sqlite3
    from taiwan_strategy.db import get_connection
    
    default_multipliers = {"lgbm": 1.0, "xgb": 1.0, "lz": 1.0}
    try:
        with get_connection(db_file) as conn:
            conn.row_factory = sqlite3.Row
            # 撈取最近 30 筆已平倉且有子模型記錄的交易
            if as_of_date:
                rows = conn.execute("""
                    SELECT pnl_pct, lgbm_conf, xgb_conf, lz_pred 
                    FROM trade_records 
                    WHERE exit_price IS NOT NULL 
                      AND lgbm_conf IS NOT NULL 
                      AND exit_date IS NOT NULL
                      AND substr(exit_date, 1, 10) <= ?
                    ORDER BY exit_date DESC, id DESC
                    LIMIT 30
                """, (str(as_of_date)[:10],)).fetchall()
            else:
                rows = conn.execute("""
                    SELECT pnl_pct, lgbm_conf, xgb_conf, lz_pred 
                    FROM trade_records 
                    WHERE exit_price IS NOT NULL 
                      AND lgbm_conf IS NOT NULL 
                    ORDER BY exit_date DESC, id DESC
                    LIMIT 30
                """).fetchall()
            
        if len(rows) < MIN_DECAY_EVAL_TRADES:
            return default_multipliers
            
        pnls = [float(r["pnl_pct"]) for r in rows]
        lgbms = [float(r["lgbm_conf"]) for r in rows]
        xgbs = [float(r["xgb_conf"]) for r in rows]
        lzs = [float(r["lz_pred"]) for r in rows]
        
        multipliers = {}
        for name, preds in [("lgbm", lgbms), ("xgb", xgbs), ("lz", lzs)]:
            # 計算 Pearson 相關係數
            preds_arr = np.array(preds)
            pnls_arr = np.array(pnls)
            
            # 若預測值完全無波動，無法算相關係數，設為 0
            if preds_arr.std() == 0 or pnls_arr.std() == 0:
                corr = 0.0
            else:
                corr = np.corrcoef(preds_arr, pnls_arr)[0, 1]
                if np.isnan(corr):
                    corr = 0.0
            
            # 動態衰退乘數計算規則:
            # - Corr >= 0.05: 優秀或合格，無衰退 (乘數=1.0)
            # - -0.1 <= Corr < 0.05: 部分衰退，動態縮減 (0.2 ~ 1.0 之間)
            # - Corr < -0.1: 嚴重失效或反向，降至最低乘數 0.2 (保留微小權重防極端錯亂)
            if corr >= IC_PASS_THRESHOLD:
                mult = MAX_MODEL_MULTIPLIER
            elif corr >= IC_FAIL_THRESHOLD:
                mult = float(max(MIN_MODEL_MULTIPLIER, (corr - IC_FAIL_THRESHOLD) / (IC_PASS_THRESHOLD - IC_FAIL_THRESHOLD)))
            else:
                mult = MIN_MODEL_MULTIPLIER
            multipliers[name] = round(mult, 2)
            
        return multipliers
    except Exception:
        return default_multipliers

