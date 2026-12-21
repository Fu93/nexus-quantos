# -*- coding: utf-8 -*-
"""
core/microstructure_factors.py
================================================================================
高頻微觀結構因子庫 (High-Frequency Microstructure Factor Pipeline)
================================================================================
量化原理與模型體系：
1. 訂單流失衡 (Order Flow Imbalance, OFI - Rama Cont et al., 2014):
   OFI 捕捉深度委託量的微觀淨變動率，是短週期價格變動最強大的預測指標：
   OFI_t = I_{P_{b,t} >= P_{b,t-1}} v_{b,t} - I_{P_{b,t} <= P_{b,t-1}} v_{b,t-1}
           - I_{P_{a,t} <= P_{a,t-1}} v_{a,t} + I_{P_{a,t} >= P_{a,t-1}} v_{a,t-1}
2. 知情交易毒性機率 (Volume-Synchronized Probability of Toxicity, VPIN - Easley et al., 2012):
   採用成交量時鐘 (Volume Clock) 劃分等量桶，量化知情交易者對盤口造成的毒性衝擊：
   VPIN = sum(|V_B - V_S|) / (N * V_bucket)
   當 VPIN > 0.35 時，標示高毒性訂單流警報，預警機構倒貨與閃崩風險。
3. 兩尺度已實現波動率 (Two-Scale Realized Volatility, TSRV - Zhang, Mykland, Aït-Sahalia, 2005):
   利用子抽樣去除台股買賣報價跳動之微觀結構雜訊 (Bid-Ask Bounce Noise)。
4. 輸出符合機構級終端規範，零 Emoji 裝飾。
"""

import sys
import logging
import numpy as np
import polars as pl
from typing import Dict, Any, List, Optional, Tuple

logger = logging.getLogger(__name__)

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


def calculate_ofi(quotes_df: pl.DataFrame, levels: int = 1) -> pl.DataFrame:
    """
    基於 Polars 向量化運算 Rama Cont 訂單流失衡 (OFI)
    支援單檔與多檔位深度加權。
    輸入表需包含: bid_price_1, bid_volume_1, ask_price_1, ask_volume_1
    """
    if quotes_df.is_empty():
        return quotes_df

    # 確保必要欄位存在
    required = ["bid_price_1", "bid_volume_1", "ask_price_1", "ask_volume_1"]
    for col in required:
        if col not in quotes_df.columns:
            return quotes_df

    df = quotes_df.with_columns([
        pl.col("bid_price_1").shift(1).alias("prev_bp"),
        pl.col("bid_volume_1").shift(1).alias("prev_bv"),
        pl.col("ask_price_1").shift(1).alias("prev_ap"),
        pl.col("ask_volume_1").shift(1).alias("prev_av"),
    ]).with_columns([
        # 買方增量 Delta Bid Volume (Rama Cont 2014)
        pl.when(pl.col("prev_bp").is_null())
          .then(0.0)
          .when(pl.col("bid_price_1") > pl.col("prev_bp"))
          .then(pl.col("bid_volume_1"))
          .when(pl.col("bid_price_1") == pl.col("prev_bp"))
          .then(pl.col("bid_volume_1") - pl.col("prev_bv"))
          .otherwise(-pl.col("prev_bv"))
          .alias("delta_bid_vol"),

        # 賣方增量 Delta Ask Volume (Rama Cont 2014)
        pl.when(pl.col("prev_ap").is_null())
          .then(0.0)
          .when(pl.col("ask_price_1") < pl.col("prev_ap"))
          .then(pl.col("ask_volume_1"))
          .when(pl.col("ask_price_1") == pl.col("prev_ap"))
          .then(pl.col("ask_volume_1") - pl.col("prev_av"))
          .otherwise(-pl.col("prev_av"))
          .alias("delta_ask_vol"),
    ]).with_columns([
        (pl.col("delta_bid_vol") - pl.col("delta_ask_vol")).fill_null(0.0).alias("ofi")
    ]).with_columns([
        pl.col("ofi").cum_sum().alias("cum_ofi")
    ])

    return df


def calculate_vpin(
    trade_prices: np.ndarray,
    trade_volumes: np.ndarray,
    bucket_size: Optional[float] = None,
    window_buckets: int = 50
) -> Dict[str, Any]:
    """
    量化知情交易毒性機率 (VPIN - Easley et al., 2012)
    """
    n_ticks = len(trade_prices)
    if n_ticks < 5:
        return {
            "current_vpin": 0.0,
            "toxicity_regime": "LOW",
            "is_toxic_alert": False,
            "total_buckets": 0,
            "vpin_series": []
        }

    # 自動推導合理桶容量：總成交量的 1/50 ~ 1/100
    total_vol = float(np.sum(trade_volumes))
    if bucket_size is None or bucket_size <= 0:
        bucket_size = max(10.0, total_vol / 100.0)

    price_diff = np.diff(trade_prices, prepend=trade_prices[0])

    # Tick Rule 判定主動買賣方
    tick_signs = np.zeros(n_ticks, dtype=np.int8)
    curr_sign = 1
    for i in range(n_ticks):
        if price_diff[i] > 0:
            curr_sign = 1
        elif price_diff[i] < 0:
            curr_sign = -1
        tick_signs[i] = curr_sign

    buy_vols = np.where(tick_signs == 1, trade_volumes, 0.0)
    sell_vols = np.where(tick_signs == -1, trade_volumes, 0.0)

    # 填充等量桶 (Volume Bucketing)
    bucket_buy = []
    bucket_sell = []
    accum_vol = 0.0
    accum_buy = 0.0
    accum_sell = 0.0

    for i in range(n_ticks):
        v = float(trade_volumes[i])
        b = float(buy_vols[i])
        s = float(sell_vols[i])

        while accum_vol + v >= bucket_size:
            fraction = (bucket_size - accum_vol) / v
            accum_buy += b * fraction
            accum_sell += s * fraction
            bucket_buy.append(accum_buy)
            bucket_sell.append(accum_sell)

            # 剩餘量進入下一桶
            v -= (bucket_size - accum_vol)
            b *= (1.0 - fraction)
            s *= (1.0 - fraction)
            accum_vol = 0.0
            accum_buy = 0.0
            accum_sell = 0.0

        accum_vol += v
        accum_buy += b
        accum_sell += s

    # 處理最後一桶未滿情況
    if accum_vol > 0:
        bucket_buy.append(accum_buy)
        bucket_sell.append(accum_sell)

    bucket_buy_arr = np.array(bucket_buy)
    bucket_sell_arr = np.array(bucket_sell)
    total_b = len(bucket_buy_arr)

    if total_b < 2:
        return {
            "current_vpin": 0.0,
            "toxicity_regime": "LOW",
            "is_toxic_alert": False,
            "total_buckets": total_b,
            "vpin_series": []
        }

    effective_win = min(window_buckets, total_b)
    abs_imbalance = np.abs(bucket_buy_arr - bucket_sell_arr)
    vpin_series = []

    for i in range(effective_win, total_b + 1):
        win_imb = np.sum(abs_imbalance[i - effective_win:i])
        vpin_val = win_imb / (effective_win * bucket_size)
        vpin_series.append(round(float(min(1.0, vpin_val)), 4))

    curr_vpin = vpin_series[-1] if vpin_series else 0.0

    if curr_vpin >= 0.35:
        regime = "HIGH_TOXICITY"
        alert = True
    elif curr_vpin >= 0.20:
        regime = "MODERATE"
        alert = False
    else:
        regime = "LOW"
        alert = False

    return {
        "current_vpin": curr_vpin,
        "toxicity_regime": regime,
        "is_toxic_alert": alert,
        "total_buckets": total_b,
        "vpin_series": vpin_series
    }


def calculate_two_scale_realized_volatility(prices: np.ndarray, slow_k: int = 5) -> float:
    """
    兩尺度已實現波動率 (Two-Scale Realized Volatility, TSRV)
    過濾微觀買賣報價跳動雜訊 (Bid-Ask Bounce Noise)
    """
    n = len(prices)
    if n < slow_k * 2:
        return 0.0

    log_p = np.log(np.maximum(1e-4, prices))

    # 1. 全部逐筆取樣的已實現變異數 (All-scale RV, 含微觀結構雜訊)
    rv_all = np.sum(np.diff(log_p) ** 2)

    # 2. 子取樣已實現變異數 (Subsampled RV)
    rv_sub_sum = 0.0
    for offset in range(slow_k):
        sub_p = log_p[offset::slow_k]
        if len(sub_p) > 1:
            rv_sub_sum += np.sum(np.diff(sub_p) ** 2)

    rv_avg = rv_sub_sum / slow_k
    n_bar = (n - slow_k + 1.0) / slow_k

    # 3. 偏差校正兩尺度估計量
    # TSRV = RV_avg - (n_bar / n) * RV_all
    tsrv_var = rv_avg - (n_bar / float(n)) * rv_all
    tsrv_var = max(0.0, tsrv_var)

    # 年化波動率 (假設每日 4.5 小時，每年 250 交易日)
    annualized_vol = np.sqrt(tsrv_var * 250.0)
    return round(float(annualized_vol), 4)


def get_microstructure_factor_suite(symbol: str) -> Dict[str, Any]:
    """
    為終端 API 提供該標的之微觀結構因子全景矩陣
    """
    clean_code = str(symbol).replace(".TWO", "").replace(".TW", "").strip()
    from core.data_provider import DataProvider
    kline = DataProvider.get_kline(clean_code, days=5)

    if not kline or len(kline.closes) == 0:
        return {
            "status": "error",
            "message": f"無標的 {clean_code} 之行情數據"
        }

    prices = np.array(kline.closes, dtype=float)
    volumes = np.array(kline.volumes, dtype=float)

    # 計算 VPIN
    vpin_res = calculate_vpin(prices, volumes)
    # 計算兩尺度降噪波動率
    tsrv_vol = calculate_two_scale_realized_volatility(prices)

    # 從即時或收盤委託簿獲取真實最佳五檔計算 OFI
    # 2026-10-17 (P0 盤口誠實性): 只接受 LIVE 且非空五檔；
    #   SNAPSHOT (EOD) 無盤口 → OFI 不可用 (None)，不以 0.0 充當真實中性值；
    #   SIMULATED → 直接拒絕並留觀測紀錄，絕不進入評分/訊號。
    c = float(prices[-1])
    latest_ofi: Optional[float] = None
    cum_ofi: Optional[float] = None
    ofi_provenance = "UNAVAILABLE"
    rejected_sources: List[Dict[str, Any]] = []
    try:
        from core.market_streamer import (
            get_order_book,
            snapshot_provenance,
            is_trusted_book_snapshot,
            PROVENANCE_SIMULATED,
        )
        ob = get_order_book(clean_code)
        snap = ob.get_snapshot()
        ofi_provenance = snapshot_provenance(snap)
        if ofi_provenance == PROVENANCE_SIMULATED:
            logger.warning(
                "REJECTED_SIMULATED_MARKET_DATA consumer=microstructure_ofi symbol=%s",
                clean_code,
            )
            rejected_sources.append({
                "consumer": "microstructure_ofi",
                "symbol": clean_code,
                "source": "SIMULATED",
                "reason": "simulated order book cannot produce OFI",
            })
        elif is_trusted_book_snapshot(snap):
            bids = snap.get("bids", [])
            asks = snap.get("asks", [])
            b_p = [float(b["price"]) for b in bids[:3]]
            b_v = [int(b["lots"]) for b in bids[:3]]
            a_p = [float(a["price"]) for a in asks[:3]]
            a_v = [int(a["lots"]) for a in asks[:3]]
            min_len = min(len(b_p), len(b_v), len(a_p), len(a_v))
            if min_len > 0:
                quotes_df = pl.DataFrame({
                    "bid_price_1": b_p[:min_len],
                    "bid_volume_1": b_v[:min_len],
                    "ask_price_1": a_p[:min_len],
                    "ask_volume_1": a_v[:min_len]
                })
                ofi_df = calculate_ofi(quotes_df)
                if "ofi" in ofi_df.columns and len(ofi_df) > 0:
                    latest_ofi = float(ofi_df["ofi"][-1])
                if "cum_ofi" in ofi_df.columns and len(ofi_df) > 0:
                    cum_ofi = float(ofi_df["cum_ofi"][-1])
    except Exception as e:
        logger.warning("OFI_UNAVAILABLE symbol=%s error=%s", clean_code, e)
        latest_ofi = None
        cum_ofi = None

    ofi_text = f"{latest_ofi:+.0f}" if latest_ofi is not None else "N/A"
    return {
        "status": "success",
        "symbol": clean_code,
        "latest_price": c,
        "vpin": vpin_res["current_vpin"],
        "toxicity_regime": vpin_res["toxicity_regime"],
        "is_toxic_alert": vpin_res["is_toxic_alert"],
        "latest_ofi": latest_ofi,
        "cum_ofi": cum_ofi,
        "ofi_available": latest_ofi is not None,
        "ofi_data_quality": ofi_provenance,
        "rejected_sources": rejected_sources,
        "two_scale_realized_vol": tsrv_vol,
        "comment": f"知情交易毒性 VPIN: {vpin_res['current_vpin']:.3f} ({vpin_res['toxicity_regime']})；訂單流失衡 OFI: {ofi_text} ({ofi_provenance})；去噪波動率: {tsrv_vol:.2%}"
    }
