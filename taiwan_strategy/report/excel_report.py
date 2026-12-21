"""
Excel 報告生成 (Daily Report)
==============================
產生格式化的 .xlsx 策略報告。
"""

import pandas as pd
from datetime import datetime
from pathlib import Path
from typing import Optional


def generate_excel_report(
    output_dir: str,
    date: str,
    all_signals_df: pd.DataFrame,
    regime_label: str,
    open_positions: Optional[pd.DataFrame] = None,
    backtest_metrics: Optional[dict] = None,
) -> str:
    """
    產生每日 Excel 策略報告

    Args:
        output_dir: 輸出目錄
        date: 報告日期 (YYYY-MM-DD)
        all_signals_df: 訊號 DataFrame
        regime_label: 市場環境標籤
        open_positions: 目前持倉 DataFrame
        backtest_metrics: 回測績效指標 dict

    Returns:
        Excel 檔案路徑
    """
    base_path = Path(output_dir)
    if base_path.name == "daily_reports":
        output_path = base_path / f"{date}.xlsx"
    else:
        output_path = base_path / "daily_reports" / f"{date}.xlsx"
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with pd.ExcelWriter(output_path) as writer:
        # Sheet 1: 訊號明細
        if not all_signals_df.empty:
            all_signals_df.to_excel(writer, sheet_name="訊號明細", index=False)

        # Sheet 2: 績效摘要
        if backtest_metrics:
            perf_df = pd.DataFrame([backtest_metrics])
            perf_df.to_excel(writer, sheet_name="績效摘要", index=False)

        # Sheet 3: 產業歸因
        if "industry" in all_signals_df.columns and not all_signals_df.empty:
            agg_dict = {"stock_id": "count"}
            if "fund_score" in all_signals_df.columns:
                agg_dict["fund_score"] = "mean"
            elif "score" in all_signals_df.columns:
                # 相容舊版或其它欄位名稱
                agg_dict["score"] = "mean"
            
            try:
                industry_stats = all_signals_df.groupby("industry").agg(agg_dict).round(1)
                cols_rename = {"stock_id": "訊號數"}
                if "fund_score" in agg_dict:
                    cols_rename["fund_score"] = "平均基本面分數"
                elif "score" in agg_dict:
                    cols_rename["score"] = "平均基本面分數"
                industry_stats = industry_stats.rename(columns=cols_rename)
                industry_stats.to_excel(writer, sheet_name="產業歸因")
            except Exception as e:
                print(f"[WARN] 產出 Excel 產業歸因頁籤失敗: {e}")

        # Sheet 4: 持倉
        if open_positions is not None and not open_positions.empty:
            open_positions.to_excel(writer, sheet_name="目前持倉", index=False)

    return str(output_path)