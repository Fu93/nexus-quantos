# -*- coding: utf-8 -*-
"""
core/regulatory_guardrail.py
TWSE & TPEx Regulatory Guardrail Engine (注意股票與處置股票流動性防護排雷引擎).
"""

import os
import sys
import json
import sqlite3
import urllib.request
import ssl
from datetime import datetime, date
from typing import Dict, List, Optional, Tuple, Any, Union
from core.db_helper import db_session, get_db_connection

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "institutional.db")

KW_20_MIN_1 = chr(20108) + chr(21313) + chr(20998) # 二十分
KW_20_MIN_2 = "20" + chr(20998) # 20分
KW_5_MIN_1 = chr(20116) + chr(20998) # 五分
KW_5_MIN_2 = "5" + chr(20998) # 5分
KW_STAGE_2 = chr(31532) + chr(20108) # 第二 (第二階段處置)

def _init_regulatory_db(conn: sqlite3.Connection):
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS regulatory_status (
            date TEXT NOT NULL,
            stock_id TEXT NOT NULL,
            stock_name TEXT,
            status TEXT NOT NULL,
            disposition_type TEXT,
            period TEXT,
            reason TEXT,
            market TEXT,
            updated_at TEXT,
            PRIMARY KEY (date, stock_id)
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_reg_stock ON regulatory_status(stock_id, date)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_reg_date ON regulatory_status(date)")
    conn.commit()


def fetch_twse_punish_disposition() -> List[Dict[str, Any]]:
    url = 'https://www.twse.com.tw/rwd/zh/announcement/punish?response=json'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
    results = []
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode('utf-8'))

        today_str = datetime.now().strftime('%Y-%m-%d')
        for row in data.get('data', []):
            if len(row) < 9:
                continue
            stock_id = str(row[2]).strip()
            stock_name = str(row[3]).strip()
            measures = str(row[5]).strip()
            period = str(row[6]).strip()
            stage_info = str(row[7]).strip()
            details = str(row[8]).strip()

            disp_type = '5_MIN'
            if KW_20_MIN_1 in details or KW_20_MIN_2 in details or KW_STAGE_2 in stage_info:
                disp_type = '20_MIN'
            elif KW_5_MIN_1 in details or KW_5_MIN_2 in details:
                disp_type = '5_MIN'

            results.append({
                'date': today_str,
                'stock_id': stock_id,
                'stock_name': stock_name,
                'status': 'DISPOSITION',
                'disposition_type': disp_type,
                'period': period,
                'reason': f"{measures} | {details[:100]}",
                'market': 'TWSE'
            })
    except Exception as e:
        print(f"[RegulatoryGuardrail] TWSE punish fetch error: {e}")
    return results


def fetch_twse_notice_warning() -> List[Dict[str, Any]]:
    url = 'https://www.twse.com.tw/rwd/zh/announcement/notice?response=json'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
    results = []
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode('utf-8'))

        today_str = datetime.now().strftime('%Y-%m-%d')
        for row in data.get('data', []):
            if not len(row) >= 3:
                continue
            stock_id = str(row[1]).strip()
            stock_name = str(row[2]).strip()
            reason = str(row[3]).strip() if len(row) > 3 else '注意股票'
            results.append({
                'date': today_str,
                'stock_id': stock_id,
                'stock_name': stock_name,
                'status': 'WARNING',
                'disposition_type': 'WARNING',
                'period': today_str,
                'reason': reason[:100],
                'market': 'TWSE'
            })
    except Exception as e:
        print(f"[RegulatoryGuardrail] TWSE notice fetch error: {e}")
    return results


def fetch_tpex_disposition() -> List[Dict[str, Any]]:
    url = 'https://www.tpex.org.tw/openapi/v1/tpex_trading_warning_note'
    ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
    results = []
    try:
        with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
            data = json.loads(resp.read().decode('utf-8'))

        today_str = datetime.now().strftime('%Y-%m-%d')
        for item in data:
            stock_id = str(item.get('SecuritiesCompanyCode', '')).strip()
            stock_name = str(item.get('CompanyName', '')).strip()
            disp_info = str(item.get('AccumulationSituation', '')).strip()
            period = str(item.get('Period', '')).strip() or today_str

            disp_type = '5_MIN'
            if KW_20_MIN_1 in disp_info or KW_20_MIN_2 in disp_info:
                disp_type = '20_MIN'

            results.append({
                'date': today_str,
                'stock_id': stock_id,
                'stock_name': stock_name,
                'status': 'DISPOSITION',
                'disposition_type': disp_type,
                'period': period,
                'reason': disp_info[:100],
                'market': 'TPEx'
            })
    except Exception as e:
        print(f"[RegulatoryGuardrail] TPEx disposition fetch error: {e}")
    return results


def fetch_tpex_warning() -> List[Dict[str, Any]]:
    url = 'https://www.tpex.org.tw/openapi/v1/tpex_trading_warning_information'
    ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
    results = []
    try:
        with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
            data = json.loads(resp.read().decode('utf-8'))

        today_str = datetime.now().strftime('%Y-%m-%d')
        for item in data:
            stock_id = str(item.get('SecuritiesCompanyCode', '')).strip()
            stock_name = str(item.get('CompanyName', '')).strip()
            info = str(item.get('TradingInformation', '')).strip()
            results.append({
                'date': today_str,
                'stock_id': stock_id,
                'stock_name': stock_name,
                'status': 'WARNING',
                'disposition_type': 'WARNING',
                'period': today_str,
                'reason': info[:100],
                'market': 'TPEx'
            })
    except Exception as e:
        print(f"[RegulatoryGuardrail] TPEx warning fetch error: {e}")
    return results


def sync_regulatory_status(db_path: str = DB_PATH) -> int:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = get_db_connection(db_path)
    _init_regulatory_db(conn)

    twse_punish = fetch_twse_punish_disposition()
    twse_notice = fetch_twse_notice_warning()
    tpex_disp = fetch_tpex_disposition()
    tpex_warn = fetch_tpex_warning()

    records_by_id = {}
    for r in (twse_notice + tpex_warn):
        records_by_id[r['stock_id']] = r
    for r in (twse_punish + tpex_disp):
        records_by_id[r['stock_id']] = r

    cursor = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for sid, r in records_by_id.items():
        cursor.execute("""
            INSERT OR REPLACE INTO regulatory_status (
                date, stock_id, stock_name, status, disposition_type, period, reason, market, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            r['date'], r['stock_id'], r['stock_name'], r['status'], r['disposition_type'],
            r['period'], r['reason'], r['market'], now_str
        ))

    conn.commit()
    conn.close()
    return len(records_by_id)


def parse_regulatory_end_date(period_str: str) -> Optional[Any]:
    """
    解析處置或注意股票公告中的管制期結束日 (支援民國年與西元年轉換)
    """
    if not period_str:
        return None
    s = period_str.strip()
    end_part = None
    for delim in ['～', '~', '至']:
        if delim in s:
            parts = s.split(delim)
            end_part = parts[-1].strip()
            break
    if not end_part:
        if '-' in s:
            parts = s.split('-')
            if len(parts) == 2 and ('/' in parts[0] or len(parts[0]) in (7, 8)):
                end_part = parts[1].strip()
            elif len(parts) >= 4:
                end_part = '-'.join(parts[-3:]).strip()
            else:
                end_part = s
        else:
            end_part = s

    import re
    # 格式 0 (2026-10-11 修復, 深度審計 P1-5): 中文年月日形式，例如
    #   '115年10月05日' 或 '115年10月05日至115年10月20日'。
    #   舊碼僅支援 ASCII 分隔符 → 回傳 None → check_regulatory_risk 跳過到期分支
    #   (該分支要求 end_date 為真)，落到預設的 DISPOSITION/risk_multiplier=0.0/
    #   is_disqualified=True，造成「處置期滿永不解除、個股終身封鎖」。
    #   這是 TWSE 處置公告 period 欄的實際格式，必須優先解析。
    m_cjk = re.search(r'(\d{2,4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日', end_part)
    if m_cjk:
        y, mth, d = int(m_cjk.group(1)), int(m_cjk.group(2)), int(m_cjk.group(3))
        if y < 1900:
            y += 1911
        try:
            from datetime import date
            return date(y, mth, d)
        except ValueError:
            return None

    # 格式 1: 115/10/05 或 2026/10/05 或 2026-10-05 或 115.10.05
    m = re.search(r'(\d{2,4})[/\.\-](\d{1,2})[/\.\-](\d{1,2})', end_part)
    if m:
        y, mth, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y < 1900:
            y += 1911
        try:
            from datetime import date
            return date(y, mth, d)
        except ValueError:
            return None

    # 格式 2: 1151005 (7碼) 或 20261005 (8碼)
    m2 = re.search(r'(\d{7,8})', end_part)
    if m2:
        digits = m2.group(1)
        if len(digits) == 7:
            y, mth, d = int(digits[:3]) + 1911, int(digits[3:5]), int(digits[5:7])
        else:
            y, mth, d = int(digits[:4]), int(digits[4:6]), int(digits[6:8])
        try:
            from datetime import date
            return date(y, mth, d)
        except ValueError:
            return None

    return None


def check_regulatory_risk(
    stock_id: str,
    db_path: str = DB_PATH,
    as_of_date: Optional[Union[str, date, datetime]] = None,
) -> Dict[str, Any]:
    clean_id = stock_id.split(".")[0].strip()
    if not os.path.exists(db_path):
        return {
            'stock_id': clean_id,
            'status': 'DATA_UNAVAILABLE',
            'disposition_type': None,
            'risk_multiplier': 0.0,
            'period': '',
            'reason': 'institutional.db 缺失，法規狀態不可用 (fail-closed)',
            'is_disqualified': True,
        }

    with db_session(db_path, readonly=True) as conn:
        cursor = conn.cursor()

        if as_of_date is not None:
            if isinstance(as_of_date, datetime):
                eval_date = as_of_date.date()
                as_of_str = eval_date.strftime("%Y-%m-%d")
            elif isinstance(as_of_date, date):
                eval_date = as_of_date
                as_of_str = eval_date.strftime("%Y-%m-%d")
            else:
                raw_str = str(as_of_date).strip().replace("/", "-")
                if len(raw_str) == 8 and raw_str.isdigit():
                    as_of_str = f"{raw_str[:4]}-{raw_str[4:6]}-{raw_str[6:]}"
                else:
                    as_of_str = raw_str[:10]
                try:
                    eval_date = datetime.strptime(as_of_str, "%Y-%m-%d").date()
                except (ValueError, TypeError):
                    eval_date = date.today()
                    as_of_str = eval_date.strftime("%Y-%m-%d")

            cursor.execute("""
                SELECT status, disposition_type, period, reason, date
                FROM regulatory_status
                WHERE stock_id = ? AND date <= ?
                ORDER BY date DESC
                LIMIT 1
            """, (clean_id, as_of_str))
        else:
            eval_date = date.today()
            cursor.execute("""
                SELECT status, disposition_type, period, reason, date
                FROM regulatory_status
                WHERE stock_id = ?
                ORDER BY date DESC
                LIMIT 1
            """, (clean_id,))

        row = cursor.fetchone()

    if not row:
        return {
            'stock_id': clean_id,
            'status': 'NORMAL',
            'disposition_type': None,
            'risk_multiplier': 1.0,
            'period': '',
            'reason': '',
            'is_disqualified': False
        }

    status, disp_type, period, reason, rec_date = row
    end_date = parse_regulatory_end_date(period)

    # 檢查是否已過處置/注意結束期，已過期自動解除限制 (以 eval_date PIT 比對)
    if end_date and eval_date > end_date:
        return {
            'stock_id': clean_id,
            'status': 'NORMAL',
            'disposition_type': None,
            'risk_multiplier': 1.0,
            'period': period,
            'reason': f"管制期已於 {end_date.strftime('%Y-%m-%d')} 屆滿解除 (原管制原因: {reason[:60]})",
            'is_disqualified': False,
            'expired': True
        }

    # 注意股票 (WARNING) 若無明確區間且記錄日期已早於評估日，視為過期失效
    if status == 'WARNING' and (not end_date or eval_date > end_date):
        try:
            rec_dt = datetime.strptime(rec_date, "%Y-%m-%d").date()
            if eval_date > rec_dt:
                return {
                    'stock_id': clean_id,
                    'status': 'NORMAL',
                    'disposition_type': None,
                    'risk_multiplier': 1.0,
                    'period': period,
                    'reason': f"注意股票公告僅限當日，已於 {rec_date} 後失效",
                    'is_disqualified': False,
                    'expired': True
                }
        except Exception:
            pass

    if status == 'DISPOSITION':
        return {
            'stock_id': clean_id,
            'status': 'DISPOSITION',
            'disposition_type': disp_type,
            'risk_multiplier': 0.0,
            'period': period,
            'reason': reason,
            'is_disqualified': True
        }
    elif status == 'WARNING':
        return {
            'stock_id': clean_id,
            'status': 'WARNING',
            'disposition_type': disp_type,
            'risk_multiplier': 0.5,
            'period': period,
            'reason': reason,
            'is_disqualified': False
        }

    return {
        'stock_id': clean_id,
        'status': 'NORMAL',
        'disposition_type': None,
        'risk_multiplier': 1.0,
        'period': '',
        'reason': '',
        'is_disqualified': False
    }


if __name__ == '__main__':
    import sys
    if sys.platform == 'win32':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except (AttributeError, ValueError, OSError):
            # 2026-09-30: 裸 except 會連 KeyboardInterrupt 一起吞掉
            pass

    print('=== Testing Regulatory Guardrail Engine ===')
    count = sync_regulatory_status()
    print(f"Synced {count} regulatory items.")
    for test_sym in ('2455', '2221', '2330', '6907'):
        res = check_regulatory_risk(test_sym)
        print(f"Regulatory risk for {test_sym}: {res}")

# Restored 2026-09-27 via transcript/pyc, bytecode-verified
