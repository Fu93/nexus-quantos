# -*- coding: utf-8 -*-
"""
core/valuation_tracker.py
估值準確度追蹤帳本 (Valuation Accuracy Ledger)
================================================================
每次呼叫 fair_value() 時自動記錄估值結果，
並在資料到位後自動結算：股價是否在 T+20/T+60/T+120 內
觸及合理價 ±5%，以及相對大盤的超額報酬。

帳本位置: data/valuation_ledger.json
結算邏輯: 從 data/tw_cache/<code>_<board>.json 取歷史 K 線
"""

import os
import sys
import json
import datetime
import threading
from typing import Dict, Any, List, Optional, Tuple

if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data')
LEDGER_FILE = os.path.join(DATA_DIR, 'valuation_ledger.json')


def _warn(msg: str) -> None:
    """降級/拒收的痕跡（2026-10-03 評價報告 1-4 的同一原則: 不得靜默）。

    刻意延遲 import 並吞掉自身例外 —— 日誌不可用時不得讓估值路徑死掉。
    """
    try:
        from .logger import setup_logger
        setup_logger("valuation_tracker").warning(msg)
    except Exception:
        pass
TW_CACHE_DIR = os.path.join(DATA_DIR, 'tw_cache')


class ValuationTracker:
    """估值結果帳本 — 記錄 fair_value() 的每次輸出，並事後驗證準確度"""

    def __init__(self, ledger_path: str = LEDGER_FILE):
        self.ledger_path = ledger_path
        self.records = self._load()

    def _load(self) -> List[Dict[str, Any]]:
        if not os.path.exists(self.ledger_path):
            return []
        try:
            with open(self.ledger_path, 'r', encoding='utf-8') as f:
                recs = json.load(f)
            if not isinstance(recs, list):
                raise ValueError(f"帳本頂層應為 list，實得 {type(recs).__name__}")
            return recs
        except Exception as e:
            # 2026-10-11 修復(深度審計 / 不得靜默歸零):
            #   舊碼 `except Exception: return []` 讓損毀帳本無聲清空；接著任何 _save()
            #   會把「空清單」覆寫回正式檔 → 歷史紀錄（實測已達 127 筆）永久滅失。
            #   對齊 empirical_tracker._load_ledger 的做法：隔離為 .corrupt 留證 + 明確警告，
            #   絕不以空清單冒充「帳本真的沒有紀錄」。
            try:
                _corrupt = f"{self.ledger_path}.corrupt"
                os.replace(self.ledger_path, _corrupt)
                _warn(f"估值帳本 {self.ledger_path} 損毀({e})，已隔離為 {_corrupt}；"
                      f"本次以空帳本啟動，請先修復或回填該檔再寫入新紀錄。")
            except OSError as oe:
                _warn(f"估值帳本損毀({e})且無法隔離({oe})，本次以空帳本啟動。")
            return []

    def _save(self):
        # 2026-10-11 修復(原子寫 / 不得靜默失敗):
        #   舊碼裸 open('w') + json.dump —— 寫入途中被殺（cron 逾時/斷電）會留下半截 JSON，
        #   下次 _load() 整本歸零；且 `except Exception: pass` 讓寫入失敗完全不見。
        #   改為寫入唯一 tmp 檔後 os.replace 原子替換（同 market_data_sync / risk_control 口徑）。
        tmp = f"{self.ledger_path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            os.makedirs(os.path.dirname(self.ledger_path), exist_ok=True)
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self.records, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.ledger_path)
        except Exception as e:
            _warn(f"估值帳本寫入失敗({e})；本筆紀錄未落地，請檢查磁碟權限或空間。")

    def record(
        self,
        code: str,
        stock_type: str,
        fair: float,
        current_price: float,
        fair_bear: float = None,
        fair_bull: float = None,
        ke: float = None,
        reliable: float = None,
        auto_suggested: bool = False,
        country_risk_prem: float = 0.0,
        clamp_fired: bool = False,
        methods_used: List[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """記錄一次估值結果到帳本（同日同標的自動覆寫，不重複累積）

        2026-10-03（評價報告 2-1）: **空 code 一律拒收並留痕**。
        空 code 的紀錄永遠無法結算 —— `settle_records()` 要靠 code 去
        `_get_kline(code)` 取 T+20/T+60/T+120 收盤價。而且同日去重鍵包含 code，
        所以所有「沒帶 code」的估值會共用同一筆垃圾紀錄，安靜地吸收每一次呼叫、
        並灌大「估值準確度」的分母（實測：正式帳本 127 筆中有 7 筆是這樣來的）。
        呼叫端沒帶 code 是呼叫端的 bug，必須看得見。
        """
        today = datetime.date.today().isoformat()
        # 只接受 str / int 代碼。其餘（None、float 含 nan、list…）一律拒收：
        #   `str(None).strip()` 會得到 "None"、`str(float('nan'))` 得到 "nan"，
        #   兩者都是**非空字串**，會變成另一種永遠無法結算的垃圾鍵
        #   （實測由 tests/test_valuation_ledger_hygiene.py 抓到）。
        if isinstance(code, bool) or not isinstance(code, (str, int)):
            raw = f"{code!r} ({type(code).__name__})"
            sym_key = ""
        else:
            sym_key = str(code).strip()
            raw = f"{sym_key!r}"
            # 純零（'0'/'00'/'0000'）是「缺值被 falsy 預設補成 0」的典型痕跡
            # （例如 `kw.get('code') or 0`），不是任何真實標的。保留 '0050' 這種
            # 前導零的合法代碼，只擋掉數值為 0 的情形。
            if sym_key.isdigit() and int(sym_key) == 0:
                sym_key = ""
        if not sym_key:
            _warn("ValuationTracker.record() 收到無效 code，已拒絕寫入帳本 —— "
                  f"收到 {raw}。空／非字串 code 無法結算，只會污染估值準確度的分母。"
                  "呼叫端請傳入股票代碼（見 core/valuation.py 的 record(...) 呼叫）。")
            return None

        # 同日同標的覆寫
        for existing in self.records:
            if (not existing.get('settled')
                    and existing.get('code') == sym_key
                    and existing.get('date') == today):
                existing.update({
                    'stock_type': stock_type,
                    'fair': round(float(fair), 1),
                    'current_price': round(float(current_price), 2),
                    'fair_bear': round(float(fair_bear), 1) if fair_bear else None,
                    'fair_bull': round(float(fair_bull), 1) if fair_bull else None,
                    'margin_pct': round((fair - current_price) / current_price * 100, 2) if current_price else None,
                    'ke': round(float(ke), 4) if ke else None,
                    'reliable': round(float(reliable), 3) if reliable else None,
                    'auto_suggested': auto_suggested,
                    'country_risk_prem': round(float(country_risk_prem), 4),
                    'clamp_fired': clamp_fired,
                    'methods_used': methods_used or [],
                    'updated_at': datetime.datetime.now().isoformat(timespec='seconds'),
                })
                self._save()
                return existing

        entry = {
            'id': len(self.records) + 1,
            'code': sym_key,
            'date': today,
            'stock_type': stock_type,
            'fair': round(float(fair), 1),
            'current_price': round(float(current_price), 2),
            'fair_bear': round(float(fair_bear), 1) if fair_bear else None,
            'fair_bull': round(float(fair_bull), 1) if fair_bull else None,
            'margin_pct': round((fair - current_price) / current_price * 100, 2) if current_price else None,
            'ke': round(float(ke), 4) if ke else None,
            'reliable': round(float(reliable), 3) if reliable else None,
            'auto_suggested': auto_suggested,
            'country_risk_prem': round(float(country_risk_prem), 4),
            'clamp_fired': clamp_fired,
            'methods_used': methods_used or [],
            'created_at': datetime.datetime.now().isoformat(timespec='seconds'),
            'settled': False,
            # 結算後填充
            't20_price': None, 't60_price': None, 't120_price': None,
            't20_ret': None, 't60_ret': None, 't120_ret': None,
            'reached_fair_t60': None,    # bool: 60日內觸及 fair ± 5%
            'reached_fair_t120': None,   # bool: 120日內觸及 fair ± 5%
            'accuracy_label': None,      # ACCURATE / OVERESTIMATE / UNDERESTIMATE / PENDING
        }
        self.records.append(entry)
        self._save()
        return entry

    def settle_records(self, persist: bool = True) -> Dict[str, Any]:
        """
        對所有未結算且日期 ≥ T+20 的記錄進行結算：
        - 查 data/tw_cache/<code>_TW.json 或 _TWO.json 取 T+20/T+60/T+120 收盤價
        - 計算報酬率與是否觸及合理價 ±5%
        """
        newly_settled = 0
        errors = 0
        today = datetime.date.today()

        for rec in self.records:
            if rec.get('settled'):
                continue

            rec_date = rec.get('date', '')
            try:
                entry_dt = datetime.date.fromisoformat(rec_date)
            except Exception:
                continue

            days_elapsed = (today - entry_dt).days
            if days_elapsed < 20:
                continue  # 未到 T+20，跳過

            code = rec.get('code', '')
            fair = float(rec.get('fair', 0))
            entry_px = float(rec.get('current_price', 0))
            if entry_px <= 0:
                continue

            # 取 K 線歷史
            closes, dates = self._get_kline(code)
            if not closes or not dates:
                errors += 1
                continue

            # 找 entry_date 在 K 線中的位置
            try:
                start_idx = next(i for i, d in enumerate(dates) if d >= rec_date)
            except StopIteration:
                errors += 1
                continue

            def _price_at(offset_days):
                target_idx = start_idx + offset_days
                if target_idx < len(closes):
                    return closes[target_idx]
                return closes[-1]  # 用最後一筆（尚未到期）

            t20_p = _price_at(20)
            t60_p = _price_at(60)
            t120_p = _price_at(120) if days_elapsed >= 120 else None

            # 報酬率
            t20_ret = round((t20_p - entry_px) / entry_px * 100, 2)
            t60_ret = round((t60_p - entry_px) / entry_px * 100, 2)
            t120_ret = round((t120_p - entry_px) / entry_px * 100, 2) if t120_p else None

            # 是否觸及合理價 ±5%（在對應窗口的任一交易日）
            tol = fair * 0.05
            window_60 = closes[start_idx: start_idx + 60]
            window_120 = closes[start_idx: start_idx + 120]
            reached_60 = any(abs(p - fair) <= tol for p in window_60) if window_60 else False
            reached_120 = any(abs(p - fair) <= tol for p in window_120) if window_120 else False

            # 準確度標籤
            if reached_60:
                acc = 'ACCURATE_T60'
            elif reached_120:
                acc = 'ACCURATE_T120'
            elif t120_p and t120_p > fair * 1.10:
                acc = 'UNDERESTIMATE'   # 股價比估值還高 >10%
            elif t120_p and t120_p < fair * 0.85:
                acc = 'OVERESTIMATE'   # 股價比估值低 >15%
            else:
                acc = 'MISS_CONVERGENCE'

            rec.update({
                't20_price': round(t20_p, 2),
                't60_price': round(t60_p, 2),
                't120_price': round(t120_p, 2) if t120_p else None,
                't20_ret': t20_ret,
                't60_ret': t60_ret,
                't120_ret': t120_ret,
                'reached_fair_t60': reached_60,
                'reached_fair_t120': reached_120,
                'accuracy_label': acc,
                'settled': days_elapsed >= 120,  # 120日後才鎖定為完全結算
                'settled_at': today.isoformat() if days_elapsed >= 120 else None,
            })
            if days_elapsed >= 120:
                newly_settled += 1

        if persist and newly_settled > 0:
            self._save()

        return {
            'newly_settled': newly_settled,
            'total_records': len(self.records),
            'errors': errors,
        }

    def _get_kline(self, code: str):
        """從 tw_cache 取收盤價陣列與日期陣列（升序）"""
        for board in ['_TW', '_TWO', '']:
            path = os.path.join(TW_CACHE_DIR, f'{code}{board}.json')
            if os.path.exists(path):
                try:
                    with open(path, 'r', encoding='utf-8') as f:
                        d = json.load(f)
                    closes = [float(x) for x in d.get('c', []) if x is not None and float(x) > 0]
                    dates = d.get('dates', [])
                    if closes and dates and len(closes) == len(dates):
                        return closes, dates
                except Exception:
                    continue
        return [], []

    def accuracy_summary(self) -> Dict[str, Any]:
        """匯總所有已結算記錄的準確度統計"""
        settled = [r for r in self.records if r.get('accuracy_label') and r.get('accuracy_label') != 'PENDING']
        if not settled:
            return {'total_settled': 0, 'message': '尚無已結算記錄'}

        total = len(settled)
        acc_t60 = sum(1 for r in settled if r.get('accuracy_label') == 'ACCURATE_T60')
        acc_t120 = sum(1 for r in settled if r.get('accuracy_label') in ('ACCURATE_T60', 'ACCURATE_T120'))
        overest = sum(1 for r in settled if r.get('accuracy_label') == 'OVERESTIMATE')
        underest = sum(1 for r in settled if r.get('accuracy_label') == 'UNDERESTIMATE')

        by_type: Dict[str, dict] = {}
        for r in settled:
            t = r.get('stock_type', 'unknown')
            if t not in by_type:
                by_type[t] = {'total': 0, 'accurate': 0}
            by_type[t]['total'] += 1
            if r.get('accuracy_label', '').startswith('ACCURATE'):
                by_type[t]['accurate'] += 1

        return {
            'total_settled': total,
            'accurate_t60_pct': round(acc_t60 / total * 100, 1),
            'accurate_t120_pct': round(acc_t120 / total * 100, 1),
            'overestimate_pct': round(overest / total * 100, 1),
            'underestimate_pct': round(underest / total * 100, 1),
            'by_type': {t: {**v, 'hit_rate': round(v['accurate']/v['total']*100, 1)} for t, v in by_type.items()},
        }


# ── 單例快取（避免每次 fair_value() 都重新讀檔）──
_tracker_instance: Optional[ValuationTracker] = None

def get_tracker() -> ValuationTracker:
    global _tracker_instance
    if _tracker_instance is None:
        _tracker_instance = ValuationTracker()
    return _tracker_instance


class PiotroskiFScoreCalculator:
    """台股季度財務指標。比較相鄰兩季，採用長期借款餘額及普通股股本。"""

    @staticmethod
    def available_month(report_date: str) -> str:
        from core.quarterly_quality import filing_month, period
        key = period(report_date)
        if key is None:
            raise ValueError("財報日期必須是季末")
        return filing_month(*key)

    @classmethod
    def calculate_from_statements(
        cls,
        financial_statements: List[Dict[str, Any]],
        balance_sheet: List[Dict[str, Any]],
        cash_flows: List[Dict[str, Any]]
    ) -> List[Tuple[str, int, Dict[str, bool]]]:
        """回傳可用月份、分數與九項明細。現金流量先從累計值還原至單季。"""
        from core.quarterly_quality import from_finmind, metrics
        rows = from_finmind(financial_statements, balance_sheet, cash_flows)
        return [(r.month, r.fscore, r.checks) for r in metrics(rows) if r.checks is not None]

    @classmethod
    def get_fscore_history(cls, code: str, use_cache: bool = True) -> List[Tuple[str, int]]:
        from pipelines.fetch_piotroski import get_fscore
        return get_fscore(code, use_cache, cache_path=os.path.join(DATA_DIR, "piotroski_monthly.json"))

    @classmethod
    def get_latest_fscore(cls, code: str, default: Optional[int] = None) -> Optional[int]:
        """只接受截至台灣今日已到申報期限且屬於當期的資料。"""
        from core.decision_policy import dated_quarter_series
        from core.market_time import market_today
        hist = dated_quarter_series(cls.get_fscore_history(code), market_today().isoformat(), fscore=True)
        return hist[-1][1] if hist else default
