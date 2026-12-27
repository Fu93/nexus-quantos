"""
共用訊號產生模組 (Generate Signal)
================================
回測與生產共用同一套 generate_signal 函數。

從 strategy_v4_5.py 的 get_signal() 抽取核心邏輯，
加入完整型別提示與參數化設計。
"""

import logging

import numpy as np
import pandas as pd
from typing import Optional, Dict, Any, Tuple

logger = logging.getLogger(__name__)

from ..config import FEATURE_FLAGS, get_settings
from ..config.versions import get_version_tag

# ---- 信心計算 ----
from .confidence import FIXED_CONFIDENCE_MAP

# ---- 技術過濾門檻 ----
ATR_SPIKE_THRESHOLD = 2.0
VWAP_Z_THRESHOLD = 2.0
PRICE_RANGE_WINDOW = 60
PRICE_RANGE_DISCOUNT_PCT = 30
VOL_CLUSTER_HIGH_PCT = 80
VOL_CLUSTER_LOW_PCT = 20

# ---- 估值風控與加成門檻 ----
VALUATION_LOW_CONF_BONUS = 5.0
EXCELLENT_FUND_SCORE_THRESHOLD = 80.0

# ---- 產業輪動門檻與加成 ----
SECTOR_ROTATION_HIGH_PCT = 80.0
SECTOR_ROTATION_LOW_PCT = 20.0
SECTOR_LEADER_CONF_BONUS = 3.0
SECTOR_LEADER_FUND_BONUS = 5.0
SECTOR_LAGGARD_CONF_PENALTY = -3.0

# ---- 技術確認與籌碼替代數據門檻 ----
PRICE_RANGE_DUAL_DISCOUNT_BONUS = 5.0
PRICE_RANGE_SINGLE_DISCOUNT_BONUS = 2.0
SUPERTREND_CONF_BONUS = 3.0
SUPERTREND_DEFAULT_PERIOD = 10
SUPERTREND_DEFAULT_MULTIPLIER = 3.0

MAJOR_HOLDER_PCT_THRESHOLD = 60.0
MAJOR_HOLDER_CONF_BONUS = 2.0
BRANCH_NET_BUY_RATIO_THRESHOLD = 0.10
BRANCH_NET_BUY_CONF_BONUS = 2.0

RSI_BULL_LOWER = 40.0
RSI_BULL_UPPER = 70.0
RSI_BEAR_LOWER = 30.0
RSI_BEAR_UPPER = 60.0
DYNAMIC_RSI_BULL_PCT_MIN = 20.0
DYNAMIC_RSI_BULL_PCT_MAX = 60.0
DYNAMIC_RSI_BEAR_PCT_MIN = 60.0
DYNAMIC_RSI_BEAR_PCT_MAX = 100.0

ADX_MIN_TREND_THRESHOLD = 15.0
REQUIRED_LONG_CONFIRMATIONS = 2
COLLINEARITY_DISCOUNT_STEP = 0.10
COLLINEARITY_DISCOUNT_MIN = 0.50

_GLOBAL_SCRAPER_MGR = None

# ---- 產業調整偏移 (從 sector_rotation_adjustment) ----
def _sector_rotation_adjustment(industry: str, sector_ranks: Dict) -> Tuple[float, float]:
    """根據產業輪動排名回傳 (信心偏移, 基本面偏移)"""
    if not sector_ranks or industry not in sector_ranks:
        return 0, 0
    pct = sector_ranks[industry].get("alpha_60d_pct")
    if pct is None:
        return 0, 0
    if pct >= SECTOR_ROTATION_HIGH_PCT:
        return SECTOR_LEADER_CONF_BONUS, SECTOR_LEADER_FUND_BONUS
    if pct <= SECTOR_ROTATION_LOW_PCT:
        return SECTOR_LAGGARD_CONF_PENALTY, 0
    return 0, 0


def _get_price_range_position(df: pd.DataFrame, window: int = PRICE_RANGE_WINDOW) -> Optional[float]:
    """計算價格在過去 window 日的高低區間位置 (%)"""
    if df is None or len(df) < window:
        return None
    recent = df.tail(window)
    hi = recent["high"].max() if "high" in recent.columns else recent["max"].max()
    lo = recent["low"].min() if "low" in recent.columns else recent["min"].min()
    if pd.isna(hi) or pd.isna(lo) or hi == lo:
        return None
    close = df.iloc[-1]["close"]
    return round(float((close - lo) / (hi - lo) * 100), 1)


def _technical_strength_bonus(df: pd.DataFrame, sig: Dict[str, Any], direction: int) -> float:
    """技術強度加成：依 ADX 趨勢強度、SuperTrend 對齊與 RSI 位置加分。

    目的：讓無 ML 時的信心值不只是基本面分數的線性函數，
    而是反映個股當下技術面強度，供 Top-N 排名選出「技術面較強」的標的。
    direction 為 1(多頭) 或 -1(放空)，加成會依方向挑選「順勢」的技術結構。

    Returns:
        0 ~ 7.5 的加成值
    """
    if df is None or df.empty:
        return 0.0
    latest = df.iloc[-1]
    bonus = 0.0

    # ADX 趨勢強度：無真實趨勢不給分，趨勢越強分數越高
    adx = latest.get("adx", np.nan)
    if pd.notna(adx):
        if adx >= 30:
            bonus += 4.0
        elif adx >= 25:
            bonus += 2.0

    # SuperTrend 與方向對齊加分
    st = sig.get("supertrend_dir")
    if st == direction:
        bonus += 2.0

    # RSI 動態位置：順勢且不過熱/不過冷的中段位置最健康
    rsi_pct = latest.get("rsi_percentile", np.nan)
    if direction == 1 and pd.notna(rsi_pct):
        if 45 <= rsi_pct <= 60:
            bonus += 1.5
    elif direction == -1 and pd.notna(rsi_pct):
        if 60 <= rsi_pct <= 85:
            bonus += 1.5

    return round(bonus, 1)


def generate_signal(
    stock_id: str,
    score: float,
    reasons: list,
    df: pd.DataFrame,
    regime: str = "sideway",
    regime_params: Optional[Dict[str, Any]] = None,
    sector_ranks: Optional[Dict] = None,
    industry: str = "未分類",
    valuation: tuple = (None, None),
    weekly_trend: str = "neutral",
    feature_flags: Optional[Dict] = None,
    confidence_override: Optional[float] = None,
    as_of_date: Optional[str] = None,
    mode: str = "live",
    sector_adj_override: Optional[tuple] = None,
    ml_predict_fn: Optional[Any] = None,
    oos_acc_override: Optional[float] = None,
    pure_alpha_score: Optional[float] = None,
    orthogonalized_factors: Optional[Dict[str, float]] = None,
    missing_required_data: bool = False,
) -> Dict:
    """
    產生交易訊號（生產與回測共用入口）

    Args:
        stock_id: 股票代碼
        score: 模型起始分數，可能已含產業鏈加成 (0-100)
        reasons: 基本面原因清單
        df: 每日價格 DataFrame (需含 ema9, ema21, ema50, rsi, adx, atr, vwap_z 等)
        regime: 市場環境 (bull/sideway/bear)
        regime_params: 環境參數 dict，若為 None 則用預設值
        sector_ranks: 產業輪動排名
        industry: 產業名稱
        valuation: (估值位置, 估值詳細)
        weekly_trend: 週線趨勢
        feature_flags: 功能開關，None 則用全局 FEATURE_FLAGS
        confidence_override: 複寫信心值 (用於固定信心)
        as_of_date: 日期（用於回測 Point-in-Time）
        mode: "live" 或 "backtest"
        sector_adj_override: (conf_adj, fund_adj) 若已外部計算，直接傳入跳過內部計算
        ml_predict_fn: ML 預測函數 (df, horizon) -> (direction, conf, oos_acc)，用於動態信心
        oos_acc_override: 外部提供的 OOS accuracy
        missing_required_data: 只對策略明定為必要且缺失的資料扣分，選填的財報不在此列

    Returns:
        Dict with keys:
            short, mid, long (1/-1/0)
            conf, conf_effective, oos_acc
            fund_reasons, tech_reason
            atr_at_entry, atr_percentile
            valuation_position, valuation_detail, valuation_blocked
            sector_conf_adj, sector_fund_adj
            weekly_trend, price_range_position, price_range_note
    """

    if type(missing_required_data) is not bool:
        raise ValueError("missing_required_data must be a boolean")
    reasons = list(reasons)
    flags = feature_flags or FEATURE_FLAGS

    # 防堵未來函數 (Look-ahead Bias Prevention)
    # 確保傳入的價格資料絕對不能包含 > as_of_date 的記錄
    if as_of_date and df is not None and not df.empty:
        max_date = df.iloc[-1]["date"]
        if not isinstance(max_date, str):
            max_date = pd.Timestamp(max_date).strftime("%Y-%m-%d")
        if max_date > as_of_date:
            raise ValueError(
                f"[Look-ahead Bias Detected] 試圖在 {as_of_date} 產生訊號，"
                f"但傳入的價格資料包含了未來的日期 {max_date}！"
            )

    # 預設 regime_params
    if regime_params is None:
        from ..config.regime_params import REGIME_BASE
        base = REGIME_BASE.get(regime, REGIME_BASE["sideway"])
        regime_params = {
            "CONFIDENCE_THRESHOLD": base["CONFIDENCE_THRESHOLD"],
            "MIN_FUND_SCORE_SHORT": base["MIN_FUND_SCORE_SHORT"],
            "ATR_STOP_MULTIPLIER": dict(base["ATR_STOP_MULTIPLIER"]),
            "MAX_HOLD_DAYS": dict(base["MAX_HOLD_DAYS"]),
            "allow_short_buy": base["allow_short_buy"],
            "allow_shorting": base.get("allow_shorting", True),
        }

    # 產業輪動偏移
    if sector_adj_override is not None:
        conf_adj, fund_adj = sector_adj_override
    elif flags.get("sector_rotation", True):
        conf_adj, fund_adj = _sector_rotation_adjustment(industry, sector_ranks or {})
    else:
        conf_adj, fund_adj = 0, 0

    # 整合正交化純 Alpha 分數（無論是否使用 confidence_override 或 ML，皆先安全解析，避免 UnboundLocalError）
    clean_alpha = None
    if pure_alpha_score is not None:
        try:
            val = float(pure_alpha_score)
            if not np.isnan(val) and not np.isinf(val):
                clean_alpha = val
        except (ValueError, TypeError):
            clean_alpha = None

    # 信心值 (固定或 ML)
    if confidence_override is not None:
        conf = confidence_override
        oos_acc = oos_acc_override
    elif flags.get("use_ml_confidence", False) and ml_predict_fn is not None:
        _direction, conf, oos_acc = ml_predict_fn(df)
    else:
        # [Phase 3 Fix] 當沒有 ML 模型時，不再退回全市場皆為 75 的假信心值，
        # 而是根據基本面分數與大盤環境，動態加權出一個真實反映個股差異的信心分數
        base_conf = 50.0
        eval_score = (0.5 * score + 0.5 * clean_alpha) if clean_alpha is not None else score
        # 基本面/純 Alpha 加成 (最高 +20)
        fund_bonus = (min(100.0, max(0.0, float(eval_score))) / 100.0) * 20.0
        # 大盤環境加成
        regime_bonus = 5.0 if regime == "bull" else (0.0 if regime == "sideway" else -5.0)

        conf = round(base_conf + fund_bonus + regime_bonus, 1)
        # 限制範圍
        conf = max(40.0, min(95.0, conf))
        oos_acc = oos_acc_override

    conf_effective = conf + conf_adj
    score_effective = ((0.5 * score + 0.5 * clean_alpha) if clean_alpha is not None else score) + fund_adj

    # 財報空窗期處理 (Fundamental Staleness Decay)
    if as_of_date:
        if not hasattr(generate_signal, "_month_cache"):
            generate_signal._month_cache = {}
        if as_of_date not in generate_signal._month_cache:
            generate_signal._month_cache[as_of_date] = pd.to_datetime(as_of_date).month
        curr_month = generate_signal._month_cache[as_of_date]
        # 空窗期：12, 1, 2, 3月 (Q3發布後至年報)，與 6, 7月 (Q1發布後至Q2)
        if curr_month in [12, 1, 2, 3, 6, 7]:
            decay_factor = 0.8
            score_effective = score_effective * decay_factor
            if not any("財報空窗期" in str(r) for r in reasons):
                reasons.append("處於財報空窗期，基本面權重動態調降")

    # Display copy and translation must never change a decision.
    if missing_required_data:
        conf_effective -= 25.0  # 信心值扣除 25 分
        score_effective -= 20.0  # 基本面分數扣除 20 分

    # 估值處理
    val_position, val_detail = valuation
    valuation_blocked = False
    if val_position == "high":
        # 估值透支一律阻擋追高買進，落實安全邊際風控
        valuation_blocked = True
    elif val_position == "low":
        conf_effective += VALUATION_LOW_CONF_BONUS


    # 最新指標
    latest = df.iloc[-1]

    # 價格區間折扣信號
    price_range_pos = _get_price_range_position(df)
    price_range_note = None
    if price_range_pos is not None and price_range_pos <= PRICE_RANGE_DISCOUNT_PCT:
        if val_position == "low":
            conf_effective += PRICE_RANGE_DUAL_DISCOUNT_BONUS
            price_range_note = f"技術面區間位置{price_range_pos}% + 估值分位偏低，雙重打折加分"
        else:
            conf_effective += PRICE_RANGE_SINGLE_DISCOUNT_BONUS
            price_range_note = f"技術面區間位置{price_range_pos}%，偏向折價區"

    # 基底
    sig = {
        "short": 0,
        "mid": 0,
        "long": 0,
        "conf": conf,
        "conf_effective": round(conf_effective, 1),
        "tech_score": 0.0,  # 技術強度加成（0~7.5），於短線方向確認時由 _technical_strength_bonus 填入
        # The facade supplies the separate financial component from dated reports.
        "fund_score": None,
        "missing_required_data": missing_required_data,
        "score": round(score_effective, 1),
        "oos_acc": oos_acc,
        "fund_reasons": reasons,
        "tech_reason": "",
        "atr_at_entry": float(latest.get("atr", np.nan)),
        "atr_percentile": float(latest.get("atr_percentile", np.nan)) if pd.notna(latest.get("atr_percentile", np.nan)) else None,
        "valuation_position": val_position,
        "valuation_detail": val_detail,
        "valuation_blocked": valuation_blocked,
        "sector_conf_adj": conf_adj,
        "sector_fund_adj": fund_adj,
        "weekly_trend": weekly_trend,
        "price_range_position": price_range_pos,
        "price_range_note": price_range_note,
        "pure_alpha_score": round(float(pure_alpha_score), 2) if pure_alpha_score is not None else None,
        "orthogonalized_factors": orthogonalized_factors or {},
    }

    if len(df) < 51:
        return sig

    conf_threshold = regime_params["CONFIDENCE_THRESHOLD"]
    fund_short_min = regime_params["MIN_FUND_SCORE_SHORT"]
    allow_short_buy = regime_params.get("allow_short_buy", True)

    # VWAP 過濾
    vwap_z = latest.get("vwap_z", np.nan)
    vwap_overextended = flags.get("vwap_filter", True) and pd.notna(vwap_z) and abs(vwap_z) > VWAP_Z_THRESHOLD

    # 整合 TradingView 指標 (SuperTrend & Heikin Ashi)
    # 優先從 df 中直接讀取已計算好並快取的指標，避免每日 O(N^2) 重複迴圈計算
    if "supertrend_dir" in latest and "ha_trend" in latest:
        st_dir = int(latest["supertrend_dir"])
        sig["supertrend_dir"] = st_dir
        if st_dir == 1:
            conf_effective = min(100.0, conf_effective + SUPERTREND_CONF_BONUS)  # SuperTrend 多頭軌道加成
            sig["conf_effective"] = round(conf_effective, 1)
        sig["ha_trend"] = int(latest["ha_trend"])
    else:
        try:
            from taiwan_strategy.factors.tradingview_indicators import supertrend, heikin_ashi
            st_df = supertrend(df, period=SUPERTREND_DEFAULT_PERIOD, multiplier=SUPERTREND_DEFAULT_MULTIPLIER)
            ha_df = heikin_ashi(df)

            if not st_df.empty and "supertrend_dir" in st_df.columns:
                st_dir = int(st_df["supertrend_dir"].iloc[-1])
                sig["supertrend_dir"] = st_dir
                if st_dir == 1:
                    conf_effective = min(100.0, conf_effective + SUPERTREND_CONF_BONUS)  # SuperTrend 多頭軌道加成
                    sig["conf_effective"] = round(conf_effective, 1)

            if not ha_df.empty and "ha_trend" in ha_df.columns:
                sig["ha_trend"] = int(ha_df["ha_trend"].iloc[-1])
        except Exception as e:
            # 2026-10-18 (靜默失敗可觀測化): 舊碼吞掉例外 → SuperTrend/HA 欄位直接缺席，
            #   看起來跟「策略不需要這兩個指標」一樣。改為記錄並在訊號卡上留旗標。
            sig["tv_indicator_degraded"] = True
            sig["tv_indicator_error"] = f"{type(e).__name__}: {e}"
            logger.warning(
                "generate_signal TRADINGVIEW_INDICATOR_FAILED stock=%s error=%s: %s",
                stock_id, type(e).__name__, e
            )
    
    # 整合爬蟲高 Alpha 替代數據 (千張大戶與主力分點)
    # 僅在實盤模式 (mode == "live") 且非離線時才進行實時網頁爬取，回測時直接使用預設降級值 (0.0) 避免發送成千上萬次 HTTP 請求導致超時與被封 IP
    if mode == "live":
        try:
            global _GLOBAL_SCRAPER_MGR
            if _GLOBAL_SCRAPER_MGR is None:
                from taiwan_strategy.scrapers.manager import ScraperManager
                _GLOBAL_SCRAPER_MGR = ScraperManager()
                
            tdcc_data = _GLOBAL_SCRAPER_MGR.run_tdcc_scraping(stock_id, date_str=as_of_date)
            branch_data = _GLOBAL_SCRAPER_MGR.run_branch_scraping(stock_id, date_str=as_of_date)

            major_holder_pct = float(tdcc_data.get("major_holder_pct", 0) or 0.0)
            branch_net_buy_ratio = float(branch_data.get("branch_net_buy_ratio", 0) or 0.0)

            sig["major_holder_pct"] = major_holder_pct
            sig["branch_net_buy_ratio"] = branch_net_buy_ratio
            fund_reasons_list = list(sig.get("fund_reasons") or [])

            if major_holder_pct >= MAJOR_HOLDER_PCT_THRESHOLD:
                conf_effective = min(100.0, conf_effective + MAJOR_HOLDER_CONF_BONUS)
                sig["conf_effective"] = round(conf_effective, 1)
                fund_reasons_list.append(f"千張大戶持股集中 ({major_holder_pct:.1f}%)")

            if branch_net_buy_ratio > BRANCH_NET_BUY_RATIO_THRESHOLD:
                conf_effective = min(100.0, conf_effective + BRANCH_NET_BUY_CONF_BONUS)
                sig["conf_effective"] = round(conf_effective, 1)
                fund_reasons_list.append(f"主力分點淨買超 ({branch_net_buy_ratio*100:.1f}%)")

            sig["fund_reasons"] = fund_reasons_list
        except Exception:
            sig["major_holder_pct"] = 0.0
            sig["branch_net_buy_ratio"] = 0.0
    else:
        sig["major_holder_pct"] = 0.0
        sig["branch_net_buy_ratio"] = 0.0


    # === 短線訊號 ===
    # [Step C 止血底線] 進場位置：距 20 日高點 %，供短線多方抄底抑制
    #   (dist = (close / max(high,近20日) - 1) * 100；樣本不足時 NaN，不剔除)
    dist_min = float(flags.get("dist_hi20_min", -3.0))
    dist_hi20 = np.nan
    if df is not None and len(df) >= 20 and "high" in df.columns and "close" in df.columns:
        _hi20 = float(df["high"].iloc[-20:].max())
        if _hi20 and _hi20 > 0:
            dist_hi20 = (float(df["close"].iloc[-1]) / _hi20 - 1.0) * 100.0

    # 使用動態百分位取代寫死的 40 < RSI < 70
    rsi_pct = latest.get("rsi_percentile", np.nan)
    if pd.isna(rsi_pct):
        rsi_cond_up = (RSI_BULL_LOWER < latest.get("rsi", 0) < RSI_BULL_UPPER)
        rsi_cond_down = (RSI_BEAR_LOWER < latest.get("rsi", 0) < RSI_BEAR_UPPER)
    else:
        # 位於過去半年 RSI 分佈的 20% ~ 60% 區間 (多頭進場)
        # 位於過去半年 RSI 分佈的 60% ~ 100% 區間 (放空進場, 空頭排列下RSI高檔反轉機率高)
        rsi_cond_up = (DYNAMIC_RSI_BULL_PCT_MIN <= rsi_pct <= DYNAMIC_RSI_BULL_PCT_MAX)
        rsi_cond_down = (DYNAMIC_RSI_BEAR_PCT_MIN <= rsi_pct <= DYNAMIC_RSI_BEAR_PCT_MAX)

    # 共線性折扣機制 (Collinearity Discount)
    mom_count = 0
    if latest.get("ema9", 0) > latest.get("ema21", 0): mom_count += 1
    if sig.get("supertrend_dir") == 1: mom_count += 1
    if latest.get("macd", 0) > 0: mom_count += 1
    if rsi_cond_up: mom_count += 1

    # 指標越多，折扣越重，防止假性過度自信
    collinearity_discount = max(COLLINEARITY_DISCOUNT_MIN, 1.0 - COLLINEARITY_DISCOUNT_STEP * (mom_count - 1)) if mom_count > 0 else 1.0

    # === 短線多頭訊號 ===
    if score_effective >= fund_short_min and conf_effective >= conf_threshold and not valuation_blocked:
        if latest.get("ema9", 0) > latest.get("ema21", 0) and rsi_cond_up:
            adx = latest.get("adx", np.nan)
            
            # 多頭技術確認計數（避免在無趨勢的橫盤或中期空頭排列中盲目追高）
            long_confirmations = 0
            if sig.get("supertrend_dir") == 1:
                long_confirmations += 1
            if latest.get("ema21", 0) > latest.get("ema50", 0):
                long_confirmations += 1
            if pd.notna(vwap_z) and vwap_z > 0:
                long_confirmations += 1
                
            # 收緊多頭進場：強制要求至少 2 項技術確認（例如 SuperTrend 偏多 + 均線多頭排列），過濾死貓跳
            required_long_conf = REQUIRED_LONG_CONFIRMATIONS

            
            # 趨勢強度過濾：adx >= 15
            has_trend = pd.isna(adx) or adx >= ADX_MIN_TREND_THRESHOLD
            
            if not has_trend or long_confirmations < required_long_conf:
                sig["tech_reason"] = f"多頭技術確認不足 ({long_confirmations}/{required_long_conf}) 或無趨勢 (ADX={adx:.1f})"
            elif not allow_short_buy:
                sig["tech_reason"] = "空頭環境抑制短線買入訊號"
            elif vwap_overextended and vwap_z > 0:
                sig["tech_reason"] = f"VWAP偏離達{vwap_z:.1f} 個標準差，抑制短線追高買入"
            elif not (pd.isna(dist_hi20) or dist_hi20 >= dist_min):
                # [Step C 止血底線] 進場位置過低=抄底：排除距 20 日高點 < dist_hi20_min(-3%) 的
                #   短線多方單。root-cause 證明此類訊號多為死單(stall)/停損；A/B 止血 10%
                #   （勝率 47.1→50.5%、淨損 -729k→-658k）。僅套用 short 週期多路徑。
                sig["tech_reason"] = f"距20日高點{dist_hi20:.1f}% < {dist_min}%，抑制抄底短線買入"
            elif flags.get("use_lorentzian_filter", True) and latest.get("lorentzian_pred", 0.0) < float(flags.get("lz_long_min", 0.05)):
                # [B4 多方 alpha 強化] lorentzian 預估下限從 0 提升至 lz_long_min(0.05)：
                #   A/B 勝出方案，砍掉歷史績效偏差的空頭預估短線多方單，降低持有期滿失血。
                #   僅影響 short 週期多路徑，不動 mid/long（其 lz 多為 0，加門檻會餓死訊號）。
                sig["tech_reason"] = f"羅倫茲ML預估不足 ({latest.get('lorentzian_pred')} < {flags.get('lz_long_min', 0.05)})，抑制短線買入"
            else:
                sig["short"] = 1
                # 技術強度加成：獎勵 ADX 強、SuperTrend 順勢的標的，供 Top-N 排名使用
                _ts_bonus = _technical_strength_bonus(df, sig, 1)
                sig["tech_score"] = _ts_bonus
                sig["conf_effective"] = round(
                    conf_effective * collinearity_discount + _ts_bonus, 1
                )
                st_note = " [SuperTrend多頭]" if sig.get("supertrend_dir") == 1 else ""
                pct_note = f", 動態RSI={rsi_pct:.0f}%" if not pd.isna(rsi_pct) else ""
                lorentz_note = f", 羅倫茲預估={latest.get('lorentzian_pred')}" if pd.notna(latest.get('lorentzian_pred')) else ""
                sig["tech_reason"] = f"EMA9 > EMA21{pct_note}{st_note}{lorentz_note} (確認{long_confirmations}/{required_long_conf}, 共線性折數 {collinearity_discount:.2f})"


    # === 短線放空訊號（從嚴過濾，避免技術面放行過多放空檔）===
    # A. 多空解耦：放空獨立閘門，不再與買進共用門檻
    # E. 大盤開關：bull 環境不逆勢放空
    allow_shorting = regime_params.get("allow_shorting", True)
    if (
        allow_shorting
        and conf_effective >= conf_threshold
        and not valuation_blocked
        and latest.get("ema9", 0) < latest.get("ema21", 0)
        and rsi_cond_down
    ):
        adx = latest.get("adx", np.nan)
        # B. 技術確認計數（至少需 required_conf 項，避免弱勢無趨勢漂移）
        confirmations = 0
        if sig.get("supertrend_dir") == -1:
            confirmations += 1
        if latest.get("ema21", 0) < latest.get("ema50", 0):
            confirmations += 1
        if pd.notna(vwap_z) and vwap_z < 0:
            confirmations += 1
        # D. 基本面反向抑制：強股(score≥80)屬逆勢放空，需更多證據且信心扣分
        required_conf = 3 if score_effective >= 80 else 2
        # C. ADX 下限：無真實趨勢不發空
        if pd.notna(adx) and adx >= 20 and confirmations >= required_conf:
            if vwap_overextended and vwap_z < 0:
                sig["tech_reason"] = f"VWAP偏離達{vwap_z:.1f} 個標準差，抑制短線追殺"
            elif flags.get("use_lorentzian_filter", True) and latest.get("lorentzian_pred", 0.0) > 0:
                sig["tech_reason"] = f"羅倫茲機器學習預估偏多 ({latest.get('lorentzian_pred')})，抑制短線做空"
            else:
                short_effective = conf_effective - (10 if score_effective >= 80 else 0)
                if short_effective >= conf_threshold:
                    sig["short"] = -1
                    # 技術強度加成：獎勵 ADX 強且 SuperTrend 順勢放空的標的
                    _ts_bonus = _technical_strength_bonus(df, sig, -1)
                    sig["tech_score"] = _ts_bonus
                    sig["conf_effective"] = round(
                        short_effective + _ts_bonus, 1
                    )
                    pct_note = f", 動態RSI={rsi_pct:.0f}%" if not pd.isna(rsi_pct) else ""
                    st_note = " [SuperTrend空頭]" if sig.get("supertrend_dir") == -1 else ""
                    lorentz_note = f", 羅倫茲預估={latest.get('lorentzian_pred')}" if pd.notna(latest.get('lorentzian_pred')) else ""
                    sig["tech_reason"] = f"EMA9 < EMA21{st_note}, ADX={adx:.1f}, 確認{confirmations}/{required_conf}{pct_note}{lorentz_note}"

    # === [Step H] mid-long alpha 路徑 ===
    # 捕捉 E3/F1 驗證的「EMA9>EMA21 + SuperTrend 多頭軌道」技術面 alpha。
    #   - E3 訊號層：long_L_ema_above 隨持有期增強（H=15 PF 1.541 / H=20 PF 1.767，含成本）
    #   - F1 引擎層：M2_ema_supertrend 為 mid-long 最佳變體（勝率 62.7%、淨損最小）
    # 生產原 mid 閘門（score≥75 + adx>25 + 週線）過度收緊餓死訊號（1,166 筆 vs short 70,899）；
    # 本路徑以較低基本面/信心下限補足「純技術面趨勢多方」alpha 供給。
    # 安全守則：僅在無短線訊號時觸發（純增量，不擾動既有 short 週期多路徑），
    #   不覆寫既有嚴格 mid 訊號，只寫 mid 週期（E3 alpha 窗口為 15-20 日）。
    # [警告] 定案（Step H）：預設關閉。生產組態 CB ON+豁免為 -72,828 有害（見 docs/StepH）。
    #    唯 CB OFF（關全風控）才顯示 +61k，屬關閉全風控的紅利，無法僅靠豁免重現。
    #    預設 False：即使 config 缺鍵也不靜默重啟（B5 dead-flag 教訓）。
    midlong_alpha_on = flags.get("midlong_alpha_enabled", False)
    if (midlong_alpha_on
            and sig["short"] == 0
            and not valuation_blocked
            and sig.get("supertrend_dir") == 1
            and latest.get("ema9", 0) > latest.get("ema21", 0)
            and score_effective >= float(flags.get("midlong_alpha_score_min", 50.0))
            and conf_effective >= float(flags.get("midlong_alpha_conf_floor", 55.0))):
        if sig["mid"] == 0:
            sig["mid"] = 1
            if not sig.get("tech_reason"):
                sig["tech_reason"] = "EMA9>EMA21+SuperTrend (Step H mid-long alpha 路徑)"

    # === 中期訊號 ===
    if score_effective >= 75 and conf_effective >= conf_threshold + 5 and not valuation_blocked:
        weekly_ok_up = (not flags.get("weekly_trend_filter", True)) or weekly_trend in ("up", "neutral")
        weekly_ok_down = (not flags.get("weekly_trend_filter", True)) or weekly_trend in ("down", "neutral")
        if latest["ema21"] > latest["ema50"] and latest["adx"] > 25:
            if weekly_ok_up:
                sig["mid"] = 1
                # 短線訊號理由優先，不覆寫已存在的短線 tech_reason
                if not sig.get("tech_reason"):
                    sig["tech_reason"] = f"EMA21 > EMA50, ADX={latest['adx']:.1f}, 週{weekly_trend}"
            else:
                if not sig.get("tech_reason"):
                    sig["tech_reason"] = f"日線偏多但週{weekly_trend}，降級不出中期訊號"
        elif latest["ema21"] < latest["ema50"] and latest["adx"] > 25:
            if weekly_ok_down:
                sig["mid"] = -1
                if not sig.get("tech_reason"):
                    sig["tech_reason"] = f"EMA21 < EMA50, ADX={latest['adx']:.1f}, 週{weekly_trend}"
            else:
                if not sig.get("tech_reason"):
                    sig["tech_reason"] = f"日線偏空但週{weekly_trend}，降級不出中期訊號"

    # === 長期訊號 ===
    ema50_20ago = df["ema50"].iloc[-21] if len(df) >= 21 and pd.notna(df["ema50"].iloc[-21]) else np.nan
    if score_effective >= 85 and conf_effective >= conf_threshold + 10 and pd.notna(df["ema50"].iloc[-1]) and pd.notna(ema50_20ago):
        ema50_now = df["ema50"].iloc[-1]
        if ema50_now > ema50_20ago:
            sig["long"] = 1
            if not sig.get("tech_reason"):
                sig["tech_reason"] = "EMA50 20日上升趨勢"
        elif ema50_now < ema50_20ago:
            sig["long"] = -1
            if not sig.get("tech_reason"):
                sig["tech_reason"] = "EMA50 20日下降趨勢"

    # === 估值阻擋 + 技術理由 ===
    if valuation_blocked and sig["short"] == 0 and sig["mid"] == 0 and sig["long"] == 0:
        val_basis = "PB" if (val_detail and val_detail.get("basis") == "pb") else "PE"
        pct_key = "pb_pct" if val_basis == "PB" else "pct"
        pct_disp = val_detail.get(pct_key, "?") if val_detail else "?"
        if score >= EXCELLENT_FUND_SCORE_THRESHOLD:
            sig["tech_reason"] = f"基本面優異但估值已透支 ({val_basis} 百分位 {pct_disp}%), 改列觀察"
        else:
            sig["tech_reason"] = f"估值偏高透支 ({val_basis} 百分位 {pct_disp}%), 缺乏安全邊際，改列觀察"

    #  Prog 版本標記
    sig["strategy_version"] = get_version_tag()
    sig["as_of_date"] = as_of_date or pd.Timestamp.now().strftime("%Y-%m-%d")
    sig["mode"] = mode

    return sig


def check_strategy_deactivation_criteria(
    rolling_sharpe: float,
    max_drawdown_pct: float,
    min_sharpe_threshold: float = 0.30,
    max_mdd_threshold: float = 30.0,
) -> Tuple[bool, str]:
    """
    策略自動退場與因子衰退防禦檢驗。
    當滾動一年夏普比率 < 0.30 或最大回撤 > 30% 時，觸發策略暫停發送新訊號。

    Returns:
        (should_deactivate: bool, reason_message: str)
    """
    if max_drawdown_pct > max_mdd_threshold:
        return True, f"最大回撤 ({max_drawdown_pct:.1f}%) 超出安全上限 {max_mdd_threshold}%，自動觸發策略退場保護"

    if rolling_sharpe < min_sharpe_threshold:
        return True, f"滾動夏普比率 ({rolling_sharpe:.2f}) 低於極限門檻 {min_sharpe_threshold}，自動觸發策略退場保護"

    return False, "策略運行健康"