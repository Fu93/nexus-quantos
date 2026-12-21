# -*- coding: utf-8 -*-
"""
core/market_pe_calculator.py
全市場 PE 水位自動計算器 (Market PE Watermark Calculator)
================================================================
為 MARKET_PE_CURRENT 提供自動來源：掃描本地 K 線快取池 (data/tw_cache/*.json)
與官方財報 EPS 庫 (data/eps_monthly.json)，計算全市場滾動中位數 PE，
供 macro_params 的市場水位乘數使用（市場高估收窄估值區間 / 低估放寬）。

計算規則（嚴守「絕不編造、缺失如實標註」）：
- 樣本 = 快取池中同時具備「最新收盤價 > 0」與「最近年度 EPS > 0」的股票。
- PE = 最新收盤價 / 最近年度 EPS（民國年欄位，取最後一筆）。
- 過濾 PE <= 0 或 PE > 300（避免虧損/過度失真個股污染中位數）。
- 回傳中位數 PE 與樣本數；樣本數 < min_samples 時標 not_enough_samples，
  回傳 None（呼叫端應回退錨點，不硬給假值）。

持久化：結果可寫入 data/market_pe.json，macro_params 讀取時
優先序 = 環境變數 MACRO_PE_CURRENT > 本檔案 > 錨點 15.5。
純標準庫實作。

────────────────────────────────────────────────────────────────────────
2026-10-04 還原說明（務必先讀，再信任這個檔案）
────────────────────────────────────────────────────────────────────────
本檔案曾淪為 0-byte 空殼（git baseline 81b0f0d 即如此），且
tools/pyc_backup/ 下僅有 125 bytes 的空模組殼，**無任何可驗證的位元組碼基準**。
因此這是一次「契約反推 + 素材復原」的重建，不是位元組碼驗證的還原。逐項交代：

1. 第 1–100 行（import / 路徑常數 / PE_CLAMP_* / _load_eps_db /
   _load_universe_prices / _load_tw_cache）是**逐字復原**，素材來源：
   scratch/transcript_recovery_v2/market_pe_calculator.json（該模組共 204 行，
   素材只覆蓋前 100 行）。這一段與原始碼等價。

2. 第 101 行以後是**重構**，推導自三份實測事實，而非臆測：
   a. 本檔案的落盤 schema 由 main.py `cmd_refresh_macro` 的讀取程式碼反推，
      必須含 pe_median / sample_count / anchor_pe / price_sources{tw_cache,
      universe_supplement} / saved_at。現場檔 data/market_pe.json（2026-09-25
      產物）印證了同一組欄位與數值型別。
   b. 樣本規則由上方 docstring + _load_eps_db 的回傳型別（{{code: [[期間, eps], ...]}}）
      決定：取 rows[-1]（最後一筆）。實測 data/eps_monthly.json 有 1930/1941 筆的
      最後兩列為 ["115", X] 與 ["2026Q2", X] 且 X 相同，故「取最後一筆」與
      「取民國 115 年度 EPS」在此資料集上等價 —— 這是實測結果，不是假設。
   c. 「主源 tw_cache、精選池補充」的優先序由 _load_tw_cache / _load_universe_prices
      的存在，以及 2026-09-25 落盤檔的 price_sources 欄位反推。

3. 行為上刻意比原始碼更保守的一處：樣本不足時**不覆寫** data/market_pe.json。
   理由是「寧可沿用舊水位，也不要用 not_enough_samples 的結果蓋掉上一份好資料」。
   這是本專案「缺失如實標註、不硬給假值」原則的延伸，不是還原失敗。

若日後取得真實位元組碼基準（tools/verify_pyc_equiv.py 可驗證），請以此節為
待驗證清單逐項比對，並更新本節。核心/source_health.py 的 _recovery_material()
已於同日修正，會把 transcript_recovery_v2 的素材納入報告。
"""

import json
import os
import statistics
from typing import Dict, List, Optional

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(_ROOT, 'data')
TW_CACHE_DIR = os.path.join(DATA_DIR, 'tw_cache')
EPS_DB = os.path.join(DATA_DIR, 'eps_monthly.json')
PE_STATE_FILE = os.path.join(DATA_DIR, 'market_pe.json')
UNIVERSE_JSON = os.path.join(DATA_DIR, 'universe.json')   # core 240 + satellite 60 精選池 (附收盤快照)

# PE 有效性過濾窗（排除虧損股 PE<=0 與異常高 PE>300，兩者皆無中位數代表性）
PE_CLAMP_LO, PE_CLAMP_HI = 0.0, 300.0
MIN_SAMPLES = 30  # 低於此樣本數不給水位，回退錨點

# 錨點單一權威源：直接引用 macro_params.MARKET_PE_ANCHOR（15.5）。
# 2026-10-10 修復(硬編碼清理)：舊版在此以字面值寫死 15.5，理由寫的是
# 「macro_params 讀本模組的落盤產物 → 雙向 import 會造成循環依賴」。此理由不成立：
# macro_params 只 import json/os，從不 import 本模組 —— 它讀的是本模組「寫出的
# 檔案」data/market_pe.json，檔案依賴不是 import 依賴，不存在循環。
# 舊註解又稱由 tests/test_macro_params_dynamic.py 守門，但該檔從未存在
# (實測測試收集與 ls tests/ 皆無此檔)，也就是「防線只存在於註解裡」。
# 現改為真正單源，兩處不可能再漂移；tests/test_tech_debt_guards.py 另有守衛
# 防止有人再把字面值寫回來。
from core.macro_params import MARKET_PE_ANCHOR as ANCHOR_PE


def _load_eps_db(path: str = EPS_DB) -> Dict[str, List[List]]:
    """載入官方財報 EPS 庫: {code: [[民國年, eps], ...]}"""
    if not os.path.exists(path):
        return {}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def _load_universe_prices(path: str = UNIVERSE_JSON) -> Dict[str, float]:
    """讀取精選池收盤快照: {code: close}（universe.json 的 core/satellite 清單組；
    'generated' 為時間戳字串，跳過）。價格 <= 0 的檔略過。"""
    prices: Dict[str, float] = {}
    if not os.path.exists(path):
        return prices
    try:
        with open(path, 'r', encoding='utf-8') as f:
            d = json.load(f)
        for grp in ('core', 'satellite'):
            lst = d.get(grp) or []
            if not isinstance(lst, list):
                continue
            for s in lst:
                if not isinstance(s, dict):
                    continue
                code = str(s.get('code', '')).strip()
                close = s.get('close')
                if code and close is not None and float(close) > 0:
                    prices[code] = float(close)
    except Exception:
        return {}
    return prices


def _load_tw_cache(path: str = TW_CACHE_DIR) -> Dict[str, float]:
    """掃描快取池, 回傳 {code: 最新收盤價}；缺 c 欄位或價格 <= 0 的檔略過"""
    prices: Dict[str, float] = {}
    if not os.path.isdir(path):
        return prices
    for fn in os.listdir(path):
        if not fn.endswith('.json'):
            continue
        code = fn.split('_')[0]
        try:
            with open(os.path.join(path, fn), 'r', encoding='utf-8') as f:
                d = json.load(f)
            closes = d.get('c') or []
            # 取最後一筆有效收盤價 (消毒: 排除 None/0)
            last = None
            for x in reversed(closes):
                if x is not None and float(x) > 0:
                    last = float(x)
                    break
            if last and last > 0:
                prices[code] = last
        except Exception:
            continue
    return prices


def _latest_annual_eps(rows) -> Optional[float]:
    """從 {code: [[期間, eps], ...]} 的單一筆紀錄取最近年度 EPS。

    回 None 的情形（全部視為「沒有可用 EPS」，不得硬給 0）：
      - rows 不是非空 list
      - 最後一列不是 [期間, eps] 的二元結構
      - eps 無法轉為浮點，或 <= 0（虧損股）

    刻意不對期間字串做民國年/西元年換算：實測資料集的最後一列已是「今年累計 EPS」
    （["115", X] 與 ["2026Q2", X] 同值，取最後一筆即為年度累計值）。任何依字串
    排序的推論都會在資料格式改版時靜默選到錯的期間，反而更危險。
    """
    if not isinstance(rows, list) or not rows:
        return None
    last = rows[-1]
    if not isinstance(last, (list, tuple)) or len(last) < 2:
        return None
    try:
        eps = float(last[1])
    except (TypeError, ValueError):
        return None
    return eps if eps > 0 else None


def calculate_market_pe(tw_cache_dir: str = TW_CACHE_DIR,
                        eps_path: str = EPS_DB,
                        universe_path: str = UNIVERSE_JSON,
                        min_samples: int = MIN_SAMPLES) -> Dict:
    """計算全市場中位數 PE。純函式: 不寫檔、不讀環境變數。

    回傳 dict:
      status         "ok" | "not_enough_samples"
      pe_median      float 或 None（樣本不足時為 None，呼叫端應回退錨點）
      sample_count   實際進入中位數計算的樣本數
      price_sources  {"tw_cache": 主源筆數, "universe_supplement": 補充筆數}
      anchor_pe      錨點常數，供落盤檔自帶對照

    價格優先序: tw_cache（主源，最新 K 線）> universe.json（精選池收盤快照，
    可能較舊，僅補充 tw_cache 沒有的代號）。tw_cache 優先是因為精選池快照
    不保證新鮮，而樣本數的多寡直接決定中位數可信度。
    """
    eps_db = _load_eps_db(eps_path)
    cache = _load_tw_cache(tw_cache_dir)
    supplement = {k: v for k, v in _load_universe_prices(universe_path).items()
                  if k not in cache}

    result: Dict = {
        'status': 'not_enough_samples',
        'pe_median': None,
        'sample_count': 0,
        'price_sources': {'tw_cache': len(cache), 'universe_supplement': len(supplement)},
        'anchor_pe': ANCHOR_PE,
    }

    pes: List[float] = []
    for code, rows in eps_db.items():
        if not isinstance(rows, list):
            continue
        eps = _latest_annual_eps(rows)
        if eps is None:
            continue
        price = cache.get(code)
        if price is None:
            price = supplement.get(code)
        if price is None:
            continue
        pe = price / eps
        if not (PE_CLAMP_LO < pe <= PE_CLAMP_HI):
            continue
        pes.append(pe)

    result['sample_count'] = len(pes)
    if len(pes) < min_samples:
        # 樣本不足 → pe_median 留 None。macro_params._as_positive(None) 回 None，
        # 解析序會自動落到錨點，行為正確，不需要額外特判。
        return result
    result['status'] = 'ok'
    result['pe_median'] = round(statistics.median(pes), 2)
    return result


def save_market_pe_state(result: Dict, path: str = PE_STATE_FILE) -> bool:
    """把 calculate_market_pe() 的結果寫入落盤檔。回 True=已寫入。

    樣本不足時**拒絕寫入**，並回 False。理由: 覆寫一份算得好的舊水位，
    代價遠大於沿用它。呼叫端應把 False 如實回報，而不是讓舊資料被清掉。
    """
    if result.get('status') != 'ok' or result.get('pe_median') is None:
        return False
    from datetime import datetime
    payload = {
        'pe_median': result['pe_median'],
        'sample_count': result['sample_count'],
        'anchor_pe': result.get('anchor_pe', ANCHOR_PE),
        'price_sources': result.get('price_sources', {}),
        'saved_at': datetime.now().strftime('%Y-%m-%dT%H:%M:%S'),
    }
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)   # 原子替換: 中途崩潰不會留下半份 JSON
    except OSError:
        return False
    return True


def run_refresh(tw_cache_dir: str = TW_CACHE_DIR,
                eps_path: str = EPS_DB,
                universe_path: str = UNIVERSE_JSON,
                state_path: str = PE_STATE_FILE,
                min_samples: int = MIN_SAMPLES) -> Dict:
    """計算 + 條件式落盤。回傳 {'result': ..., 'saved': bool}。"""
    result = calculate_market_pe(tw_cache_dir, eps_path, universe_path, min_samples)
    saved = save_market_pe_state(result, state_path)
    return {'result': result, 'saved': saved}


def main() -> int:
    """CLI 入口: python -m core.market_pe_calculator"""
    r = run_refresh()
    res = r['result']
    ps = res['price_sources']
    print('=' * 78)
    print('  [全市場 PE 水位] Market PE Watermark')
    print('=' * 78)
    print(f"  樣本數: {res['sample_count']} (主源 tw_cache {ps['tw_cache']} + 精選池補 {ps['universe_supplement']})")
    if res['status'] == 'ok':
        print(f"  中位數 PE: {res['pe_median']}  (錨點 {res['anchor_pe']})")
        print(f"  落盤: {'已寫入 data/market_pe.json' if r['saved'] else '失敗 (見 errno)'}")
    else:
        print(f"  中位數 PE: N/A [{res['status']}] —— 樣本不足 {MIN_SAMPLES} 筆，不給假值")
        print(f"  落盤: 已拒絕寫入（不覆寫既有水位；macro_params 會回退錨點 {res['anchor_pe']}）")
    return 0


if __name__ == '__main__':
    import sys
    if sys.platform == 'win32':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except Exception:
            pass
    sys.exit(main())