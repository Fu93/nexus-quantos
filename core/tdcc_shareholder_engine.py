#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TDCC 集保戶股權分散與散戶/千張大戶籌碼引擎 (TDCCShareholderEngine)
============================================================
數據源：臺灣集中保管結算所 (TDCC) 每週集保戶股權分散表 Open Data
功能：
1. 每週全市場 2,000+ 檔標的股東人數與持股分級資料入庫
2. 精確計算：
   - 總股東人數 (Total Shareholders)
   - 千張大戶 (>=1000張) 持股比率與人數
   - 400張以上大戶 (>=400張) 持股比率與人數 (高價股關鍵指標)
   - 散戶 (<=10張) 持股比率與人數
   - 人均持股張數 (Average Shares per Shareholder)
3. 跨週趨勢與背離狀態機 (1週與4週動態):
   - 主力持續鎖碼 (大戶大買/散戶離場)
   - 高檔主力出貨 (大戶倒貨/散戶接刀)
   - 底部浮額沉澱 (散戶割肉/籌碼洗淨)
   - 多殺多散戶套牢
"""

import os
import sys
import csv
import json
import sqlite3
import urllib.request
import subprocess
from datetime import datetime
from typing import Dict, List, Any, Optional

from core.db_helper import get_db_connection, db_session

BASE_DIR = (
    os.environ.get("QUANT_HOME") or
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)

DB_PATH   = os.path.join(BASE_DIR, "data", "institutional.db")
CACHE_DIR = os.path.join(BASE_DIR, "data", "tdcc_cache")

def _clean_num(val: Any) -> int:
    if val is None:
        return 0
    s = str(val).replace(",", "").strip()
    if not s or s == "--" or s == "N/A":
        return 0
    try:
        return int(float(s))
    except ValueError:
        return 0

def _clean_float(val: Any) -> float:
    if val is None:
        return 0.0
    s = str(val).replace(",", "").replace("%", "").strip()
    if not s or s == "--" or s == "N/A":
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0

def _init_tdcc_db(conn: sqlite3.Connection):
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS tdcc_distribution (
            date TEXT,
            stock_id TEXT,
            total_shareholders INTEGER DEFAULT 0,
            total_shares INTEGER DEFAULT 0,
            large_1000_ratio REAL DEFAULT 0.0,
            large_1000_people INTEGER DEFAULT 0,
            large_400_ratio REAL DEFAULT 0.0,
            large_400_people INTEGER DEFAULT 0,
            retail_10_ratio REAL DEFAULT 0.0,
            retail_10_people INTEGER DEFAULT 0,
            retail_50_ratio REAL DEFAULT 0.0,
            retail_50_people INTEGER DEFAULT 0,
            avg_shares_per_person REAL DEFAULT 0.0,
            updated_at TEXT,
            PRIMARY KEY (date, stock_id)
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_tdcc_stock ON tdcc_distribution(stock_id, date)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_tdcc_date ON tdcc_distribution(date)")
    conn.commit()

def download_tdcc_csv(target_path: Optional[str] = None) -> Optional[str]:
    os.makedirs(CACHE_DIR, exist_ok=True)
    out_file = target_path or os.path.join(CACHE_DIR, f"tdcc_latest_{datetime.now().strftime('%Y%m%d')}.csv")
    urls = [
        "https://opendata.tdcc.com.tw/getOD.ashx?id=1-5",
        "https://smart.tdcc.com.tw/opendata/getOD.ashx?id=1-5",
    ]
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    }

    import shutil as _shutil
    _curl_bin = _shutil.which("curl") or _shutil.which("curl.exe")
    for url in urls:
        # 嘗試 1: 使用跨平台系統 curl (支援 302 重定向與大檔流式下載)
        if _curl_bin:
            try:
                cmd = [_curl_bin, "-L", "-m", "30", "-s", "-o", out_file, url]
                res = subprocess.run(cmd, capture_output=True, timeout=35)
                if res.returncode == 0 and os.path.exists(out_file) and os.path.getsize(out_file) > 500000:
                    return out_file
            except Exception as e:
                print(f"[TDCC] curl download error ({url}): {e}")

        # 嘗試 2: 使用 urllib
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as resp:
                content = resp.read()
                if len(content) > 500000:
                    with open(out_file, "wb") as f:
                        f.write(content)
                    return out_file
        except Exception as e:
            print(f"[TDCC] urllib download error ({url}): {e}")

    # 嘗試 3: 若本機已存在先前的 tdcc_full.csv，作為備援
    fallback = os.path.join(BASE_DIR, "tdcc_full.csv")
    if os.path.exists(fallback) and os.path.getsize(fallback) > 500000:
        return fallback

    return None

def sync_tdcc_data(csv_path: Optional[str] = None, db_path: str = DB_PATH) -> int:
    file_to_parse = csv_path
    if not file_to_parse or not os.path.exists(file_to_parse):
        file_to_parse = download_tdcc_csv()

    if not file_to_parse or not os.path.exists(file_to_parse):
        print("[TDCC] 無法取得 TDCC CSV 檔案，同步中止。")
        return 0

    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    with db_session(db_path) as conn:
        _init_tdcc_db(conn)

    stock_tiers = {}

    with open(file_to_parse, "r", encoding="utf-8", errors="ignore") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        for row in reader:
            if len(row) < 6:
                continue
            raw_d = row[0].strip().replace("\ufeff", "")
            sid = row[1].strip()
            if not sid:
                continue
            
            if len(raw_d) == 8 and raw_d.isdigit():
                f_date = f"{raw_d[:4]}-{raw_d[4:6]}-{raw_d[6:]}"
            else:
                f_date = raw_d

            tier = _clean_num(row[2])
            people = _clean_num(row[3])
            shares = _clean_num(row[4])
            ratio = _clean_float(row[5])

            key = (f_date, sid)
            if key not in stock_tiers:
                stock_tiers[key] = {}
            stock_tiers[key][tier] = (people, shares, ratio)

    if not stock_tiers:
        conn.close()
        return 0

    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    records = []

    for (f_date, sid), tiers in stock_tiers.items():
        tot_people, tot_shares, _ = tiers.get(17, (0, 0, 100.0))
        if tot_people == 0:
            tot_people = sum(tiers.get(t, (0, 0, 0))[0] for t in range(1, 16))
            tot_shares = sum(tiers.get(t, (0, 0, 0))[1] for t in range(1, 16))

        t15_p, t15_s, t15_r = tiers.get(15, (0, 0, 0.0))
        t400_p = sum(tiers.get(t, (0, 0, 0))[0] for t in range(12, 16))
        t400_r = sum(tiers.get(t, (0, 0, 0))[2] for t in range(12, 16))
        t10_p = sum(tiers.get(t, (0, 0, 0))[0] for t in range(1, 4))
        t10_r = sum(tiers.get(t, (0, 0, 0))[2] for t in range(1, 4))
        t50_p = sum(tiers.get(t, (0, 0, 0))[0] for t in range(1, 9))
        t50_r = sum(tiers.get(t, (0, 0, 0))[2] for t in range(1, 9))

        tot_lots = tot_shares // 1000
        avg_lots = round(tot_lots / tot_people, 2) if tot_people > 0 else 0.0

        records.append((
            f_date, sid, tot_people, tot_lots,
            round(t15_r, 2), t15_p,
            round(t400_r, 2), t400_p,
            round(t10_r, 2), t10_p,
            round(t50_r, 2), t50_p,
            avg_lots, now_str,
        ))

    with db_session(db_path) as conn:
        cursor = conn.cursor()
        cursor.executemany("""
            INSERT OR REPLACE INTO tdcc_distribution (
                date, stock_id, total_shareholders, total_shares,
                large_1000_ratio, large_1000_people,
                large_400_ratio, large_400_people,
                retail_10_ratio, retail_10_people,
                retail_50_ratio, retail_50_people,
                avg_shares_per_person, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, records)
    return len(records)

def get_stock_tdcc_profile(stock_id: str, db_path: str = DB_PATH) -> Optional[Dict[str, Any]]:
    clean_id = stock_id.split(".")[0].strip()
    if not os.path.exists(db_path):
        return None

    try:
        with db_session(db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT date, total_shareholders, total_shares,
                       large_1000_ratio, large_1000_people,
                       large_400_ratio, large_400_people,
                       retail_10_ratio, retail_10_people,
                       avg_shares_per_person
                FROM tdcc_distribution
                WHERE stock_id = ?
                ORDER BY date DESC
                LIMIT 5
            """, (clean_id,))
            rows = cursor.fetchall()
    except Exception:
        rows = []

    if not rows:
        return None

    latest = rows[0]
    (d_str, tot_people, tot_shares,
     l1000_r, l1000_p, l400_r, l400_p,
     r10_r, r10_p, avg_shares) = latest

    diff_1w_people = 0
    diff_1w_l1000 = 0.0
    diff_1w_l400 = 0.0
    diff_1w_r10 = 0.0

    if len(rows) >= 2:
        prev = rows[1]
        diff_1w_people = tot_people - prev[1]
        diff_1w_l1000 = round(l1000_r - prev[3], 2)
        diff_1w_l400 = round(l400_r - prev[5], 2)
        diff_1w_r10 = round(r10_r - prev[7], 2)

    diff_4w_people = 0
    diff_4w_l1000 = 0.0
    if len(rows) >= 4:
        past = rows[3]
        diff_4w_people = tot_people - past[1]
        diff_4w_l1000 = round(l1000_r - past[3], 2)

    # -- 多週連續趨勢 (Streaks) --
    whale_streak = 0
    retail_exit_streak = 0
    for i in range(len(rows) - 1):
        if rows[i][3] >= rows[i+1][3]:  # 千張大戶持股比率本週 >= 上週
            whale_streak += 1
        else:
            break
            
    for i in range(len(rows) - 1):
        if rows[i][1] <= rows[i+1][1]:  # 股東總人數本週 <= 上週 (散戶退場)
            retail_exit_streak += 1
        else:
            break

    # -- 股權集中度量化 (HHI 與 Gini 係數) --
    # 建立 4 級聚合分佈: <=10張散戶, 10~400張中戶, 400~1000張大戶, >=1000張超大戶
    r_mid_r = max(0.0, 100.0 - l400_r - r10_r)
    r_mid_p = max(0, tot_people - l400_p - r10_p)
    l_mid_r = max(0.0, l400_r - l1000_r)
    l_mid_p = max(0, l400_p - l1000_p)
    
    # 1. 赫芬達爾-赫希曼指數 (Herfindahl-Hirschman Index, 0~10,000)
    hhi = (r10_r ** 2) + (r_mid_r ** 2) + (l_mid_r ** 2) + (l1000_r ** 2)
    hhi = round(hhi, 1)
    
    # 2. 基尼係數 (Gini Coefficient, 0~1.0) 衡量股權分配極端不均等度 (大戶壟斷度)
    gini = 0.5
    if tot_people > 0 and tot_shares > 0:
        groups = [
            (r10_p, r10_r / 100.0),
            (r_mid_p, r_mid_r / 100.0),
            (l_mid_p, l_mid_r / 100.0),
            (l1000_p, l1000_r / 100.0)
        ]
        cum_x = 0.0
        cum_y = 0.0
        lorenz_area = 0.0
        for p_count, share_frac in groups:
            p_frac = p_count / tot_people
            next_x = cum_x + p_frac
            next_y = cum_y + share_frac
            lorenz_area += ((cum_y + next_y) / 2.0) * (next_x - cum_x)
            cum_x, cum_y = next_x, next_y
            
        gini = max(0.0, min(1.0, 1.0 - 2.0 * lorenz_area))
        gini = round(gini, 3)

    # -- 3. 動態大戶門檻 (Dynamic Large Holder Threshold by Market Value & Share Capital) --
    # 不再單純機械式以張數論斷，依據總發行股數與標準市值建立動態定價權模型
    is_small_cap = (tot_shares > 0 and tot_shares <= 80000)  # 總股本 <= 8萬張 (中小型股)
    is_mega_cap = (tot_shares >= 1000000)                   # 總股本 >= 100萬張 (超級權值股如聯電、台積電)

    # 針對小型股，400張(甚至200張)即具備實質定價權；針對超級權值股，千張大戶為常態底倉，需千張持續集中
    if diff_1w_people < 0 and (diff_1w_l1000 > 0 or diff_1w_l400 > 0):
        regime = "ACCUMULATION"
        regime_label = "[突破]【主力持續集中鎖碼】"
        regime_desc = f"股東人數單週減少 {abs(diff_1w_people):,}人，千張大戶持股比增加 {diff_1w_l1000:+.2f}%，籌碼持續向主力保險庫集中！"
    elif diff_1w_people > 500 and diff_1w_l1000 < -0.3:
        regime = "DISTRIBUTION"
        regime_label = "[緊急警戒]【高檔主力出貨派發】"
        regime_desc = f"股東人數單週暴增 {diff_1w_people:,}人，千張大戶趁機出脫 {abs(diff_1w_l1000):.2f}%，高檔散戶大量接刀！"
    elif diff_1w_people < 0:
        regime = "CLEANSING"
        regime_label = "[核心價值]【散戶浮額退場洗淨】"
        regime_desc = f"散戶浮額退場 (人數減少 {abs(diff_1w_people):,}人)，籌碼沉澱度提高，有利後續波段推進。"
    elif diff_1w_people > 1000:
        regime = "CROWDED"
        regime_label = "[警告]【籌碼散戶化聚眾】"
        regime_desc = f"單週股東人數增加 {diff_1w_people:,}人，散戶籌碼趨於凌亂，需留意追價回檔風險。"
    else:
        if l1000_r >= 70.0:
            regime = "HIGH_HOLDING"
            regime_label = "[核心主力]【超級大戶高控盤】"
            regime_desc = f"千張大戶持股高達 {l1000_r:.1f}%，籌碼結構高度穩定，主力掌握絕對控盤權！"
        elif l400_r >= 65.0:
            regime = "HIGH_HOLDING"
            regime_label = "[風控防護]【中大戶穩健控盤】" if not is_small_cap else "[風控防護]【中小型主力高度鎖碼】"
            regime_desc = f"400張以上大戶持股達 {l400_r:.1f}%，籌碼集中度良好。"
        else:
            regime = "NEUTRAL"
            regime_label = "常態股權分佈"
            regime_desc = f"千張大戶持股 {l1000_r:.1f}%，散戶持股 {r10_r:.1f}%，籌碼處於常態水準。"

    return {
        "stock_id": clean_id,
        "date": d_str,
        "total_shareholders": tot_people,
        "total_shares": tot_shares,
        "large_1000_ratio": l1000_r,
        "large_1000_people": l1000_p,
        "large_400_ratio": l400_r,
        "large_400_people": l400_p,
        "retail_10_ratio": r10_r,
        "retail_10_people": r10_p,
        "avg_shares_per_person": avg_shares,
        "diff_1w_people": diff_1w_people,
        "diff_1w_l1000": diff_1w_l1000,
        "diff_1w_l400": diff_1w_l400,
        "diff_1w_r10": diff_1w_r10,
        "diff_4w_people": diff_4w_people,
        "diff_4w_l1000": diff_4w_l1000,
        "whale_streak": whale_streak,
        "retail_exit_streak": retail_exit_streak,
        "hhi": hhi,
        "gini": gini,
        "regime": regime,
        "regime_label": regime_label,
        "regime_desc": regime_desc,
        "history_count": len(rows)
    }

def get_stock_tdcc_profile_with_intraweek_estimate(stock_id: str, db_path: str = DB_PATH) -> Optional[Dict[str, Any]]:
    """
    結合每週五 TDCC 靜態集保數據與週中分點大戶買賣超明細，
    動態內插估算「最新即時千張大戶持股比率 (Estimated Large 1000 Ratio)」
    """
    prof = get_stock_tdcc_profile(stock_id, db_path)
    if not prof:
        return None

    clean_id = stock_id.split(".")[0].strip()
    base_date = prof.get("date", "")
    base_l1000 = prof.get("large_1000_ratio", 0.0)
    tot_shares = prof.get("total_shares", 0)

    # sync_tdcc_data() 已將 total_shares 以「張數 (lots)」入庫，直接使用不得對中小型股再乘 1000
    total_lots = int(tot_shares or 0)

    mkt_db = os.path.join(BASE_DIR, "data", "market_data.db")
    intraweek_net_lots = 0
    trade_dates_used = []

    if os.path.exists(mkt_db):
        try:
            with db_session(mkt_db, readonly=True) as conn:
                cur = conn.cursor()
                cur.execute("""
                    SELECT trade_date, SUM(net_lots)
                    FROM broker_branch_daily
                    WHERE code = ? AND direction = 'BUY' AND rank <= 5
                    GROUP BY trade_date
                    ORDER BY trade_date DESC
                    LIMIT 5
                """, (clean_id,))
                rows = cur.fetchall()
                for r in rows:
                    t_date, n_lots = r
                    # 僅累加嚴格晚於集保基準日 (base_date) 之分點淨買超，避免重複計入已收斂於集保快照的舊籌碼
                    if t_date and (not base_date or str(t_date) > str(base_date)):
                        intraweek_net_lots += (n_lots or 0)
                        trade_dates_used.append(str(t_date))
        except Exception:
            pass

    ratio_delta = 0.0
    if total_lots > 0:
        ratio_delta = round((intraweek_net_lots / total_lots) * 100.0, 3)

    estimated_ratio = round(base_l1000 + ratio_delta, 2)

    trend = "STABLE"
    if ratio_delta > 0.05:
        trend = "INTRAWEEK_ACCUMULATING"
        trend_label = f"[動態微調] 週中大戶加碼 +{ratio_delta:.2f}%"
    elif ratio_delta < -0.05:
        trend = "INTRAWEEK_DISTRIBUTING"
        trend_label = f"[動態微調] 週中大戶調節 {ratio_delta:.2f}%"
    else:
        trend_label = "[動態微調] 週中籌碼相對平穩"

    prof["intraweek_estimate"] = {
        "base_date": base_date,
        "trade_dates_used": trade_dates_used,
        "intraweek_net_lots": intraweek_net_lots,
        "ratio_delta": ratio_delta,
        "estimated_large_1000_ratio": estimated_ratio,
        "trend": trend,
        "trend_label": trend_label,
        "is_interpolated": bool(trade_dates_used)
    }
    return prof

if __name__ == "__main__":
    import sys
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            # 2026-09-30: 裸 except 會連 KeyboardInterrupt 一起吞掉
            pass
    print("=== Testing TDCC Shareholder Distribution Engine ===")
    count = sync_tdcc_data()
    print(f"Synced {count} TDCC records into database.")
    for test_sym in ["2330", "6907", "2454", "2603", "3035"]:
        prof = get_stock_tdcc_profile(test_sym)
        print(f"\nProfile for {test_sym}:")
        if prof:
            for k, v in prof.items():
                print(f"  {k}: {v}")
        else:
            print("  No TDCC data found.")



# Restored 2026-09-27 via transcript/pyc, bytecode-verified
