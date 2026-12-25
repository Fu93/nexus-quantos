"""
Walk-Forward 驗證 (Walk-Forward Validation)
============================================
v5.0 Phase 3：滾動窗口驗證，偵測過擬合，確保策略穩健性。

流程：
    1. 將回測期間切割為 N 個重疊窗口
    2. 每個窗口：in-sample（訓練）+ out-of-sample（測試）
    3. 在 in-sample 找最佳參數，在 out-of-sample 驗證
    4. 匯總所有 out-of-sample 結果
    5. 計算穩健性指標（一致性、過擬合比）

指標：
    - OOS 平均報酬 / 標準差
    - IS vs OOS 報酬比（< 0.5 = 嚴重過擬合）
    - 正報酬窗口比例
    - Sharpe 一致性（各窗口 Sharpe 的標準差）
    - 最大回撤一致性
"""

from dataclasses import dataclass, field
from typing import List, Dict, Optional, Tuple, Any
from pathlib import Path
import pandas as pd
import numpy as np
from datetime import datetime, timedelta

from .engine import (
    BacktestConfig,
    BacktestResult,
    run_backtest,
    compute_backtest_metrics,
)


DEFAULT_TRAIN_DAYS = 120   # in-sample 天數
DEFAULT_TEST_DAYS = 40     # out-of-sample 天數
DEFAULT_STEP_DAYS = 40     # 滾動步進天數
MIN_WINDOWS = 3
OVERFIT_RATIO_THRESHOLD = 0.5  # OOS/IS < 0.5 → 過擬合


@dataclass
class WindowResult:
    """單一窗口結果"""
    window_id: int
    is_start: str
    is_end: str
    oos_start: str
    oos_end: str
    is_metrics: Dict = field(default_factory=dict)
    oos_metrics: Dict = field(default_factory=dict)
    is_trades: int = 0
    oos_trades: int = 0
    oos_return: float = 0.0
    is_return: float = 0.0
    overfit_ratio: float = 1.0
    best_stop_mult: float = 2.0
    best_max_hold: int = 30



@dataclass
class WalkForwardResult:
    """Walk-forward 匯總結果"""
    total_windows: int = 0
    windows: List[WindowResult] = field(default_factory=list)
    oos_avg_return: float = 0.0
    oos_std_return: float = 0.0
    oos_positive_ratio: float = 0.0
    oos_avg_sharpe: float = 0.0
    oos_sharpe_std: float = 0.0
    avg_overfit_ratio: float = 1.0
    is_overfitted: bool = False
    consistency_score: float = 0.0
    recommendation: str = ""


def _generate_date_windows(
    all_dates: List[str],
    train_days: int = DEFAULT_TRAIN_DAYS,
    test_days: int = DEFAULT_TEST_DAYS,
    step_days: int = DEFAULT_STEP_DAYS,
) -> List[Tuple[str, str, str, str]]:
    """
    生成滾動窗口日期範圍。

    Returns:
        [(is_start, is_end, oos_start, oos_end), ...]
    """
    if len(all_dates) < train_days + test_days:
        return []

    windows: List[Tuple[str, str, str, str]] = []
    total_len = len(all_dates)

    start_idx = 0
    window_id = 0
    while start_idx + train_days + test_days <= total_len:
        is_start = all_dates[start_idx]
        is_end_idx = start_idx + train_days - 1
        oos_start_idx = start_idx + train_days
        oos_end_idx = min(oos_start_idx + test_days - 1, total_len - 1)

        is_end = all_dates[is_end_idx]
        oos_start = all_dates[oos_start_idx]
        oos_end = all_dates[oos_end_idx]

        windows.append((is_start, is_end, oos_start, oos_end))

        start_idx += step_days
        window_id += 1

    return windows


def _filter_signals_by_date(
    signals_df: pd.DataFrame,
    start_date: str,
    end_date: str,
) -> pd.DataFrame:
    """依日期區間過濾訊號"""
    mask = (signals_df["signal_date"] >= start_date) & (signals_df["signal_date"] <= end_date)
    return signals_df[mask].copy()


def _filter_price_data_by_date(
    price_data: Dict[str, pd.DataFrame],
    start_date: str,
    end_date: str,
) -> Dict[str, pd.DataFrame]:
    """依日期區間過濾價格資料"""
    result: Dict[str, pd.DataFrame] = {}
    for sid, df in price_data.items():
        if "date" not in df.columns:
            continue
        mask = (df["date"] >= start_date) & (df["date"] <= end_date)
        filtered = df[mask].copy()
        if not filtered.empty:
            result[sid] = filtered
    return result


def _extract_return(metrics: Dict) -> float:
    """從回測指標中提取報酬率"""
    return float(metrics.get("cum_return", metrics.get("total_pnl_pct", 0)) or 0)


def _extract_sharpe(metrics: Dict) -> float:
    """從回測指標中提取 Sharpe"""
    return float(metrics.get("sharpe", 0) or 0)


def run_walk_forward(
    signals_df: pd.DataFrame,
    price_data: Dict[str, pd.DataFrame],
    base_config: BacktestConfig,
    train_days: int = DEFAULT_TRAIN_DAYS,
    test_days: int = DEFAULT_TEST_DAYS,
    step_days: int = DEFAULT_STEP_DAYS,
    regime_at_date: Optional[Dict[str, str]] = None,
) -> WalkForwardResult:
    """
    執行 Walk-Forward 驗證。

    Args:
        signals_df: 完整訊號表
        price_data: 完整價格資料
        base_config: 基礎回測設定
        train_days: in-sample 天數
        test_days: out-of-sample 天數
        step_days: 滾動步進天數
        regime_at_date: 每日市場環境

    Returns:
        WalkForwardResult
    """
    result = WalkForwardResult()

    if signals_df.empty or not price_data:
        result.recommendation = "資料不足，無法執行 Walk-Forward"
        return result

    # [P0-006修復] 窗口日期池改用 price_data 的聯集交易日（與 run_backtest 迴圈一致），
    # 而非 signals_df["signal_date"].unique()。
    # 原因：若訊號稀疏（有效訊號僅出現於 30% 的交易日），則 120 個「訊號日」
    # 可能橫跨 400 個交易日（1.5 年以上），使 IS/OOS 邊界按訊號計量而非實際日曆，
    # 訓練窗口實質上過長，OOS 比例失真，過擬合比率失去可比性。
    all_trading_dates: set = set()
    for pdf in price_data.values():
        if "date" in pdf.columns:
            all_trading_dates.update(pdf["date"].astype(str).tolist())
    all_dates = sorted(list(all_trading_dates))

    # 以訊號的最早/最晚日期限縮交易日期池（防禦性正規化為 YYYY-MM-DD 字串，杜絕 Timestamp 與 str 跨型別比對崩潰）
    raw_sig_min = signals_df["signal_date"].min()
    raw_sig_max = signals_df["signal_date"].max()
    sig_min = pd.to_datetime(raw_sig_min).strftime("%Y-%m-%d") if pd.notna(raw_sig_min) else str(raw_sig_min)
    sig_max = pd.to_datetime(raw_sig_max).strftime("%Y-%m-%d") if pd.notna(raw_sig_max) else str(raw_sig_max)
    all_dates = [d for d in all_dates if sig_min <= str(d)[:10] <= sig_max]

    if len(all_dates) < train_days + test_days:
        result.recommendation = f"交易日不足：{len(all_dates)} < {train_days + test_days}"
        return result

    windows = _generate_date_windows(all_dates, train_days, test_days, step_days)
    if len(windows) < MIN_WINDOWS:
        result.recommendation = f"窗口數不足：{len(windows)} < {MIN_WINDOWS}"
        return result

    window_results: List[WindowResult] = []

    for i, (is_start, is_end, oos_start, oos_end) in enumerate(windows):
        wr = WindowResult(
            window_id=i,
            is_start=is_start,
            is_end=is_end,
            oos_start=oos_start,
            oos_end=oos_end,
        )

        # --- In-Sample 參數優化 ---
        is_signals = _filter_signals_by_date(signals_df, is_start, is_end)
        is_prices = _filter_price_data_by_date(price_data, is_start, is_end)
        
        best_sharpe = -9999.0
        best_stop_mult = 2.0  # 預設值
        best_max_hold = 30    # 預設值
        best_is_metrics = {"total_trades": 0}
        best_is_return = 0.0

        if not is_signals.empty and is_prices:
            is_regime = None
            if regime_at_date:
                is_regime = {d: r for d, r in regime_at_date.items() if is_start <= d <= is_end}
            
            # 參數網格搜尋
            for param_stop in [1.5, 2.0, 2.5, 3.0]:
                for param_hold in [10, 20, 30, 40]:
                    is_config = BacktestConfig(
                        start_date=is_start,
                        end_date=is_end,
                        initial_capital=base_config.initial_capital,
                        buy_fee=base_config.buy_fee,
                        sell_fee=base_config.sell_fee,
                        sell_tax=base_config.sell_tax,
                        slippage=base_config.slippage,
                        entry_mode=base_config.entry_mode,
                        max_positions=base_config.max_positions,
                        max_position_pct=base_config.max_position_pct,
                        risk_per_trade=base_config.risk_per_trade,
                        industry_limit=base_config.industry_limit,
                        universe=base_config.universe,
                        skip_suspended=base_config.skip_suspended,
                        override_stop_mult=param_stop,
                        override_max_hold=param_hold
                    )
                    is_result = run_backtest(is_config, is_signals, is_prices, is_regime)
                    sharpe = _extract_sharpe(is_result.metrics)
                    
                    if sharpe > best_sharpe:
                        best_sharpe = sharpe
                        best_stop_mult = param_stop
                        best_max_hold = param_hold
                        best_is_metrics = is_result.metrics
                        best_is_return = _extract_return(is_result.metrics)
            
            wr.is_metrics = best_is_metrics
            wr.is_trades = int(best_is_metrics.get("total_trades", 0))
            wr.is_return = best_is_return
            wr.best_stop_mult = best_stop_mult
            wr.best_max_hold = best_max_hold
        else:
            wr.is_metrics = {"total_trades": 0}
            wr.is_return = 0.0

        # --- Out-of-Sample 回測 (使用 IS 最優參數) ---
        oos_signals = _filter_signals_by_date(signals_df, oos_start, oos_end)
        oos_prices = _filter_price_data_by_date(price_data, oos_start, oos_end)
        oos_config = BacktestConfig(
            start_date=oos_start,
            end_date=oos_end,
            initial_capital=base_config.initial_capital,
            buy_fee=base_config.buy_fee,
            sell_fee=base_config.sell_fee,
            sell_tax=base_config.sell_tax,
            slippage=base_config.slippage,
            entry_mode=base_config.entry_mode,
            max_positions=base_config.max_positions,
            max_position_pct=base_config.max_position_pct,
            risk_per_trade=base_config.risk_per_trade,
            industry_limit=base_config.industry_limit,
            universe=base_config.universe,
            skip_suspended=base_config.skip_suspended,
            override_stop_mult=wr.best_stop_mult,
            override_max_hold=wr.best_max_hold
        )

        if not oos_signals.empty and oos_prices:
            oos_regime = None
            if regime_at_date:
                oos_regime = {d: r for d, r in regime_at_date.items() if oos_start <= d <= oos_end}
            oos_result = run_backtest(oos_config, oos_signals, oos_prices, oos_regime)
            wr.oos_metrics = oos_result.metrics
            wr.oos_trades = len(oos_result.trades)
            wr.oos_return = _extract_return(oos_result.metrics)
        else:
            wr.oos_metrics = {"total_trades": 0}
            wr.oos_return = 0.0

        # 過擬合比：按 IS / OOS 窗口長度歸一化（避免 40 天 OOS 除以 120 天 IS 產生天然 0.33 假過擬合）
        if wr.is_return != 0:
            _is_norm = wr.is_return / max(1.0, float(train_days))
            _oos_norm = wr.oos_return / max(1.0, float(test_days))
            wr.overfit_ratio = (_oos_norm / _is_norm) if wr.is_return > 0 else 0.0
        else:
            wr.overfit_ratio = 1.0 if wr.oos_return > 0 else 0.0

        window_results.append(wr)

    # --- 匯總 ---
    result.total_windows = len(window_results)
    result.windows = window_results

    oos_returns = [wr.oos_return for wr in window_results if wr.oos_trades > 0]
    oos_sharpes = [_extract_sharpe(wr.oos_metrics) for wr in window_results if wr.oos_trades > 0]
    overfit_ratios = [wr.overfit_ratio for wr in window_results if wr.is_return != 0]

    if oos_returns:
        result.oos_avg_return = float(np.mean(oos_returns))
        result.oos_std_return = float(np.std(oos_returns))
        result.oos_positive_ratio = sum(1 for r in oos_returns if r > 0) / len(oos_returns)
    if oos_sharpes:
        result.oos_avg_sharpe = float(np.mean(oos_sharpes))
        result.oos_sharpe_std = float(np.std(oos_sharpes))
    if overfit_ratios:
        result.avg_overfit_ratio = float(np.mean(overfit_ratios))

    result.is_overfitted = result.avg_overfit_ratio < OVERFIT_RATIO_THRESHOLD

    # 一致性分數 (0-100)
    consistency = 0.0
    if oos_returns:
        consistency += result.oos_positive_ratio * 40  # 正報酬比例佔 40 分
        consistency += max(0, min(20, result.oos_avg_return / 2))  # 平均報酬佔 20 分
        consistency += max(0, min(20, 20 - result.oos_std_return))  # 低波動佔 20 分
        consistency += max(0, min(10, result.oos_avg_sharpe * 5))  # Sharpe 佔 10 分
        if not result.is_overfitted:
            consistency += 10  # 無過擬合加分
    result.consistency_score = round(min(100, consistency), 1)

    # 建議
    if result.consistency_score >= 70:
        result.recommendation = "策略穩健，可投入實盤"
    elif result.consistency_score >= 50:
        result.recommendation = "策略尚可，建議監控 OOS 表現"
    elif result.is_overfitted:
        result.recommendation = "嚴重過擬合，需簡化參數或增加樣本"
    else:
        result.recommendation = "策略不穩定，建議重新設計"

    return result


def walkforward_summary_to_dict(result: WalkForwardResult) -> Dict:
    """將 Walk-Forward 結果轉為摘要字典"""
    return {
        "total_windows": result.total_windows,
        "oos_avg_return": round(result.oos_avg_return, 2),
        "oos_std_return": round(result.oos_std_return, 2),
        "oos_positive_ratio": round(result.oos_positive_ratio * 100, 1),
        "oos_avg_sharpe": round(result.oos_avg_sharpe, 2),
        "oos_sharpe_std": round(result.oos_sharpe_std, 2),
        "avg_overfit_ratio": round(result.avg_overfit_ratio, 2),
        "is_overfitted": result.is_overfitted,
        "consistency_score": result.consistency_score,
        "recommendation": result.recommendation,
        "windows": [
            {
                "window_id": wr.window_id,
                "is_period": f"{wr.is_start} ~ {wr.is_end}",
                "oos_period": f"{wr.oos_start} ~ {wr.oos_end}",
                "is_return": round(wr.is_return, 2),
                "oos_return": round(wr.oos_return, 2),
                "overfit_ratio": round(wr.overfit_ratio, 2),
                "is_trades": wr.is_trades,
                "oos_trades": wr.oos_trades,
                "status": (
                    "優良" if wr.overfit_ratio >= 0.65
                    else ("通過" if wr.overfit_ratio >= OVERFIT_RATIO_THRESHOLD else "過擬合警告")
                ),
            }
            for wr in result.windows
        ],
    }


def run_parameter_sensitivity_analysis(
    signals_df: pd.DataFrame,
    price_data: Dict[str, pd.DataFrame],
    base_config: BacktestConfig,
    param_variations: Optional[List[float]] = None,
) -> Dict[str, Any]:
    """
    參數敏感度分析 (Parameter Sensitivity Analysis)
    測試參數在 ±20% 變動下，回測績效與夏普比率的穩定度。

    Args:
        signals_df: 訊號資料
        price_data: 價格字典
        base_config: 基礎設定
        param_variations: 變動比例，預設 [-0.20, -0.10, 0.0, 0.10, 0.20]

    Returns:
        敏感度分析熱力圖數據與穩健度評分
    """
    if param_variations is None:
        param_variations = [-0.20, -0.10, 0.0, 0.10, 0.20]

    results = []
    base_risk = base_config.risk_per_trade
    base_max_pos = base_config.max_position_pct

    for var in param_variations:
        mod_risk = max(0.002, base_risk * (1.0 + var))
        mod_max_pos = max(0.02, base_max_pos * (1.0 + var))

        cfg = BacktestConfig(
            start_date=base_config.start_date,
            end_date=base_config.end_date,
            initial_capital=base_config.initial_capital,
            buy_fee=base_config.buy_fee,
            sell_fee=base_config.sell_fee,
            sell_tax=base_config.sell_tax,
            slippage=base_config.slippage,
            entry_mode=base_config.entry_mode,
            max_positions=base_config.max_positions,
            max_position_pct=mod_max_pos,
            risk_per_trade=mod_risk,
            industry_limit=base_config.industry_limit,
            universe=base_config.universe,
            skip_suspended=base_config.skip_suspended,
        )

        bt_res = run_backtest(cfg, signals_df, price_data)
        metrics = bt_res.metrics
        results.append({
            "variation_pct": round(var * 100, 1),
            "risk_per_trade": round(mod_risk, 4),
            "max_position_pct": round(mod_max_pos, 4),
            "total_return_pct": metrics.get("cum_return", 0.0),
            "sharpe": metrics.get("sharpe", 0.0),
            "max_drawdown": metrics.get("max_drawdown", 0.0),
        })

    sharpe_list = [r["sharpe"] for r in results]
    sharpe_std = float(np.std(sharpe_list)) if sharpe_list else 0.0
    sharpe_mean = float(np.mean(sharpe_list)) if sharpe_list else 0.0
    cv = (sharpe_std / sharpe_mean) if sharpe_mean > 0 else 999.0

    return {
        "sensitivity_grid": results,
        "sharpe_mean": round(sharpe_mean, 2),
        "sharpe_std": round(sharpe_std, 2),
        "coefficient_of_variation": round(cv, 3),
        "is_stable": cv < 0.35,  # 變異係數 < 0.35 視為參數穩定 plateau
    }

