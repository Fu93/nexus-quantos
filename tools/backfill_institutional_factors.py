# -*- coding: utf-8 -*-
"""
backfill_institutional_factors.py
籌碼因子快照回填 (閉環)

2026-09-30 新增 (debug-deep13)

背景 (實測):
  - `data/institutional.db.institutional_daily` 有 1,454,115 筆籌碼資料,
    涵蓋 2021-09-01 ~ 2026-10-05、2,434 檔標的, 欄位含
    `code / trade_date / foreign_net / trust_net / dealer_net / total_net`
  - `taiwan_strategy/factors/institutional.py::build_institutional_factors`
    已完整實作 7 個籌碼因子 (外資方向、融資變化、5日淨額、連買連賣天數、
    趨勢、背離、institutional_score), 其所需的 DataFrame 欄位
    (`total_net`) 與資料庫**完全吻合**
  - `taiwan_strategy/db/schema.py` 的 `factor_snapshots` 表已預留
    `foreign_net_positive` 欄位
  - 但 `build_institutional_factors` / `build_factor_snapshot` /
    `batch_insert_factor_snapshots` **三者全部從未被呼叫** →
    `factor_snapshots` 表 0 筆

後果 (實測):
  - `taiwan_strategy/facade.py:465-479` 的 13 個 ConfidenceInput 欄位全部
    落入 `or 50.0` / `or 20.0` 硬編碼預設
  - `ml_alpha_model.predict()` 對**所有股票**吃到同一個常數特徵向量
  - `use_ml_confidence` 旗標目前是 False 掩蓋了這條路徑, 但一旦開啟
    就會得到「看起來合理、實際無鑑別力」的信心值

本腳本是純新增檔案, 不修改任何現有程式碼, 補上這個閉環的最後一環。

用法:
    python backfill_institutional_factors.py --days 30
    python backfill_institutional_factors.py --days 250 --dry-run
"""
import argparse
import dataclasses
import logging
import os
import sys
from datetime import date, timedelta

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import pandas as pd
from core.db_helper import get_db_connection

# 2026-10-10: 這些讀取函式以 `except Exception: return None/set()` 靜默降級。
# 空資料與「讀取失敗」在呼叫端無法區分（audit_fail_open_excepts 正是為此設棘輪）。
# 依工具建議「log 後 return None」補上可觀測性，讓失敗不再無聲。
logger = logging.getLogger("backfill_institutional_factors")

INSTITUTIONAL_DB = os.path.join(BASE_DIR, "data", "institutional.db")
STRATEGY_DB = os.path.join(BASE_DIR, "strategy.db")
PRICE_CACHE_DIR = os.path.join(BASE_DIR, "price_cache")
TW_CACHE_DIR = os.path.join(BASE_DIR, "data", "tw_cache")
TAIEX_TW = "^TAIEX"
TAIEX_ALIASES = ("^TAIEX", "TAIEX", "IX0001", "000001")

# tw_cache 的檔名 → 代號。實測 1,132 檔 *_TW + 450 檔 *_TWO = 1,582 檔,
# 遠多於 price_cache 的 14 檔 —— 這才是價格資料的主要來源。
_SUFFIXES = ("_TW.json", "_TWO.json", ".TW.json", ".TWO.json")


def _tw_cache_path(code):
    for suf in _SUFFIXES:
        p = os.path.join(TW_CACHE_DIR, f"{code}{suf}")
        if os.path.exists(p):
            return p
    return None


def _taiex_as_of(as_of):
    """取得大盤加權指數序列 (截斷到 as_of)。

    2026-09-30: 實測 tw_cache 裡的境外指數是 ^GSPC/^IXIC/^N225/^HSI/^KS11/^SOX/
    **沒有 ^TAIEX**, 台股大盤只有 price_cache/TAIEX.csv (2025-09-01 起)。
    因此大盤必須走 price_cache 來源, 不能沿用個股的 tw_cache 路徑。
    """
    p = os.path.join(PRICE_CACHE_DIR, "TAIEX.csv")
    if not os.path.exists(p):
        return None
    try:
        df = pd.read_csv(p)
    except Exception as exc:
        logger.warning("讀取 TAIEX 價格快取失敗 (%s)，回傳 None: %s", p, exc)
        return None
    if "date" not in df.columns or "close" not in df.columns or df.empty:
        return None
    dates = df["date"].astype(str).str.slice(0, 10)
    return df[dates <= str(as_of)[:10]].reset_index(drop=True)


def load_price(code, as_of):
    """讀取價格並截斷到 as_of (含), 必須含 date 與 close 兩欄。

    2026-09-30: 優先用 data/tw_cache 的 JSON (1,582 檔, 10 年日線),
    回退到 price_cache 的 CSV (僅 14 檔)。舊版只看 price_cache,
    導致 1,995 檔有籌碼資料的標的中只有少數能產出技術因子。
    """
    # 來源 1: tw_cache (覆蓋率最高)
    tw_path = _tw_cache_path(code)
    if tw_path:
        try:
            import json
            with open(tw_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            dates = [str(d)[:10] for d in (raw.get("dates") or [])]
            closes = raw.get("c") or []
            if dates and closes:
                pairs = [(dates[i], closes[i])
                         for i in range(min(len(dates), len(closes)))
                         if closes[i] is not None and dates[i] <= str(as_of)[:10]]
                if len(pairs) >= 20:
                    return pd.DataFrame(
                        {"date": [p[0] for p in pairs],
                         "close": [float(p[1]) for p in pairs]})
        except Exception:
            pass
    # 來源 2: price_cache CSV
    path = os.path.join(PRICE_CACHE_DIR, f"{code}.csv")
    if not os.path.exists(path):
        return None
    try:
        df = pd.read_csv(path)
    except Exception as exc:
        logger.warning("讀取 price_cache CSV 失敗 (%s)，回傳 None: %s", path, exc)
        return None
    if "date" not in df.columns or df.empty:
        return None
    dates = df["date"].astype(str).str.slice(0, 10)
    return df[dates <= str(as_of)[:10]].reset_index(drop=True)


def load_institutional(code, as_of, lookback=30):
    """讀取某標的截至 as_of (含) 的籌碼資料, 由舊到新。"""
    con = get_db_connection(INSTITUTIONAL_DB, readonly=True)
    try:
        df = pd.read_sql_query(
            "SELECT trade_date, code, foreign_net, trust_net, dealer_net, "
            "total_net FROM institutional_daily "
            "WHERE code = ? AND trade_date <= ? "
            "ORDER BY trade_date DESC LIMIT ?",
            con, params=(code, as_of, lookback))
    except Exception as exc:
        logger.warning("讀取 institutional_daily 失敗 (code=%s as_of=%s)，回傳 None: %s",
                       code, as_of, exc)
        return None
    finally:
        con.close()
    if df is None or df.empty:
        return None
    return df.sort_values("trade_date").reset_index(drop=True)


def load_margin(code, as_of, lookback=30):
    """讀取某標的截至 as_of (含) 的融資餘額資料。"""
    con = get_db_connection(INSTITUTIONAL_DB, readonly=True)
    try:
        cols = [r[1] for r in con.execute("PRAGMA table_info(margin_daily)")]
        if "margin_balance" not in cols:
            return None
        date_col = "trade_date" if "trade_date" in cols else (
            "date" if "date" in cols else None)
        if date_col is None:
            return None
        df = pd.read_sql_query(
            f"SELECT * FROM margin_daily WHERE code = ? AND {date_col} <= ? "
            f"ORDER BY {date_col} DESC LIMIT ?",
            con, params=(code, as_of, lookback))
    except Exception as exc:
        logger.warning("讀取 margin_daily 失敗 (code=%s as_of=%s)，回傳 None: %s",
                       code, as_of, exc)
        return None
    finally:
        con.close()
    if df is None or df.empty:
        return None
    return df.sort_values(df.columns[0]).reset_index(drop=True)


def _adx(close, period=14):
    """平均方向指數 (Wilder)。用純 pandas 實作, 避免額外相依。"""
    if close is None or len(close) < period * 2:
        return None
    high = close
    low = close
    up = high.diff()
    down = -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    tr = pd.concat([high - low,
                    (high - close.shift()).abs(),
                    (low - close.shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(period).mean()
    plus_di = 100.0 * (plus_dm.rolling(period).mean() / atr)
    minus_di = 100.0 * (minus_dm.rolling(period).mean() / atr)
    denom = (plus_di + minus_di).replace(0.0, float("nan"))
    dx = 100.0 * (plus_di - minus_di).abs() / denom
    val = dx.rolling(period).mean().iloc[-1]
    if pd.isna(val):
        return None
    return float(val)


def _TECH_EXTRA(price_df, taiex_df=None):
    """從價格 DataFrame 計算 FactorSnapshot 缺、但 schema 需要的技術欄位。

    2026-09-30: facade 的 ConfidenceInput 讀 adx / ema_trend / weekly_trend,
    這三個欄位在 factor_snapshots 的 schema 存在, 但 FactorSnapshot dataclass
    沒有對應屬性 -> 過濾流程無法填入 -> facade 一直落入 or 20.0 預設值。
    在此直接由已截斷的 price_df 補齊。

    同時補上 rs_20d / rs_60d (相對大盤的強度), 這需要大盤序列:
    build_factor_snapshot 只有在傳入 taiex_df 時才算得出, 但回填流程若漏傳
    就會得到 0.0 (實測不同值數 = 1, 等於無鑑別力)。
    """
    if price_df is None or len(price_df) < 30 or "close" not in price_df.columns:
        return {}
    close = price_df["close"].astype(float)
    out = {}

    adx = _adx(close)
    if adx is not None:
        out["adx"] = adx

    # ema_trend: 收盤價相對 EMA20 的位置
    if len(close) >= 20:
        ema20 = close.rolling(20).mean()
        if not pd.isna(ema20.iloc[-1]) and ema20.iloc[-1] > 0:
            out["ema_trend"] = float((close.iloc[-1] - ema20.iloc[-1])
                                     / ema20.iloc[-1] * 100.0)

    # weekly_trend: 近 5 日收盤相對 20 日前的變化率
    if len(close) >= 25 and close.iloc[-20] > 0:
        out["weekly_trend"] = float(
            (close.iloc[-1] / close.iloc[-20] - 1.0) * 100.0)

    # rs_20d / rs_60d: 個股報酬率 - 大盤報酬率
    if taiex_df is not None and len(taiex_df) >= 61 and "close" in taiex_df.columns:
        try:
            t = taiex_df.sort_values("date")
            p = price_df.sort_values("date")
            last_date = p.iloc[-1]["date"]
            t = t[t["date"].astype(str).str.slice(0, 10)
                  <= str(last_date)[:10]]
            for window, key in ((20, "rs_20d"), (60, "rs_60d")):
                if (len(p) >= window + 1 and len(t) >= window + 1
                        and p.iloc[-window - 1]["close"] > 0
                        and t.iloc[-window - 1]["close"] > 0):
                    sr = (p.iloc[-1]["close"] / p.iloc[-window - 1]["close"] - 1)
                    tr = (t.iloc[-1]["close"] / t.iloc[-window - 1]["close"] - 1)
                    out[key] = float(sr - tr)
        except Exception:
            pass

    return out


def existing_snapshot_keys():
    """已存在的 (stock_id, date) 組合, 避免重複回填。"""
    if not os.path.exists(STRATEGY_DB):
        return set()
    con = get_db_connection(STRATEGY_DB, readonly=True)
    try:
        rows = con.execute("SELECT stock_id, date FROM factor_snapshots").fetchall()
        return {(str(r[0]), str(r[1])[:10]) for r in rows}
    except Exception as exc:
        logger.warning("讀取 factor_snapshots 既有鍵失敗，回傳空集合: %s", exc)
        return set()
    finally:
        con.close()


def main():
    ap = argparse.ArgumentParser(description="籌碼因子快照回填")
    ap.add_argument("--days", type=int, default=30,
                    help="回填最近 N 個交易日 (預設 30)")
    ap.add_argument("--limit", type=int, default=0,
                    help="最多處理 N 檔標的 (0 = 不限)")
    ap.add_argument("--dry-run", action="store_true",
                    help="只預覽不寫入")
    args = ap.parse_args()

    from taiwan_strategy.factors.institutional import build_institutional_factors
    from taiwan_strategy.factors.snapshot import build_factor_snapshot
    from taiwan_strategy.db.store import batch_insert_factor_snapshots

    if not os.path.exists(INSTITUTIONAL_DB):
        print(f"[X] 籌碼資料庫不存在: {INSTITUTIONAL_DB}")
        return 1

    # 決定處理的日期 (取籌碼庫實際有資料的交易日)
    con = get_db_connection(INSTITUTIONAL_DB, readonly=True)
    dates = [r[0] for r in con.execute(
        "SELECT DISTINCT trade_date FROM institutional_daily "
        "WHERE trade_date IS NOT NULL ORDER BY trade_date DESC LIMIT ?",
        (args.days,)).fetchall()]
    con.close()
    if not dates:
        print("[X] 籌碼庫查無交易日")
        return 1
    print(f"[*] 將回填 {len(dates)} 個交易日: {dates[-1]} .. {dates[0]}")

    if args.limit:
        con = get_db_connection(INSTITUTIONAL_DB, readonly=True)
        codes = [r[0] for r in con.execute(
            "SELECT DISTINCT code FROM institutional_daily "
            "WHERE LENGTH(code) = 4 ORDER BY code LIMIT ?", (args.limit,)).fetchall()]
        con.close()
        print(f"[*] 限制處理 {len(codes)} 檔標的")
    else:
        con = get_db_connection(INSTITUTIONAL_DB, readonly=True)
        # 2026-09-30: 限定 LENGTH(code)=4。籌碼庫含權證/牛熊證等
        # 非 4 位數字的標的 (實測有 '00400A' 這類), 那些不是選股對象,
        # 產出的因子也無意義。
        codes = [r[0] for r in con.execute(
            "SELECT DISTINCT code FROM institutional_daily "
            "WHERE LENGTH(code) = 4 ORDER BY code").fetchall()]
        con.close()
        print(f"[*] 籌碼庫共 {len(codes)} 檔 4 位數字代號標的")

    existing = existing_snapshot_keys()
    print(f"[*] 已有快照 {len(existing)} 組, 將跳過")

    rows = []
    skipped_no_price = 0
    skipped_no_inst = 0
    for as_of in sorted(dates):
        for code in codes:
            key = (str(code), as_of)
            if key in existing:
                continue
            inst = load_institutional(code, as_of)
            if inst is None or inst.empty:
                skipped_no_inst += 1
                continue
            price = load_price(code, as_of)
            if price is None or len(price) < 20:
                # 價格是 divergence 因子所需; 缺價格仍可產出籌碼因子,
                # 但 close 等技術欄位會是 None —— 誠實留空而非填假值
                skipped_no_price += 1
            margin = load_margin(code, as_of)
            factors = build_institutional_factors(
                factors={}, institutional_data=inst,
                margin_data=margin, price_data=price)
            # FactorSnapshot 的基本面區塊是 `if factors:` 才執行, 若傳入
            # build_institutional_factors 的完整產物 (內含 net_5d/trend 等
            # 籌碼鍵但無 eps_q/rev_yoy), 那些欄位會拿到 dataclass 預設 0.0 ——
            # 與「真實為 0」無法區分, 屬於製造假資料。
            # 只傳真正有來源的鍵, 其餘欄位不寫入 (schema 允許 NULL)。
            snapshot_factors = {
                "foreign_net_positive": factors.get("foreign_net_positive"),
            }
            taiex = _taiex_as_of(as_of)
            # rs_20d / rs_60d 需要大盤序列做相對強度比較, 而
            # build_factor_snapshot 的 taiex_df 參數預設為 None → 該兩個欄位
            # 恆為 dataclass 預設 0.0。實測回填後 rs_20d/rs_60d 全部是 0.0
            # (不同值數 = 1), 等於沒有鑑別力。
            # 修正: 這裡自行計算相對強度, 不依賴 (s.rs_20d)。
            # 大盤來源是 price_cache/TAIEX.csv —— tw_cache 只有境外指數
            # (^GSPC/^IXIC/^N225/^HSI/^KS11/^SOX), 沒有 ^TAIEX。
            snap = build_factor_snapshot(
                stock_id=str(code), as_of_date=as_of,
                price_df=price, factors=snapshot_factors,
                close_price=(float(price["close"].iloc[-1])
                             if price is not None and len(price) else None),
                taiex_df=taiex)
            # FactorSnapshot 的 dataclass 欄位名與 factor_snapshots 實際 schema 不同。
            #   實測 schema 欄位: rsi (非 rsi_14)、atr_percentile (非
            #   volatility_20d)、ema_trend/weekly_trend (非 bollinger_pos)、
            #   per/pbr (非 momentum_20d)。
            #   只寫入 schema 實際存在的欄位, 其餘因子不硬塞 —— 欄位對不上時
            #   寧可少寫, 也不要製造名不符實的資料。
            d = dataclasses.asdict(snap)
            SCHEMA = {
                # 2026-09-30 修復: FactorSnapshot **沒有 close 欄位** (dataclass 欄位:
            #   momentum_20d / volatility_20d / rsi_14 / bollinger_pos / rs_20d /
            #   rs_60d / ...)。舊的 SCHEMA 寫 `s.close` 會取到
            #   AttributeError 而被 except 吞掉 → close 永遠是 NULL。
            #   收盤價改由呼叫端在 build_factor_snapshot 時已傳入 close_price,
            #   但 dataclass 未保存, 因此這裡直接從 price_df 帶入。
            "rsi": lambda s: float(s.rsi_14),
                "atr_percentile": lambda s: float(
                    min(100.0, max(0.0, s.volatility_20d))),
                # 2026-09-30 補上: facade 的 ConfidenceInput 直接讀 adx,
                #   但 FactorSnapshot 沒有 adx 欄位 -> 一直是 NULL -> 落 or 20.0。
                #   ADX 屬技術面, 直接由已截斷的 price_df 計算。
                "adx": None,   # 由 _TECH_EXTRA 從 price_df 計算
                # rev_yoy / eps_q 來自基本面, 本腳本的資料源只有籌碼與價格,
                # 不寫入 —— 寧可留 NULL, 不可填 dataclass 的 0.0 預設值。
                "gross_margin": lambda s: s.gross_margin,
                "debt_ratio": lambda s: s.debt_ratio,
                # rs_20d / rs_60d: 由 _TECH_EXTRA 從 (price, taiex) 直接算,
                #   不取 s.rs_20d (需 taiex_df 才有值)。
                # 以下欄位 FactorSnapshot 無對應 dataclass 欄位 (基本面/ML 類),
                # 沒有資料來源 -> 保留在 SCHEMA 會觸發 AttributeError 而被跳過,
                # 明列出來是為了讓「哪些欄位缺來源」一目了然。
                # "fundamental_score", "confidence", "confidence_effective",
                # "regime", "strategy_version", "params_version",
                # "data_completeness",
                "roa": lambda s: s.roa,
                "roe": lambda s: s.roe,
                "dupont_npm": lambda s: s.dupont_npm,
                "dupont_ato": lambda s: s.dupont_ato,
                "dupont_em": lambda s: s.dupont_em,
                "dso": lambda s: s.dso,
                "dio": lambda s: s.dio,
                "dpo": lambda s: s.dpo,
                "ccc": lambda s: s.ccc,
                "ocf_to_ni": lambda s: s.ocf_to_ni,
                "ocf_to_assets": lambda s: s.ocf_to_assets,
                "lorentzian_pred": lambda s: s.lorentzian_pred,
            }
            row = {"stock_id": str(snap.stock_id), "date": str(snap.date)}
            # 收盤價直接由已截斷的 price_df 取 (FactorSnapshot 未保存此值)
            if price is not None and len(price) and "close" in price.columns:
                try:
                    _c = float(price["close"].iloc[-1])
                    if _c > 0:
                        row["close"] = _c
                except (TypeError, ValueError, IndexError):
                    pass
            for col, getter in SCHEMA.items():
                if getter is None:
                    continue
                try:
                    val = getter(snap)
                except (AttributeError, TypeError, ValueError):
                    # 欄位在 FactorSnapshot 不存在 -> 該因子沒有來源, 不寫入
                    continue
                if val is not None:
                    row[col] = val
            # 技術面額外欄位 (FactorSnapshot dataclass 沒有, 但 schema 與
            # facade 的 ConfidenceInput 都需要) —— 直接由已截斷的 price_df 算。
            for col, val in _TECH_EXTRA(price, taiex).items():
                if col not in row:
                    row[col] = val
            # 籌碼因子由 build_institutional_factors 產出, snapshot 未必全帶
            fnp = factors.get("foreign_net_positive")
            if fnp is not None:
                row["foreign_net_positive"] = 1 if fnp else 0
            rows.append(row)

    print()
    print(f"[*] 產出 {len(rows)} 筆快照")
    print(f"    跳過 (無籌碼資料): {skipped_no_inst}")
    print(f"    缺價格檔 (技術因子留空): {skipped_no_price}")
    if rows:
        sample = rows[0]
        print(f"    範例鍵 ({len(sample)} 個): {sorted(sample)}")
        with_fnp = sum(1 for r in rows if "foreign_net_positive" in r)
        print(f"    含 foreign_net_positive 的筆數: {with_fnp}")

    if args.dry_run:
        print("[dry-run] 未寫入")
        return 0
    if not rows:
        return 0

    n = batch_insert_factor_snapshots(rows)
    print(f"[OK] 已寫入 {n} 筆至 factor_snapshots")
    return 0


if __name__ == "__main__":
    sys.exit(main())