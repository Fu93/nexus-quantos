# -*- coding: utf-8 -*-
"""
core/margin_chip_engine.py
Institutional Margin & Short Sale (資券籌碼) and Securities Borrowing & Lending (SBL 借券賣出) Engine.
"""
import os
import sys
import json
import sqlite3
import importlib.util
from datetime import datetime, date
from typing import Dict, List, Optional, Tuple, Any
from core.db_helper import get_db_connection

# 專案路徑
_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(_BASE, "data", "institutional.db")

def calculate_margin_liquidation_ladder(
    stock_id: str,
    current_price: float,
    dates: Optional[List[str]] = None,
    closes: Optional[List[float]] = None
) -> Dict[str, Any]:
    """
    計算台股信用交易融資清算階梯與追繳維持率壓力模型 (Margin Liquidation Ladder)
    上市融資成數 60% (0.60)，上櫃融資成數 50% (0.50)。
    """
    is_tpex = False
    clean_id = stock_id.upper().replace(".TWO", "").replace(".TW", "").strip()
    if ".TWO" in stock_id.upper():
        is_tpex = True
    elif ".TW" in stock_id.upper():
        is_tpex = False
    else:
        from core.board_registry import guess_board
        is_tpex = (guess_board(clean_id) == ".TWO")

    loan_ratio = 0.50 if is_tpex else 0.60

    if not closes:
        try:
            from core.data_provider import DataProvider
            kline = DataProvider.get_kline_cached(clean_id)
            if kline and kline.get("c"):
                closes = kline.get("c")
                if not dates:
                    dates = kline.get("dates")
        except Exception:
            pass

    if not closes or len(closes) == 0:
        return {
            'stock_id': clean_id,
            'market_board': 'TPEx' if is_tpex else 'TWSE',
            'loan_ratio': loan_ratio,
            'current_price': current_price,
            'margin_cost': None,
            'loan_per_share': None,
            'mmr_pct': None,
            'price_140_watch': None,
            'trigger_price_130': None,
            'price_120_dump': None,
            'vacuum_zone': (None, None),
            'distance_to_call_pct': None,
            'stress_status': 'DATA_UNAVAILABLE',
            'status_label': '【無歷史K棒資料】',
            'desc': '缺少歷史收盤價，無法估算融資持倉均價成本與維持率。',
            'risk_mult': 1.0,
            'cost_source': 'DATA_UNAVAILABLE'
        }

    # 估計或取得融資持倉均價成本
    margin_cost = float(sum(closes) / len(closes))
    cost_source = "HISTORICAL_KLINE_MA"

    loan_per_share = margin_cost * loan_ratio

    # 計算維持率 MMR %
    if loan_per_share > 0:
        mmr_pct = (current_price / loan_per_share) * 100.0
    else:
        mmr_pct = 166.7

    price_140_watch = loan_per_share * 1.40
    trigger_price_130 = loan_per_share * 1.30
    price_120_dump = loan_per_share * 1.20

    vacuum_bottom = round(price_120_dump * 0.97, 2)
    vacuum_top = round(price_120_dump, 2)

    if current_price > 0:
        distance_to_call_pct = ((current_price - trigger_price_130) / current_price) * 100.0
    else:
        distance_to_call_pct = 0.0

    if mmr_pct >= 166.7:
        stress_status = "MMR_SAFE"
        status_label = "【融資健康獲利】"
        desc = f"融資維持率達 {mmr_pct:.1f}%，融資戶整體處於浮盈狀態，遠離 130% 斷頭線 (緩衝 +{distance_to_call_pct:.1f}%)，無融資斷頭拋售風險。"
        risk_mult = 1.0
    elif mmr_pct >= 150.0:
        stress_status = "MMR_HEALTHY"
        status_label = "【融資微幅浮虧】"
        desc = f"融資維持率 {mmr_pct:.1f}%，融資平均成本 ${margin_cost:.2f}，距 130% 斷頭價 (${trigger_price_130:.2f}) 尚有 +{distance_to_call_pct:.1f}% 緩衝安全空間。"
        risk_mult = 1.0
    elif mmr_pct >= 140.0:
        stress_status = "MMR_WATCH"
        status_label = "【融資浮虧警戒 (逼近140%)】"
        desc = f"融資維持率降至 {mmr_pct:.1f}% (融資均價 ${margin_cost:.2f})，跌破 140% 心理線 (${price_140_watch:.2f})，距 130% 斷頭線僅剩 +{distance_to_call_pct:.1f}% 緩衝空間，散戶開始感受浮虧心理壓力。"
        risk_mult = 0.7
    elif mmr_pct >= 130.0:
        stress_status = "MARGIN_CALL_WARNING"
        status_label = "【逼近130%斷頭追繳】"
        desc = f"融資維持率危急 {mmr_pct:.1f}%！距 130% 券商追繳線僅差 ${trigger_price_130 - current_price:+.2f} ({distance_to_call_pct:+.1f}%)！若再下跌隨時引爆融資斷頭多殺多停損賣壓！"
        risk_mult = 0.5
    else:
        stress_status = "LIQUIDATION_CASCADE"
        status_label = "【跌破130% 融資全面斷頭】"
        desc = f"融資維持率僅剩 {mmr_pct:.1f}%，已實質跌破 130% 法定追繳線 (${trigger_price_130:.2f})，逼近 120% 斷頭出清線 (${price_120_dump:.2f})！券商將發動早盤市價強制斷頭賣壓，嚴禁逆勢摸底承接！斷頭出清真空區為 [${vacuum_bottom}~${vacuum_top}]。"
        risk_mult = 0.0

    return {
        'stock_id': clean_id,
        'market_board': 'TPEx' if is_tpex else 'TWSE',
        'loan_ratio': loan_ratio,
        'current_price': current_price,
        'margin_cost': margin_cost,
        'loan_per_share': loan_per_share,
        'mmr_pct': round(mmr_pct, 1),
        'price_140_watch': price_140_watch,
        'trigger_price_130': trigger_price_130,
        'price_120_dump': price_120_dump,
        'vacuum_zone': (vacuum_bottom, vacuum_top),
        'distance_to_call_pct': round(distance_to_call_pct, 1),
        'stress_status': stress_status,
        'status_label': status_label,
        'desc': desc,
        'risk_mult': risk_mult,
        'cost_source': cost_source
    }

calc_margin_stress_model = calculate_margin_liquidation_ladder


_MARGIN_PROFILE_COLS = (
    "date, margin_balance, margin_diff, short_balance, short_diff, short_margin_ratio, "
    "sbl_balance, sbl_diff, margin_utilization, note, sbl_limit"
)


def _get_stock_margin_profile_source(
    stock_id: str, db_path: str = DB_PATH
) -> Optional[Dict[str, Any]]:
    """原始碼版資券 profile (bytecode 備份遺失時的 fallback)。

    邏輯與 tools/pyc_backup/margin_chip_engine.scratch.pyc 反編譯結果一致:
    取最近 5 筆 margin_daily, 以最新一筆為準, 3 日差分為最近 3 筆加總;
    note 欄位編碼: X=停券, O=停資, !=停券+停資, @/%=分配/標借相關。
    差異: regime_desc 文字不含 emoji (遵守本專案零 emoji 政策)。
    """
    clean_id = str(stock_id).split(".")[0].strip()
    if not os.path.exists(db_path):
        return None
    conn = get_db_connection(db_path)
    try:
        cursor = conn.cursor()
        tbl = cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='margin_daily'"
        ).fetchone()
        if not tbl:
            return None
        cursor.execute(
            f"SELECT {_MARGIN_PROFILE_COLS} FROM margin_daily "
            "WHERE stock_id = ? ORDER BY date DESC LIMIT 5",
            (clean_id,),
        )
        rows = cursor.fetchall()
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
    if not rows:
        return None

    latest = rows[0]
    (date_str, m_bal, m_diff, s_bal, s_diff, ratio,
     sbl_bal, sbl_diff, m_util, note_str) = latest[:10]
    sbl_limit = latest[10] if len(latest) > 10 and latest[10] is not None else 0

    sbl_bal = float(sbl_bal or 0.0)
    sbl_limit = float(sbl_limit or 0.0)
    sbl_diff = float(sbl_diff or 0.0)
    m_bal = float(m_bal or 0.0)
    m_diff = float(m_diff or 0.0)
    s_diff = float(s_diff or 0.0)
    m_util = float(m_util or 0.0)
    ratio = float(ratio or 0.0)

    sbl_util = (
        round(sbl_bal / (sbl_bal + sbl_limit) * 100.0, 1)
        if (sbl_bal + sbl_limit) > 0 else 0.0
    )
    m_diff_3d = sum(float(r[2] or 0.0) for r in rows[:3])
    s_diff_3d = sum(float(r[4] or 0.0) for r in rows[:3])
    sbl_diff_3d = sum(float(r[7] or 0.0) for r in rows[:3])

    note_str = str(note_str or "").strip()
    is_short_suspended = ("X" in note_str) or ("!" in note_str)
    is_margin_suspended = ("O" in note_str) or ("!" in note_str)
    is_allocated = ("@" in note_str) or ("%" in note_str)

    suspension_reason = ""
    if is_short_suspended:
        try:
            # 2026-10-04: 只允許套件相對路徑。裸名 `from corporate_event_calendar
            # import ...` 會踩到 test_no_core_import_cycles 的兩條棘輪
            # (core→非 core 依賴 / 裸名匯入 core 兄弟模組), 且解析目標其實是
            # 根目錄 shim, 路徑相依不可靠。
            from core.corporate_event_calendar import CorporateEventCalendar
            cal_events = CorporateEventCalendar().fetch_events(clean_id)
            for ev in cal_events:
                if -2 <= int(ev.days_diff) <= 12 and ev.event_name in (
                    "除權息", "除息", "除權", "股東會"
                ):
                    suspension_reason = f"因應 {ev.event_date} {ev.event_name}"
                    break
        except Exception:
            pass

    is_short_squeeze = False
    squeeze_intensity = "NONE"
    if not is_short_suspended:
        if ratio >= 40.0:
            is_short_squeeze, squeeze_intensity = True, "HIGH"
        elif ratio >= 25.0:
            is_short_squeeze, squeeze_intensity = True, "MODERATE"
        elif ratio >= 15.0 and s_diff > 0:
            squeeze_intensity = "WATCH"

    retail_overhang = (m_util > 50.0) or (m_diff > 1000 and m_bal > 5000)
    sbl_pressure = (sbl_diff > 500) or (sbl_bal > 10000)

    if is_short_suspended:
        reason_tag = f" ({suspension_reason})" if suspension_reason else ""
        regime_desc = (
            "【法定停券清空期】融券依規強制平倉清空，空方賣壓暫時鈍化"
            f"{reason_tag}，由現貨法人與主力引導籌碼走向。"
        )
    elif m_diff > 0 and s_diff < 0:
        regime_desc = "【資增券減】散戶加碼融資、空方融券回補，籌碼流向散戶，結構偏弱。"
    elif m_diff < 0 and s_diff > 0:
        regime_desc = "【資減券增】散戶融資退場割肉、空單持續加碼，籌碼沉澱且具備強烈軋空動能條件！"
    elif m_diff > 0 and s_diff > 0:
        regime_desc = "【資券雙增】多空激烈對決博弈，成交量能居高不下。"
    elif m_diff < 0 and s_diff < 0:
        regime_desc = "【資券雙減】市場追價意願保守，多空同步退場觀望。"
    else:
        regime_desc = "常態資券籌碼。"

    return {
        "stock_id": clean_id,
        "date": date_str,
        "margin_balance": m_bal,
        "margin_diff": m_diff,
        "margin_diff_3d": m_diff_3d,
        "short_balance": s_bal,
        "short_diff": s_diff,
        "short_diff_3d": s_diff_3d,
        "short_margin_ratio": ratio,
        "margin_utilization": m_util,
        "sbl_balance": sbl_bal,
        "sbl_diff": sbl_diff,
        "sbl_diff_3d": sbl_diff_3d,
        "sbl_limit": sbl_limit,
        "sbl_utilization": sbl_util,
        "is_short_squeeze": is_short_squeeze,
        "squeeze_intensity": squeeze_intensity,
        "retail_overhang": retail_overhang,
        "sbl_pressure": sbl_pressure,
        "note": note_str,
        "is_short_suspended": is_short_suspended,
        "is_margin_suspended": is_margin_suspended,
        "is_allocated": is_allocated,
        "suspension_reason": suspension_reason,
        "regime_desc": regime_desc,
        "history_count": len(rows),
    }


def get_stock_margin_profile(
    stock_id: str, db_path: str = DB_PATH
) -> Optional[Dict[str, Any]]:
    """查詢單一標的資券與借券 profile。100% 純 Python 原始碼實作，零 bytecode 依賴。"""
    return _get_stock_margin_profile_source(stock_id, db_path)


def calc_short_squeeze_model(
    symbol: str,
    current_price: float,
    dates: Optional[List[str]] = None,
    closes: Optional[List[float]] = None,
    volumes: Optional[List[float]] = None,
    db_path: str = DB_PATH,
) -> Optional[Dict[str, Any]]:
    """雙軌軋空動能模型 (SSI / 回補天數)。純 Python 實作，零 bytecode 依賴。"""
    prof = get_stock_margin_profile(symbol, db_path)
    if not prof:
        return None

    short_bal = int(prof.get("short_balance") or 0)
    sbl_bal = int(prof.get("sbl_balance") or 0)
    total_short = short_bal + sbl_bal
    ratio = float(prof.get("short_margin_ratio") or 0.0)

    # 取得近 20 日平均成交量 (張數)
    adv_lots = 1000.0
    if volumes and len(volumes) > 0:
        v_win = [float(v) for v in volumes[-20:] if v and float(v) > 0]
        if v_win:
            adv_lots = max(1.0, (sum(v_win) / len(v_win)) / 1000.0)
    else:
        try:
            from core.data_provider import DataProvider
            clean_sym = symbol.replace('.TW', '').replace('.TWO', '')
            kl = DataProvider.get_kline(clean_sym, days=20)
            if kl and kl.volumes:
                v_win = [float(v) for v in kl.volumes[-20:] if v and float(v) > 0]
                if v_win:
                    adv_lots = max(1.0, (sum(v_win) / len(v_win)) / 1000.0)
        except Exception:
            pass

    days_to_cover = round(total_short / adv_lots, 1)

    # SSI 軋空指數 (Short Squeeze Index, 0~100):
    # 權重: 券資比(40%) + 回補天數(40%) + 價格相對位階(20%)
    c_px = current_price
    p_pos = 50.0
    if closes and len(closes) >= 10:
        c_win = [float(c) for c in closes[-20:] if c and float(c) > 0]
        if c_win and max(c_win) > min(c_win):
            p_pos = ((c_px - min(c_win)) / (max(c_win) - min(c_win))) * 100.0

    ssi_raw = (min(100.0, ratio * 2.0) * 0.40) + (min(100.0, days_to_cover * 10.0) * 0.40) + (p_pos * 0.20)
    ssi = int(max(0.0, min(100.0, round(ssi_raw))))

    if ssi >= 80:
        label = "強烈軋空風暴警戒"
    elif ssi >= 60:
        label = "具備強烈軋空潛能"
    elif ssi >= 40:
        label = "軋空觀察中"
    else:
        label = "空方動能常態"

    return {
        "symbol": symbol,
        "ssi": ssi,
        "days_to_cover": days_to_cover,
        "total_short_lots": total_short,
        "short_balance": short_bal,
        "sbl_balance": sbl_bal,
        "short_margin_ratio": ratio,
        "adv_lots": round(adv_lots, 1),
        "label": label,
    }


def sync_margin_data(db_path: str = DB_PATH) -> int:
    """同步信用交易與借券賣出資料至 institutional.db。純 Python 實作。"""
    try:
        from tools.backfill_macro_and_margin import backfill_margin_recent_dates
        backfill_margin_recent_dates(num_days=5)
        return 0
    except Exception as e:
        return -1


def get_margin_status(code: str) -> Optional[Dict[str, float]]:
    """查詢單一標的的最近資券餘額(debug-deep9 新增, 接 data_provider 的既有消費端)。"""
    clean_code = str(code).upper().replace(".TWO", "").replace(".TW", "").strip()
    try:
        if "get_stock_margin_profile" in globals():
            prof = get_stock_margin_profile(clean_code)
            if prof and prof.get("margin_balance") is not None:
                return {
                    "margin_balance": float(prof.get("margin_balance", 0.0)),
                    "margin_change_5d": float(prof.get("margin_diff_3d", prof.get("margin_diff", 0.0))),
                    "short_balance": float(prof.get("short_balance", 0.0)),
                    "short_change_5d": float(prof.get("short_diff_3d", prof.get("short_diff", 0.0))),
                }
    except Exception:
        pass
    try:
        if not os.path.exists(DB_PATH):
            return None
        con = get_db_connection(DB_PATH)
        try:
            _tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "margin_daily" not in _tbls:
                return None
            row = con.execute(
                "SELECT margin_balance, margin_diff, short_balance, short_diff "
                "FROM margin_daily WHERE stock_id=? ORDER BY date DESC LIMIT 1", (clean_code,)
            ).fetchone()
        finally:
            con.close()
        if not row:
            return None
        return {"margin_balance": float(row[0] or 0.0), "margin_change_5d": float(row[1] or 0.0),
                "short_balance": float(row[2] or 0.0), "short_change_5d": float(row[3] or 0.0)}
    except Exception:
        return None
