import pandas as pd

def adjust_price_for_dividends(price_df: pd.DataFrame, dividend_df: pd.DataFrame = None) -> pd.DataFrame:
    """
    對歷史股價進行除權息還原 (Backward Adjustment)。
    
    Args:
        price_df: 必須包含 date, close, open, max, min, volume
        dividend_df: 包含 date (除權息日), cash_dividend (現金股利), stock_dividend (股票股利, 每千股配發股數)
                     未提供時保留原始價格與成交量，並標註缺少事件資料。
                     
    Returns:
        pd.DataFrame: 還原後的股價
    """
    if price_df.empty:
        return price_df

    df = price_df.copy()
    df['date'] = pd.to_datetime(df['date'])
    df = df.sort_values('date').reset_index(drop=True)
    df['adj_factor'] = 1.0

    if dividend_df is None or dividend_df.empty:
        # A gap, even with quiet volume, is not a corporate action record.
        # Inferring one from the entire file rewrites yesterday's ATR, cash
        # sizing and execution prices each time new bars are appended.
        df.attrs["dividend_adjustment_source"] = "raw_no_event_table"
        df.attrs["dividend_adjustment_degraded"] = True
        df["vol_factor"] = 1.0
        return df

    # 預設調整乘數為 1.0 (當前最新價格不調，越往過去調越小)
    df.attrs["dividend_adjustment_source"] = "event_table"
    df.attrs["dividend_adjustment_degraded"] = False
    df['adj_factor'] = 1.0
    # 2026-10-12 修復(數學): 成交量只該隨「股數」變動 (股票股利/分割) 調整 ——
    #   現金股利不改變股數, 故另用一條只含股票股利因子的 vol_factor 累乘。
    df['vol_factor'] = 1.0
    
    # 由近到遠處理除權息
    dividend_df = dividend_df.assign(date=pd.to_datetime(dividend_df["date"]))
    dividend_df = dividend_df.loc[dividend_df["date"] <= df["date"].max()].sort_values("date", ascending=False)
    
    for _, row in dividend_df.iterrows():
        ex_date = row['date']
        cash_div = row.get('cash_dividend', 0.0)
        stock_div = row.get('stock_dividend', 0.0) # 每千股配發股數，例如 50 代表 5%
        
        # 找到除權息日前一天的收盤價 (前一日收盤價)
        prev_mask = df['date'] < ex_date
        if not prev_mask.any():
            continue
        prev_idx = df[prev_mask].index[-1]
        prev_close = df.loc[prev_idx, 'close']
        
        # 計算參考價: (前日收盤 - 現金股利) / (1 + 股票股利/1000)
        if prev_close <= 0:
            continue
            
        stock_ratio = stock_div / 1000.0
        ref_price = (prev_close - cash_div) / (1 + stock_ratio)
        
        # 當次除權息的還原比例 (向後調整，也就是前日價格要往下打折)
        # 例如 100 元除息 5 元，參考價 95。adj_ratio = 95 / 100 = 0.95
        adj_ratio = ref_price / prev_close
        
        # 將 ex_date "之前" 的所有 adj_factor 乘上這個比例
        df.loc[df['date'] < ex_date, 'adj_factor'] *= adj_ratio

        # 2026-10-12 修復(數學): 純現金股利 (stock_ratio=0) 不改變股數 → 歷史成交量必須
        #   完全不動。舊碼一律 volume /= adj_factor, 會把現金股利造成的價格折幅 (例: 5% 殖利率
        #   → ×1.0526) 灌進成交量, 使除息前的 OBV / 量比 / 量價訊號被系統性高估。
        #   成交量僅隨股數調整: 除以純股票股利的價格因子 1/(1+stock_ratio)。
        if stock_ratio > 0:
            df.loc[df['date'] < ex_date, 'vol_factor'] *= (1.0 / (1.0 + stock_ratio))

    # 套用還原乘數（同時支援 Yahoo/TWSE 欄位 high/low 與 FinMind 欄位 max/min）
    for col in ['open', 'high', 'low', 'max', 'min', 'close']:
        if col in df.columns:
            df[col] = df[col] * df['adj_factor']
            
    # 成交量反向調整 (除權後股數變多，歷史成交量應等比例放大) —— 僅依股數因子, 見上
    if 'volume' in df.columns:
        df['volume'] = df['volume'] / df['vol_factor']

    return df
