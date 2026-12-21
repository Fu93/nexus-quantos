"""
風險控制模組
負責產業集中度控制、相關性控制、風險管理
"""

import json
import logging
import os
import threading

import pandas as pd
import numpy as np
from datetime import datetime

from core.paths import STRATEGY_DB_PATH, TRADE_RECORDS
from core.db_helper import get_db_connection
# 2026-10-12 SSOT: 風控上限自單一事實來源取用, 不再在本檔硬編 0.02 / 0.20。
from core.trading_constants import RISK_PER_TRADE_CAP_PCT, MAX_SINGLE_POSITION_PCT

logger = logging.getLogger(__name__)


def _atomic_write_json(target: os.PathLike | str, payload: dict) -> None:
    """原子寫入 JSON, 失敗時不留半截 tmp 檔。

    2026-09-30 修復(debug-deep12): 交易日曆同步會被排程與手動觸發同時呼叫,
    舊寫法在 json.dump 中途出錯 (磁碟滿、編碼錯誤、KeyboardInterrupt) 時
    會留下截斷的 .tmp 檔。實測 config/ 底下已累積 3 個各 23 bytes 的
    `{ "extra_holidays": ` 殘檔 —— 內容不完整, 無人清理, 且會被
    `glob("*.json")` 之類的掃描誤認為有效設定。

    修正: try/except/finally 確保 tmp 一律清除, 且只在 dump 完整成功後
    才 os.replace 覆蓋正式檔。
    """
    target = os.fspath(target)
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    tmp = f"{target}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    except BaseException:
        # 任何失敗 (含 KeyboardInterrupt / SystemExit) 都不得留下殘檔
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


# 集中度控制參數
CONCENTRATION_BLOCK_RATIO = 0.40  # 單一產業上限 40%
CONCENTRATION_WARN_RATIO = 0.30   # 單一產業警告門檻 30%
CONCENTRATION_BULL_LEADER_RATIO = 0.50  # 多頭領先產業上限 50%


def get_current_industry_exposure_counts(trade_records_file=None):
    """
    計算目前各產業的持倉數量
    
    [Phase 3 Fix]
    從廢棄的 trade_records.csv 轉移到 strategy.db 資料庫讀取，
    確保讀取到真正的未平倉部位。
    
    Returns:
        tuple: (industry_counts_dict, total_open_positions, readable: bool)

    2026-09-30 修復(debug-deep12): 第三個回傳值 readable 用來區分
      「讀得到、真的空倉」 與 「讀不到」。

      原碼對以下所有情況都回 ({}, 0): 檔案不存在、路徑是空字串、
      非 db 非 csv、DB 缺 trade_records 表、SQL 執行失敗、欄位不存在。
      與「帳上真的沒持股」完全無法區分 → 集中度控制會在資料缺漏時
      **靜默失效 (fail-open)**: 分母變成 max(0+1, max_positions),
      所有買進訊號的產業占比都從 1/10 起算, 限額形同不存在。
      風控在資料出問題時必須失效, 而不是放行。
    """
    if trade_records_file is None:
        trade_records_file = STRATEGY_DB_PATH
    import os
    from collections import Counter

    try:
        # 2026-09-30: 呼叫端明確傳入 "" 應視為「沒指定」→ 走預設 DB,
        #   而不是「指定了一個空路徑」→ fail-closed。
        source = os.fspath(trade_records_file or STRATEGY_DB_PATH)
        if not source or not str(source).strip():
            source = os.fspath(STRATEGY_DB_PATH)
        if not source or not str(source).strip():
            return {}, 0, False
        if source.lower().endswith(".db"):
            if not os.path.exists(source):
                return {}, 0, False
            con = get_db_connection(source)
            try:
                tables = {r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                if "trade_records" not in tables:
                    # 表不存在 = 無法判斷, 不是空倉
                    return {}, 0, False
                rows = con.execute(
                    "SELECT industry FROM trade_records "
                    "WHERE exit_date IS NULL OR exit_date = ''"
                ).fetchall()
            finally:
                con.close()
            industries = [str(r[0]).strip() if r[0] else "__UNKNOWN__" for r in rows]
        else:
            if not source.lower().endswith(".csv"):
                # 不认识的格式 → 不猜
                return {}, 0, False
            if not os.path.exists(source):
                return {}, 0, False
            import pandas as pd
            frame = pd.read_csv(source)
            if "industry" not in frame.columns:
                return {}, 0, False
            if "exit_date" in frame.columns:
                frame = frame[frame["exit_date"].isna() | (frame["exit_date"].astype(str).str.strip() == "")]
            industries = [str(value).strip() if pd.notna(value) and str(value).strip() else "__UNKNOWN__"
                          for value in frame["industry"].tolist()]

        industry_counts = dict(Counter(industries))
        total_open = len(industries)

        return industry_counts, total_open, True

    except Exception as e:
        print(f"[WARN] 計算產業持倉失敗: {e}")
        return {}, 0, False


def apply_correlation_control(all_sig, regime, sector_ranks, feature_flags=None,
                              trade_records_file=None, max_positions=10):
    """
    應用產業集中度控制

    Args:
        all_sig: 所有訊號列表 [[sid, name, score, sig_dict, industry], ...]
        regime: 市場環境 ("bull", "sideway", "bear")
        sector_ranks: 產業輪動排名
        feature_flags: 功能開關字典
        trade_records_file: 交易紀錄檔案路徑
        max_positions: 預定持有的最大檔數 (作為集中度占比的分母基準)

    Returns:
        tuple: (passed_signals, blocked_signals)

    2026-09-30 修復(debug-deep12): 分母語意修正。
      舊碼 `projected_ratio = projected_count / projected_total`, 而 projected_total
      只等於「現有未平倉數 + 本輪進場數」。實測 strategy.db 的 trade_records 是空表
      (0 筆) → projected_total=1 → 第一筆訊號 ratio = 1/1 = 100% ≥ 40% 上限
      → **第一檔被擋, 之後每檔都重複同樣的 1/1 → 全數封鎖**。
      也就是說: 這道閘門即使接上, 在沒有真實持倉資料時也會把所有訊號殺光,
      屬 fail-closed 但已損壞 (風控在資料空缺時等同全停)。
      修正: 分母改為「預定持有的最大檔數」, 空倉時第一筆只佔 1/10 = 10%,
      語意正確且不會誤殺。
    """
    if trade_records_file is None:
        trade_records_file = STRATEGY_DB_PATH
    if feature_flags and not feature_flags.get("correlation_control", True):
        return all_sig, []
    
    def _rank_key(item):
        _, _, score, sig, _ = item
        conf_eff = sig.get("conf_effective") or sig.get("conf") or 0
        return (score, conf_eff)
    
    # 按分數和信心排序
    all_sig = sorted(all_sig, key=_rank_key, reverse=True)
    
    # 取得目前產業持倉分布
    industry_counts, total_open, readable = get_current_industry_exposure_counts(trade_records_file)

    # 2026-09-30 修復(debug-deep12): 持倉資料讀不到時必須 fail-closed。
    #   讀不到 → 無法知道現有曝險 → 無法判斷集中度是否超標。
    #   舊碼回 ({}, 0) 與「真的空倉」無法區分 → 集中度檢查靜默失效。
    if not readable:
        logger.error(
            "無法讀取持倉資料 (來源=%s), 集中度控制無法判定曝險 → "
            "全部買進訊號封鎖 (fail-closed)。請檢查 strategy.db 與 trade_records 表。",
            trade_records_file)

    passed, blocked = [], []
    running_counts = dict(industry_counts)
    running_total = total_open

    # 2026-09-30 修復(debug-deep12): 分母改用「預定持有的最大檔數」, 而非「現有持倉+本輪」。
    #   空倉時第一筆只佔 1/max_positions, 不會被誤判成 100% 集中而全數封鎖。
    #   仍以「實際現有持倉」為下限, 確保已超水位時新訊號會被擋。
    _target = max(total_open + 1, int(max_positions or 1))

    for sid, name, score, sig, industry in all_sig:
        # 2026-10-03 修復: 同時相容舊版 short/mid/long 訊號與現代 DecisionCard / SignalResult 結構
        dir_val = str(sig.get("direction", "")).upper()
        act_val = str(sig.get("action", "")).upper()
        is_explicit_short = (
            (sig.get("short", 0) or 0) < 0
            or dir_val in ("SHORT", "SELL")
            or any(kw in act_val for kw in ("SHORT", "SELL", "賣出", "做空", "避險做空"))
        )
        is_buy = not is_explicit_short and (
            (sig.get("short", 0) or 0) > 0
            or (sig.get("mid", 0) or 0) > 0
            or (sig.get("long", 0) or 0) > 0
            or dir_val in ("LONG", "BUY")
            or any(kw in act_val for kw in ("BUY", "買進", "多頭", "回踩進場", "強力買進"))
        )
        if not readable:
            # 讀不到持倉 → 無法證明安全 → 封鎖買進, 放行賣出
            if is_buy:
                blocked.append({
                    "stock_id": sid,
                    "name": name,
                    "industry": industry,
                    "ratio": 1.0,
                    "reason": "持倉資料不可讀, 集中度無法判定 (fail-closed)",
                })
            else:
                passed.append([sid, name, score, sig, industry])
            continue
        if not is_buy:
            passed.append([sid, name, score, sig, industry])
            continue

        # 計算加入此訊號後的產業占比
        projected_count = running_counts.get(industry, 0) + 1
        projected_ratio = projected_count / _target if _target > 0 else 0.0

        # 判斷是否為多頭領先產業
        is_leader = regime == "bull" and sector_ranks.get(industry, {}).get("alpha_60d_pct", 0) >= 80
        block_ratio = CONCENTRATION_BULL_LEADER_RATIO if is_leader else CONCENTRATION_BLOCK_RATIO
        
        # 檢查是否超過上限
        if projected_ratio >= block_ratio:
            blocked.append({
                "stock_id": sid,
                "name": name,
                "industry": industry,
                "ratio": round(projected_ratio, 2),
                # 2026-09-30 補上 reason: 呼叫端若要向使用者解釋
                #   「為何這檔沒進來」, 沒有 reason 就只能空著。
                "reason": (f"{industry}產業預估占比 {projected_ratio*100:.0f}% "
                           f"達封鎖上限 {block_ratio*100:.0f}%"),
            })
            continue
        
        # 檢查是否超過警告門檻
        if projected_ratio >= CONCENTRATION_WARN_RATIO:
            sig["concentration_warning"] = f"[WARN] {industry}產業持倉占比預估達{projected_ratio*100:.0f}%"
        
        # 通過檢查，更新計數器
        running_counts[industry] = projected_count
        running_total = running_total + 1
        passed.append([sid, name, score, sig, industry])
    
    return passed, blocked


def apply_risk_controls(all_sig, regime, sector_ranks, feature_flags=None, trade_records_file=None, max_positions=10):
    """
    應用所有風險控制措施（入口函數）
    
    Args:
        all_sig: 所有訊號列表
        regime: 市場環境
        sector_ranks: 產業輪動排名
        feature_flags: 功能開關字典
        trade_records_file: 交易紀錄檔案路徑
        max_positions: 預定持有的最大檔數
    
    Returns:
        tuple: (passed_signals, blocked_signals)
    """
    if trade_records_file is None:
        trade_records_file = STRATEGY_DB_PATH
    return apply_correlation_control(
        all_sig, 
        regime, 
        sector_ranks, 
        feature_flags, 
        trade_records_file,
        max_positions=max_positions
    )


def check_position_limit(new_positions, current_positions, max_positions=20):
    """
    檢查總持倉數量限制
    
    Args:
        new_positions: 新訊號數量
        current_positions: 目前持倉數量
        max_positions: 最大持倉數量
    
    Returns:
        bool: 是否允許新增持倉
    """
    return (current_positions + new_positions) <= max_positions


def calculate_position_size(
    capital,
    price,
    atr,
    risk_per_trade=RISK_PER_TRADE_CAP_PCT,
    atr_multiplier=2.0,
    risk_multiplier=1.0,
):
    """
    根據 ATR 計算部位大小
    
    Args:
        capital: 總資金
        price: 當前價格
        atr: ATR 值
        risk_per_trade: 每筆交易風險比例 (預設 2%)
        atr_multiplier: ATR 倍數 (預設 2.0)
        risk_multiplier: 組合/市場風險縮減乘數；0 代表禁止新增曝險
    
    Returns:
        int: 建議股數
    """
    if pd.isna(atr) or atr <= 0 or price <= 0:
        return 0
    try:
        multiplier = float(risk_multiplier)
    except (TypeError, ValueError):
        return 0
    if not np.isfinite(multiplier) or multiplier <= 0:
        return 0
    
    risk_amount = capital * risk_per_trade * multiplier
    stop_distance = atr * atr_multiplier
    # 2026-10-12 修復: atr_multiplier <= 0 時舊碼直接 ZeroDivisionError —— 既有守衛
    #   只涵蓋 atr / price / risk_multiplier。比照本函式其他失敗路徑回 0。
    if stop_distance <= 0:
        return 0
    shares = int(risk_amount / stop_distance)
    
    # 確保不超過總資金的 20% (硬風控不變量: 單一部位市值 PositionValue ≤ 20% × Capital)
    # 2026-10-09 deep-audit M3: 舊碼用 30% 超出 20% 上限, 收斂至 20%。
    max_shares = int((capital * MAX_SINGLE_POSITION_PCT) / price)   # 2026-10-12 SSOT: 來源改為 trading_constants
    shares = min(shares, max_shares)
    
    return max(0, shares)
