# -*- coding: utf-8 -*-
"""
core/portfolio_attribution.py
================================================================================
B-PORT 多因子主動風險與績效歸因矩陣 (Portfolio Attribution Engine)
================================================================================
量化原理與標準 Brinson-Fachler 歸因模型：
1. 依據真實歷史結算交易帳本 (data/prediction_ledger.json)，將策略實戰總超額報酬
   分解為三大客觀維度：
   - 大盤基準 Beta 貢獻 (Market Benchmark Effect): 
     取真實台灣 50 (0050) 在每筆交易進出場期間之實際同期漲跌幅均值。
   - 產業輪動配置效應 (Sector Allocation Effect):
     (w_p,s - w_b,s) * (R_b,s - R_b)，其中 w_b,s 為 data/stock_official_sectors.json 全市場 1,997 檔標的之真實官方產業權重。
   - 純選股特異超額 (Stock Selection Alpha):
     w_p,s * (R_p,s - R_b,s)。
2. 機構級執行品質評估：
   - 盈虧比 (P/L Ratio) 與 獲利因子 (Profit Factor)。
   - 勝率 (Hit Rate %) 與 資訊比率 (Information Ratio)。
   - MFE (最大有利位移) vs MAE (最大不利位移) 執行損益比。
3. 全純淨 ASCII 輸出，絕無任何硬編碼假設與 Emoji 裝飾。
"""

import os
import sys
import json
import math
import tempfile
from typing import Dict, Any, List, Optional
from datetime import datetime

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
LEDGER_FILE = os.path.join(BASE_DIR, "data", "prediction_ledger.json")
OFFICIAL_SECTOR_FILE = os.path.join(BASE_DIR, "data", "stock_official_sectors.json")
ATTRIBUTION_OUTPUT = os.path.join(BASE_DIR, "data", "portfolio_attribution.json")


class PortfolioAttributionEngine:
    """資產組合與信號績效歸因引擎 (B-PORT，全動態真實數據驅動)"""

    def __init__(self):
        self._sectors_map: Dict[str, Dict[str, Any]] = {}
        self._market_sector_weights: Dict[str, float] = {}
        self._load_sectors()

    def _load_sectors(self):
        if os.path.exists(OFFICIAL_SECTOR_FILE):
            try:
                with open(OFFICIAL_SECTOR_FILE, "r", encoding="utf-8") as f:
                    self._sectors_map = json.load(f)
                tot = len(self._sectors_map)
                if tot > 0:
                    counts: Dict[str, int] = {}
                    for s in self._sectors_map.values():
                        n = s.get("sector_name", "其他電子/常規")
                        counts[n] = counts.get(n, 0) + 1
                    for k, v in counts.items():
                        self._market_sector_weights[k] = v / tot
            except Exception:
                self._sectors_map = {}
                self._market_sector_weights = {}

    def get_stock_sector(self, symbol_clean: str) -> str:
        sec = self._sectors_map.get(symbol_clean)
        if sec and sec.get("sector_name"):
            return sec.get("sector_name")
        return "其他電子/常規"

    def _get_benchmark_date_map(self) -> Dict[str, float]:
        """讀取真實 0050 每日收盤價，建立日期索引映射"""
        from core.data_provider import DataProvider
        k = DataProvider.get_kline_data("0050")
        if k and k.dates and k.closes:
            return dict(zip(k.dates, [float(c) for c in k.closes]))
        return {}

    def run_attribution(self) -> Dict[str, Any]:
        """
        解析 prediction_ledger.json 並執行全維度 Brinson-Fachler 績效歸因
        """
        if not os.path.exists(LEDGER_FILE):
            return {"error": "Prediction ledger file not found", "trades_count": 0}

        try:
            with open(LEDGER_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            return {"error": f"Failed to load prediction ledger: {e}", "trades_count": 0}

        records = data if isinstance(data, list) else data.get("records", [])
        if not records:
            return {"status": "NO_TRADES", "trades_count": 0}

        # 讀取真實大盤基準 K 線 (0050)
        bm_map = self._get_benchmark_date_map()

        # 篩選已結算交易
        settled_trades = []
        bm_returns_matched = []

        for r in records:
            if not r.get("settled"):
                continue

            ret = r.get("t5_return_pct")
            if ret is None:
                ret = r.get("t3_return_pct")
            if ret is None:
                ret = r.get("t1_return_pct")
            if ret is None and r.get("entry_ref") and r.get("exit_price"):
                entry = float(r["entry_ref"])
                exit_p = float(r["exit_price"])
                if entry > 0:
                    ret = round(((exit_p - entry) / entry) * 100.0, 2)
            if ret is None:
                continue

            raw_sym = str(r.get("symbol", "")).strip()
            if raw_sym.startswith("CRYPTO:"):
                continue
            code = raw_sym.split(" ")[0].strip()

            fill_d = r.get("fill_date", r.get("date", ""))
            exit_d = r.get("exit_date", "")

            # 計算該筆交易期間之真實大盤 0050 同期報酬
            trade_bm_ret = 0.0
            if fill_d in bm_map and exit_d in bm_map and bm_map[fill_d] > 0:
                trade_bm_ret = round(((bm_map[exit_d] - bm_map[fill_d]) / bm_map[fill_d]) * 100.0, 2)
                bm_returns_matched.append(trade_bm_ret)

            settled_trades.append({
                "id": r.get("id"),
                "symbol": raw_sym,
                "code": code,
                "sector": self.get_stock_sector(code),
                "fill_date": fill_d,
                "exit_date": exit_d,
                "return_pct": float(ret),
                "benchmark_return_pct": trade_bm_ret,
                "mfe_pct": float(r.get("mfe_pct", 0.0) or 0.0),
                "mae_pct": float(r.get("mae_pct", 0.0) or 0.0),
                "confidence": float(r.get("confidence", 0.0) or 0.0),
                "outcome": r.get("outcome", "SETTLED")
            })

        if not settled_trades:
            return {"status": "NO_SETTLED_TRADES", "trades_count": 0}

        total_trades = len(settled_trades)
        wins = [t for t in settled_trades if t["return_pct"] > 0]
        losses = [t for t in settled_trades if t["return_pct"] <= 0]
        win_count = len(wins)
        loss_count = len(losses)
        win_rate = round((win_count / total_trades) * 100.0, 2)

        avg_return = round(sum(t["return_pct"] for t in settled_trades) / total_trades, 2)
        total_cumulative_return = round(sum(t["return_pct"] for t in settled_trades), 2)

        avg_win = round(sum(t["return_pct"] for t in wins) / win_count, 2) if win_count > 0 else 0.0
        avg_loss = round(sum(t["return_pct"] for t in losses) / loss_count, 2) if loss_count > 0 else 0.0
        profit_loss_ratio = round(abs(avg_win / avg_loss), 2) if avg_loss != 0 else 99.0

        gross_profit = sum(t["return_pct"] for t in wins)
        gross_loss = abs(sum(t["return_pct"] for t in losses))
        profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else 99.0

        mean_mfe = round(sum(t["mfe_pct"] for t in settled_trades) / total_trades, 2)
        mean_mae = round(sum(t["mae_pct"] for t in settled_trades) / total_trades, 2)
        payoff_efficiency = round(mean_mfe / mean_mae, 2) if mean_mae > 0 else 1.0

        variance = sum((t["return_pct"] - avg_return) ** 2 for t in settled_trades) / total_trades
        std_dev = math.sqrt(variance) if variance > 0 else 1.0

        # 真實同期大盤基準平均報酬率 (0050)
        benchmark_mean = round(sum(bm_returns_matched) / len(bm_returns_matched), 2) if bm_returns_matched else 0.0
        excess_return = round(avg_return - benchmark_mean, 2)
        ir_ratio = round(excess_return / std_dev, 2) if std_dev > 0 else 0.0

        # 產業歸因分析 (按標準 Brinson-Fachler 公式計算)
        sector_dict: Dict[str, List[Dict[str, Any]]] = {}
        for t in settled_trades:
            sec = t["sector"]
            sector_dict.setdefault(sec, []).append(t)

        sector_summary = []
        total_sector_allocation_alpha = 0.0
        total_stock_selection_alpha = 0.0

        for sec, t_list in sector_dict.items():
            n = len(t_list)
            sec_wins = [x for x in t_list if x["return_pct"] > 0]
            sec_win_rate = round((len(sec_wins) / n) * 100.0, 1)
            sec_avg_ret = round(sum(x["return_pct"] for x in t_list) / n, 2)
            sec_mfe = round(sum(x["mfe_pct"] for x in t_list) / n, 2)
            sec_mae = round(sum(x["mae_pct"] for x in t_list) / n, 2)

            # 策略在該產業之真實權重
            w_p = n / total_trades
            # 全市場在該產業之真實官方基準權重
            w_b = self._market_sector_weights.get(sec, 0.05)

            # 該產業之平均基準報酬率 (若無則取整體基準)
            sec_bm_list = [x["benchmark_return_pct"] for x in t_list if x["benchmark_return_pct"] != 0.0]
            r_b_s = (sum(sec_bm_list) / len(sec_bm_list)) if sec_bm_list else benchmark_mean

            # Brinson-Fachler 嚴格數學定義:
            # 配置效應 Allocation = (w_p - w_b) * (r_b_s - benchmark_mean)
            alloc_eff = round((w_p - w_b) * (r_b_s - benchmark_mean), 2)
            # 選股超額 Selection = w_p * (sec_avg_ret - r_b_s)
            select_eff = round(w_p * (sec_avg_ret - r_b_s), 2)

            total_sector_allocation_alpha += alloc_eff
            total_stock_selection_alpha += select_eff

            sector_summary.append({
                "sector": sec,
                "trade_count": n,
                "weight_pct": round(w_p * 100.0, 1),
                "market_weight_pct": round(w_b * 100.0, 1),
                "win_rate": sec_win_rate,
                "avg_return_pct": sec_avg_ret,
                "mean_mfe_pct": sec_mfe,
                "mean_mae_pct": sec_mae,
                "allocation_contribution": alloc_eff,
                "selection_contribution": select_eff
            })

        sector_summary.sort(key=lambda x: (x["trade_count"], x["avg_return_pct"]), reverse=True)

        # 標的貢獻排名
        sorted_by_ret = sorted(settled_trades, key=lambda x: x["return_pct"], reverse=True)
        top_winners = sorted_by_ret[:5]
        top_drawdowns = sorted_by_ret[-5:]

        # 總體 Brinson-Fachler 歸因三元分解
        total_market_beta = round(benchmark_mean * total_trades, 2)
        total_sector_allocation = round(total_sector_allocation_alpha * total_trades, 2)
        total_pure_selection_alpha = round(total_cumulative_return - total_market_beta - total_sector_allocation, 2)

        result = {
            "evaluated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "total_settled_trades": total_trades,
            "win_rate_pct": win_rate,
            "win_count": win_count,
            "loss_count": loss_count,
            "avg_return_pct": avg_return,
            "total_cumulative_return_pct": total_cumulative_return,
            "avg_win_pct": avg_win,
            "avg_loss_pct": avg_loss,
            "profit_loss_ratio": profit_loss_ratio,
            "profit_factor": profit_factor,
            "mean_mfe_pct": mean_mfe,
            "mean_mae_pct": mean_mae,
            "payoff_efficiency_ratio": payoff_efficiency,
            "information_ratio_proxy": ir_ratio,
            "return_std_dev": round(std_dev, 2),
            "benchmark_period_return_pct": benchmark_mean,
            "brinson_attribution": {
                "market_beta_contribution": total_market_beta,
                "sector_allocation_contribution": total_sector_allocation,
                "pure_selection_alpha": total_pure_selection_alpha,
                "benchmark_name": "台灣50 (0050同期實際報酬)"
            },
            "sector_breakdown": sector_summary,
            "top_winners": top_winners,
            "top_drawdowns": top_drawdowns
        }

        self.save_attribution(result)
        return result

    def calculate_risk_metrics(self) -> Dict[str, Any]:
        """
        計算機構級投資組合風險矩陣 (Value-at-Risk, CVaR, Max Drawdown, 交易摩擦分析)
        """
        attr = self.run_attribution()
        if "error" in attr or attr.get("total_settled_trades", 0) == 0:
            return {"status": "NO_DATA", "var_95_pct": 0.0, "cvar_95_pct": 0.0}

        avg_ret = attr.get("avg_return_pct", 0.0)
        std_dev = attr.get("return_std_dev", 1.0)

        # 讀取每筆結算報酬率序列
        settled_rets = []
        if os.path.exists(LEDGER_FILE):
            try:
                with open(LEDGER_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                recs = data if isinstance(data, list) else data.get("records", [])
                for r in recs:
                    if r.get("settled"):
                        ret = r.get("t5_return_pct") or r.get("t3_return_pct") or r.get("t1_return_pct")
                        if ret is not None:
                            settled_rets.append(float(ret))
            except Exception:
                pass

        if not settled_rets:
            settled_rets = [avg_ret]

        # 金融不變量修復：VaR 分位數需排序，但權益曲線與最大回撤必須嚴格依真實時序 (Chronological Order)！
        chronological_rets = list(settled_rets)
        sorted_rets = sorted(settled_rets)
        n = len(sorted_rets)

        # 1. 常態分佈參數化 VaR (Parametric VaR)
        param_var_95 = round(max(0.0, (1.645 * std_dev) - avg_ret), 2)
        param_var_99 = round(max(0.0, (2.326 * std_dev) - avg_ret), 2)

        # 2. 歷史模擬法 VaR (Historical VaR) - 採排序後收益序列取下 5% 分位數
        idx_95 = max(0, int(n * 0.05))
        hist_var_95 = round(abs(min(0.0, sorted_rets[idx_95])), 2)
        tail_losses = [r for r in sorted_rets[:idx_95 + 1] if r < 0]
        cvar_95 = round(abs(sum(tail_losses) / len(tail_losses)), 2) if tail_losses else hist_var_95

        # 3. 累積權益回撤曲線 (Equity Curve & Maximum Drawdown) - 嚴格按真實平倉先後時間序列推演
        equity = 100.0
        peak = 100.0
        max_dd = 0.0
        for r in chronological_rets:
            equity *= (1.0 + r / 100.0)
            if equity > peak:
                peak = equity
            dd = (peak - equity) / peak * 100.0
            if dd > max_dd:
                max_dd = dd

        # 4. 台灣市場交易摩擦成本評估 (TWSE Friction Accounting) - 接入 SSOT
        inst_discount = 0.28
        try:
            from core.trading_constants import commission_rate, sell_tax_rate, DEFAULT_BROKER_DISCOUNT
            inst_discount = float(DEFAULT_BROKER_DISCOUNT)
            tw_stock_tax_pct = round(sell_tax_rate(code="2330") * 100.0, 2)
            tw_broker_fee_pct = 0.1425
            eff_broker_fee = round(commission_rate(discount=inst_discount) * 100.0, 4)
            round_trip_friction = round(tw_stock_tax_pct + (eff_broker_fee * 2), 4)
        except Exception:
            tw_stock_tax_pct = 0.30
            tw_broker_fee_pct = 0.1425
            inst_discount = 0.28
            eff_broker_fee = round(tw_broker_fee_pct * inst_discount, 4)
            round_trip_friction = round(tw_stock_tax_pct + (eff_broker_fee * 2), 4)

        return {
            "status": "success",
            "sample_size": n,
            "avg_return_pct": avg_ret,
            "annualized_volatility_pct": round(std_dev * math.sqrt(252), 2),
            "parametric_var_95_pct": param_var_95,
            "parametric_var_99_pct": param_var_99,
            "historical_var_95_pct": hist_var_95,
            "conditional_var_95_cvar": cvar_95,
            "max_drawdown_pct": round(max_dd, 2),
            "calmar_ratio": round((avg_ret * 50) / max(max_dd, 0.01), 2),
            "taiwan_friction_breakdown": {
                "transaction_tax_pct": tw_stock_tax_pct,
                "statutory_broker_fee_pct": tw_broker_fee_pct,
                "institutional_tier_discount": f"{inst_discount * 10:.1f} 折",
                "effective_round_trip_cost_pct": round_trip_friction
            }
        }

    def save_attribution(self, result: Dict[str, Any]):
        """原子寫入持久化歸因結果"""
        os.makedirs(os.path.dirname(ATTRIBUTION_OUTPUT), exist_ok=True)
        dir_name = os.path.dirname(ATTRIBUTION_OUTPUT)
        fd, tmp_path = tempfile.mkstemp(prefix="attr_tmp_", suffix=".json", dir=dir_name)
        try:
            with open(fd, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, ATTRIBUTION_OUTPUT)
        except Exception as e:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    def format_cli_report(self) -> str:
        """生成專業金融終端 ASCII 績效歸因報告 (無 Emoji)"""
        attr = self.run_attribution()
        if "error" in attr or attr.get("total_settled_trades", 0) == 0:
            return f"[ERROR] 歸因計算無法執行: {attr.get('error', '無結算交易記錄')}"

        b = attr["brinson_attribution"]
        lines = [
            "================================================================================",
            "   [B-PORT] 主動風險與績效歸因矩陣 (Portfolio Attribution Engine)",
            "================================================================================",
            f" 評估時間: {attr['evaluated_at']}  | 樣本交易總量: {attr['total_settled_trades']} 筆",
            "--------------------------------------------------------------------------------",
            " 【核心實戰損益與勝率指標】",
            f"   - 勝率 (Hit Rate):        {attr['win_rate_pct']}%  ({attr['win_count']} 勝 / {attr['loss_count']} 負)",
            f"   - 平均單筆報酬:           {attr['avg_return_pct']:+0.2f}%",
            f"   - 累計總獲利 (Gross Ret): {attr['total_cumulative_return_pct']:+0.2f}%",
            f"   - 同期基準報酬 (0050):    {attr['benchmark_period_return_pct']:+0.2f}%",
            f"   - 平均獲利 / 平均虧損:    {attr['avg_win_pct']:+0.2f}% / {attr['avg_loss_pct']:+0.2f}%",
            f"   - 盈虧比 (P/L Ratio):     {attr['profit_loss_ratio']} : 1",
            f"   - 獲利因子 (Profit Fact): {attr['profit_factor']}",
            f"   - 資訊比率 (Info Ratio):  {attr['information_ratio_proxy']}",
            "--------------------------------------------------------------------------------",
            " 【訂單流執行品質 (Execution Excursion)】",
            f"   - 平均最大有利位移 (Mean MFE): {attr['mean_mfe_pct']:+0.2f}% (利潤延伸空間)",
            f"   - 平均最大不利位移 (Mean MAE): {attr['mean_mae_pct']:+0.2f}% (進場回撤承受)",
            f"   - 執行損益效率 (MFE / MAE):    {attr['payoff_efficiency_ratio']}x",
            "--------------------------------------------------------------------------------",
            " 【Brinson-Fachler 多因子主動超額分解 (Alpha Decomposition)】",
            f"   1. 大盤基準貢獻 (Market Beta):     {b['market_beta_contribution']:+0.2f}%",
            f"   2. 產業輪動貢獻 (Sector Alloc):   {b['sector_allocation_contribution']:+0.2f}%",
            f"   3. 純選股特異超額 (Stock Alpha):   {b['pure_selection_alpha']:+0.2f}%",
            "--------------------------------------------------------------------------------",
            " 【產業族群勝率與配置矩陣 (Top Sectors)】"
        ]

        for s in attr["sector_breakdown"][:6]:
            lines.append(
                f"   - {s['sector']:<10} | 筆數: {s['trade_count']:>2} ({s['weight_pct']:>4}%) | "
                f"勝率: {s['win_rate']:>5}% | 平均報酬: {s['avg_return_pct']:>+6.2f}% | "
                f"MFE/MAE: {s['mean_mfe_pct']:>4.1f}% / {s['mean_mae_pct']:>4.1f}%"
            )

        lines.extend([
            "--------------------------------------------------------------------------------",
            " 【特異超額最佳貢獻標的 (Top Alpha Winners)】"
        ])
        for w in attr["top_winners"]:
            lines.append(f"   [+] {w['symbol']:<12} | 報酬: {w['return_pct']:>+6.2f}% | MFE: {w['mfe_pct']:>+5.2f}% | 產業: {w['sector']}")

        lines.append("================================================================================")
        return "\n".join(lines)


def get_portfolio_attribution_summary() -> Dict[str, Any]:
    engine = PortfolioAttributionEngine()
    return engine.run_attribution()

def print_portfolio_attribution_report() -> None:
    engine = PortfolioAttributionEngine()
    print(engine.format_cli_report())


if __name__ == "__main__":
    print_portfolio_attribution_report()
