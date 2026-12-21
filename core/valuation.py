#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
valuation.py - 台股個股合理價值估算 (經5檔市場共識校準 + 可靠度分級)
================================================================
方法依股票類型自動選擇 (校準偏差數據參照 calibration_anchors.md):
  高成長龍頭 : 前瞻PE (25-35x)       偏差-4%  [OK]可靠
  AI/題材高溢價: 前瞻PE(寬) (35-45x)  傳統法低估-55%, 已用前瞻2年EPS修正 [OK]
  代工→轉型  : PE重估 (15-18x)        偏差-15%修正後 [OK]
  穩定配息   : DDM/殖利率 (PE 23-27x)  偏差-4.3% [OK]
  景氣循環   : Damodaran正常化 (8-10x) 偏差+5-8% 中可靠
  轉虧為盈   : 前瞻PE + PS (20-25x)    較不可靠(信仰成分)

可靠度分級 (2026-08-17 量化規範17:23「深化估值」A項):
  - 每個方法從校準紀錄帶「校準偏差」→ 可靠度權重 = 1/(1+|bias|), 偏差越小權重越高
  - 中樞 = 各方法 fair 依權重加權平均 (取代簡單平均, 不被差方法拖累)
  - 輸出 reliable 可靠度%(多方法時=權重和占比; 單方法=依該方法校準等級)
  純標準庫, 無外部相依 (系統PEP668)
"""
import json, os, sys, math
from typing import Dict, Any, List, Optional, Tuple, Union


class HigginsSGRCalculator:
    """
    Higgins 永續成長率 (Sustainable Growth Rate, SGR) 模型
    =======================================================
    SGR = [加權 ROE × (1 - 股利發放率 d)] / [1 - (加權 ROE × (1 - d))]

    支援 6 大公司型態自適應中樞與邊界：
      'high_growth':  ('eps_cagr', 30, 15, 30, 0.85, 0.85, 1.00)
      'ai_premium':   ('forward',  40, 25, 38, 0.15, 0.70, 0.95)
      'transforming': ('revenue',  15,  8, 12, 0.60, 0.60, 0.95)
      'stable':       ('higgins',  10,  3,  6, 0.30, 0.90, 1.00)
      'cyclical':     ('none',      0,  0,  0, 0.00, 0.60, 1.00)  # 景氣循環採正常化淨利
      'turnaround':   ('assume',   30, 15, 25, 0.00, 0.40, 1.00)
    """
    TYPE_CFG = {
        'high_growth': ('eps_cagr', 30.0, 15.0, 30.0, 0.85, 0.85, 1.00),
        'ai_premium':  ('forward',  40.0, 25.0, 38.0, 0.15, 0.70, 0.95),
        'transforming':('revenue',  15.0,  8.0, 12.0, 0.60, 0.60, 0.95),
        'stable':      ('higgins',  10.0,  3.0,  6.0, 0.30, 0.90, 1.00),
        'cyclical':    ('none',      0.0,  0.0,  0.0, 0.00, 0.60, 1.00),
        'turnaround':  ('assume',   30.0, 15.0, 25.0, 0.00, 0.40, 1.00),
    }

    @staticmethod
    def _to_series(s):
        if s is None:
            return []
        if s and isinstance(s[0], dict):
            return s
        return [{'year': i, 'val': x} for i, x in enumerate(s)]

    @classmethod
    def geo_cagr(cls, series, years: int = 5) -> Optional[float]:
        """5 年幾何年複合成長率，Winsorize 單年同比 [-20%, +60%] 防止極端值暴衝"""
        s = cls._to_series(series)
        vals = [x['val'] for x in s if x.get('val') not in (None, 0)]
        if len(vals) < 2:
            return None
        yoy = []
        for i in range(1, len(vals)):
            if vals[i-1] > 0:
                yoy.append(vals[i] / vals[i-1] - 1.0)
        yoy = [max(-0.20, min(0.60, g)) for g in yoy]
        yoy = yoy[-years:] if len(yoy) > years else yoy
        if not yoy:
            return None
        p = 1.0
        for g in yoy:
            p *= (1.0 + g)
        return p ** (1.0 / len(yoy)) - 1.0

    @staticmethod
    def exp_wmean(seq: List[float], span: float = 3.0) -> Optional[float]:
        """時間加權衰減均值：越新的點權重越高 (指數增長)，反映成長股 ROE 動能"""
        ok = [x for x in (seq or []) if x is not None]
        if not ok:
            return None
        if len(ok) < 3:
            return sum(ok) / len(ok)
        srt = sorted(ok)
        n = len(srt)
        lo = srt[max(0, int(n * 0.15))]
        hi = srt[min(n - 1, int(n * 0.85))]
        clipped = [max(lo, min(hi, x)) for x in ok]
        span = max(1.0, span)
        w = [math.exp(i / span) for i in range(len(clipped))]
        tw = sum(w)
        return sum(c * w_ / tw for c, w_ in zip(clipped, w))

    @staticmethod
    def wmean(seq: List[float]) -> Optional[float]:
        """Winsorize 穩態均值 (去上下 10% 極端值)"""
        ok = sorted(x for x in (seq or []) if x is not None)
        if not ok:
            return None
        if len(ok) < 4:
            return sum(ok) / len(ok)
        lo = ok[int(len(ok) * 0.10)]
        hi = ok[min(len(ok) - 1, int(len(ok) * 0.90) - 1)]
        return sum(max(lo, min(hi, x)) for x in ok) / len(ok)

    @classmethod
    def higgins_sgr(cls, roe_list: List[float], payout_ratio: Optional[float] = None, trend_weight: bool = True) -> Optional[float]:
        """
        計算 Higgins 永續成長率 SGR = 加權 ROE × (1 - Payout)
        """
        vals = [r for r in (roe_list or []) if r is not None]
        if not vals:
            return None
        # 轉換為小數
        dec_vals = [(v / 100.0 if v > 1.0 else v) for v in vals]
        if trend_weight:
            avg_roe = cls.exp_wmean(dec_vals)
        else:
            avg_roe = cls.wmean(dec_vals)
        if avg_roe is None or avg_roe <= 0:
            return None
        b = max(0.0, min(1.0, 1.0 - (payout_ratio if payout_ratio is not None else 0.40)))
        # SGR 公式
        denom = 1.0 - (avg_roe * b)
        if denom <= 0.05:
            denom = 0.05
        sgr = (avg_roe * b) / denom * 100.0
        return round(sgr, 2)

    @classmethod
    def calculate_sgr(
        cls,
        roe_history: Optional[List[Any]] = None,
        payout_ratio: Optional[float] = None,
        eps_history: Optional[List[Any]] = None,
        revenue_history: Optional[List[Any]] = None,
        stock_type: str = 'high_growth'
    ) -> Tuple[float, str, float]:
        """
        推導最適永續成長率。
        回傳: (成長率 %, 採用方法, 可靠度 0.0~1.0)
        """
        st = (stock_type or 'high_growth').lower()
        if 'ai' in st:
            key = 'ai_premium'
        elif 'cyclical' in st or '航運' in st or '景氣' in st:
            key = 'cyclical'
        elif 'stable' in st or '穩定' in st or '電信' in st:
            key = 'stable'
        elif 'transform' in st or '代工' in st:
            key = 'transforming'
        elif 'turnaround' in st or '轉虧' in st:
            key = 'turnaround'
        else:
            key = 'high_growth'

        cfg = cls.TYPE_CFG.get(key, cls.TYPE_CFG['high_growth'])
        method, cap, floor, anchor, w, rel, disc = cfg

        if key == 'cyclical':
            return 0.0, 'normalized', rel

        cagr = cls.geo_cagr(eps_history)
        _trend_w = key in ('high_growth', 'ai_premium', 'transforming', 'turnaround')
        roe_l = [x.get('val') if isinstance(x, dict) else x for x in (roe_history or [])]
        hig = cls.higgins_sgr(roe_l, payout_ratio, trend_weight=_trend_w)

        chosen_g = None
        method_used = method
        if method == 'higgins':
            chosen_g = hig if hig is not None else (cagr * 100.0 if cagr is not None else anchor)
            method_used = 'higgins' if hig is not None else 'anchor'
        elif method in ('eps_cagr', 'forward'):
            sig = []
            if cagr is not None:
                sig.append(cagr * 100.0)
            if hig is not None:
                sig.append(hig)
            if sig:
                chosen_g = sum(sig) / len(sig)
                method_used = 'cagr_higgins_blend'
            else:
                chosen_g = anchor
                method_used = 'anchor'
        else:
            chosen_g = hig if hig is not None else anchor

        if chosen_g is None:
            chosen_g = anchor

        # 封頂與保底
        clamped_g = max(floor, min(cap, chosen_g)) * disc
        return round(clamped_g, 2), method_used, rel


PE_RANGES = {
    'high_growth':    (25, 35),     # 高成長龍頭
    'foundry_leader': (25, 32),     # 全球晶圓代工與先進製程龍頭 (台積電級)
    'ai_premium':     (35, 45),     # AI/ASIC高溢價 (聯發科級)
    'transforming':   (15, 18),     # 代工→AI轉型 (鴻海級)
    'stable':         (23, 27),     # 穩定配息 (電信級)
    'cyclical':       (8, 10),      # 景氣循環 (航運級)
    'turnaround':     (20, 25),     # 轉虧為盈
    'it_service':     (16, 20),     # 資訊軟體與系統整合龍頭 (精誠/敦陽科級)
    'market_median':  (14, 18),     # 一般產業/市場中位數標準 (台股長期中位數 15~16x)
}
AVG_NET_MARGIN = 0.05  # Damodaran正常化淨利率假設(可覆寫)

# ── 方法校準偏差 (權威來源: calibration_anchors.md, 影響可靠度權重) ──
# [警告] 目前數值為「初始假設值」，尚未經 data/valuation_ledger.json 已結算樣本實證；
#    依 calibration_anchors.md「更新程序」以 `python main.py calibrate-valuation` 結算刷新後，
#    人工同步回寫本表與 calibration_anchors.md。
# bias 為正=估值偏高, 負=低估。|bias| 越小越可靠。
METHOD_CALIB = {
    'forward_pe':          -0.04,   # 前瞻PE (龍頭校準-4%)  高可靠
    'forward_pe_foundry':  -0.03,   # 晶圓代工龍頭前瞻PE     高可靠
    'forward_pe_ai':       -0.02,   # AI前瞻PE(前瞻2年EPS修正後) 高可靠
    'rim':                 -0.03,   # 兩階段剩餘收益模型(EBO) 高可靠
    'growth_fade_peg':     -0.04,   # 動態PEG成長衰退模型     高可靠
    'ddm':                 -0.043,  # DDM (校準-4.3%)        高可靠
    'yield':               -0.043,  # 殖利率 (同校準)         高可靠
    'damodaran_normalized': 0.065,  # Damodaran正常化(+5~8%) 中可靠
    'ps':                  -0.15,   # PS法(代工轉型)          中可靠
    'turnaround_fwd':      -0.20,   # 轉虧為盈前瞻PE(信仰大)  低可靠
    'turnaround_ps':       -0.25,   # 轉虧為盈PS              低可靠
}
# 依類型標註「方法可靠度等級」(無多方法時的預設)
TYPE_RELIABLE = {
    'high_growth':    0.9,   # 前瞻PE校準好
    'foundry_leader': 0.92,  # 晶圓代工龍頭先進製程高可靠
    'ai_premium':     0.85,
    'it_service':     0.85,  # 資訊服務系統整合高可靠
    'market_median':  0.80,  # 市場中位數標準高可靠
    'transforming':   0.75,
    'stable':         0.9,   # DDM/殖利率穩定
    'cyclical':       0.6,   # Damodaran正常化需判斷
    'turnaround':     0.4,   # 信仰成分高
}

def get_pe_range(key, pe_override=None):
    """依市場水位乘數調整 PE 區間（市場高估收窄 / 低估放寬，clamp 0.75~1.25）。

    乘數 = MARKET_PE_ANCHOR / MARKET_PE_CURRENT；預設 current=anchor 時乘數=1.0，
    估值行為與原本完全一致（向後相容）。pe_override 顯式給定時不套乘數，
    維持原本「完全取代 PE_RANGES」的語義。
    """
    if pe_override is not None:
        return tuple(pe_override)
    from core.macro_params import get_macro_params
    mult = get_macro_params().get("pe_mult", 1.0)
    lo, hi = PE_RANGES.get(key, (14, 18))
    return (round(lo * mult, 1), round(hi * mult, 1))

def _clip(x, lo, hi): return max(lo, min(hi, x))

def calc_valuation_score(margin_pct):
    """
    連續平滑安全邊際評分函數:
    以 70.0 分為中樞 (現價 == 合理價)
    每折價 1% 加 0.5 分，最高封頂 95.0 分 (Margin >= +50%)
    每溢價 1% 減 0.5 分，最低下限 40.0 分 (Margin <= -60%)
    徹底消除二元開關跳水與階梯突變。
    """
    if margin_pct is None:
        return 60.0
    score = 70.0 + float(margin_pct) * 0.50
    return round(max(40.0, min(95.0, score)), 1)

def classify(stock_type):
    t = (stock_type or '').lower()
    if t in ('foundry_leader', 'foundry', '晶圓代工', '半導體龍頭', '先進製程'):
        return 'foundry_leader'
    if t in ('high_growth','龍頭','成長','high'):
        return 'high_growth'
    if t in ('ai_premium','ai','ai溢價','asics'):
        return 'ai_premium'
    if t in ('transforming','轉型','代工'):
        return 'transforming'
    if t in ('stable','穩定','配息','電信'):
        return 'stable'
    if t in ('cyclical','景氣','航運','循環'):
        return 'cyclical'
    if t in ('turnaround','轉盈','轉虧為盈','衰退復甦'):
        return 'turnaround'
    if t in ('it_service', '資訊服務', '軟體', '系統整合', '資安', 'it', 'si'):
        return 'it_service'
    if t in ('market_median', '一般', '標準', 'median', 'default', '傳產一般', '中位數'):
        return 'market_median'
    return 'market_median'

def forward_eps_proj(eps, growth, years=2):
    """前瞻 EPS 推算: EPS×(1+g)^years (對高成長/AI股, 用當下EPS會低估)
    growth: 成長率% (小數轉換), 年成長最高封頂40%防暴衝複利失真"""
    g = (growth or 0) / 100.0
    if eps is None or eps <= 0:
        return None
    g = min(g, 0.40)
    return eps * (1 + g) ** years

def smooth_lynch_pe(growth, stock_type='market_median', pe_override=None):
    """連續平滑 Sigmoid Lynch PEG 映射:
    PE_raw = 10.0 + 30.0 / (1.0 + math.exp(-0.10 * (g - 18.0)))
    保證 PE 隨成長率 g 單調遞增，完全消除階梯函數的不連續跳躍與倒掛。
    依股票類型約束在合理區間:
      high_growth: 封頂 28 (除非 pe_override)
      market_median: 封頂 18 (嚴禁普通股票獲取 28x PE)
    """
    g = float(growth or 0)
    g_clamped = max(-20.0, min(80.0, g))
    pe_raw = 10.0 + 30.0 / (1.0 + math.exp(-0.10 * (g_clamped - 18.0)))
    
    key = classify(stock_type) or 'market_median'
    if pe_override:
        lo, hi = pe_override
    else:
        lo, hi = get_pe_range(key)
        if key == 'foundry_leader':
            hi = min(hi, 30)
        elif key == 'high_growth':
            hi = min(hi, 28)
        elif key == 'market_median':
            hi = min(hi, 18)
            
    pe = max(lo, min(hi, pe_raw))
    return round(pe, 1)

def forward_pe(eps, growth, stock_type='market_median', pe_override=None):
    """前瞻PE法: 合理價 = 預估EPS × 目標PE
    核心: 連續平滑 Sigmoid Lynch PEG 映射, 封頂在類型範圍
    """
    if eps is None or eps <= 0:
        return None
    key = classify(stock_type) or 'market_median'
    lo, hi = get_pe_range(key, pe_override)
    cap_hi = 30 if key == 'foundry_leader' else (28 if key == 'high_growth' else (18 if key == 'market_median' else hi))
    effective_hi = min(hi, cap_hi)
    
    pe = smooth_lynch_pe(growth, stock_type, pe_override=(lo, effective_hi))
    fair = eps * pe
    calib_key = 'forward_pe_foundry' if key == 'foundry_leader' else ('forward_pe_ai' if key == 'ai_premium' else 'forward_pe')
    return {'type': stock_type, 'method': 'forward_pe', 'calib_key': calib_key,
            'eps': eps, 'growth': growth, 'pe': round(pe, 1),
            'range': (round(eps*lo,1), round(eps*hi,1)), 'fair': round(fair,1)}

def ps_method(revenue, shares, target_ps=0.35, calib_key='ps'):
    """PS法: 合理價 = (目標PS × 營收) / 股本"""
    if not revenue or not shares: return None
    mcap = target_ps * revenue
    return {'method': 'ps', 'calib_key': calib_key, 'ps': target_ps,
            'fair': round(mcap/shares, 1)}

def ddm(dividend, growth, req_return=0.07, pe_override=None):
    """戈登/DDM: 合理價 = D×(1+g)/(r-g)  適合穩定配息股
    自適應支援 growth 為小數 (如 0.03) 或百分比 (如 3.0)，徹底消除量級倒掛誤判。
    """
    if dividend is None or dividend <= 0: return None
    g = (growth / 100.0) if (growth is not None and growth > 1.0) else (growth or 0.0)
    # 戈登模型奇異點防禦: 當 r - g <= 0.005 (0.5%) 時，合理價會逼近無限大導致估值爆炸
    if (req_return - g) <= 0.005: return None
    fair = dividend * (1 + g) / (req_return - g)
    return {'method': 'ddm', 'calib_key': 'ddm', 'dividend': dividend,
            'growth': round(g * 100.0, 2), 'req_return': req_return, 'fair': round(fair, 1)}

def yield_method(dividend, fair_yield=0.038):
    """殖利率法: 合理價 = D / 合理殖利率"""
    if dividend is None or dividend <= 0: return None
    return {'method': 'yield', 'calib_key': 'yield', 'dividend': dividend,
            'fair_yield': fair_yield, 'fair': round(dividend/fair_yield, 1)}

def damodaran_normalized(eps_history, current_bvps, avg_roe, pe_override=None):
    """Damodaran獲利正常化(景氣循環股): 合理價 = 正常化EPS × 中位數PE
    方法B: 正常化EPS = 平均ROE × 目前每股淨值; 方法A: 歷史平均(去極端高峰)"""
    fair = None; detail = {}
    norm_eps = None
    if avg_roe and current_bvps:
        norm_eps_b = avg_roe * current_bvps
        detail['norm_eps_methodB'] = round(norm_eps_b, 2)
        norm_eps = norm_eps_b
    if eps_history:
        norm_eps_a = sum(eps_history)/len(eps_history)
        detail['norm_eps_methodA'] = round(norm_eps_a, 2)
        if norm_eps is None:
            norm_eps = norm_eps_a
    if norm_eps and norm_eps > 0:
        lo, hi = get_pe_range('cyclical', pe_override)
        mid = (lo+hi)/2
        fair = norm_eps * mid
        return {'method': 'damodaran_normalized', 'calib_key': 'damodaran_normalized',
                'norm_eps': round(norm_eps,2), 'pe': mid,
                'range': (round(norm_eps*lo,1), round(norm_eps*hi,1)),
                'fair': round(fair,1), 'detail': detail}
    return None

def residual_income_model(bvps, roe, growth=10.0, ke=0.071, years=3, terminal_g=0.02, payout=0.60):
    """
    兩階段剩餘收益模型 (2-Stage Residual Income Model / Edwards-Bell-Ohlson)
    V0 = BVPS0 + Sum(RI_t / (1+ke)^t) + PV(Terminal RI)
    ke: 股權成本, 台灣市場機構基準 ke = 7.1% (無風險利率 1.6% + ERP 5.5%)
    roe: 預估/當期 ROE (可傳百分比 25.0 或小數 0.25)
    growth: 獲利成長率 (可傳百分比 10.0 或小數 0.10)
    terminal_g: 終值超額收益成長率 (預設 2.0%)
    payout: 股利發放率 (預設 60%)
    """
    if bvps is None or bvps <= 0:
        return None
    if roe is None or roe <= 0:
        return None
        
    roe_dec = roe / 100.0 if roe > 1.0 else float(roe)
    g_dec = (growth / 100.0 if growth > 1.0 else float(growth)) if growth is not None else 0.10
    g_dec = max(-0.20, min(0.30, g_dec))
    
    current_b = float(bvps)
    pv_ri_sum = 0.0
    b_t = current_b
    ri_t = 0.0
    
    # 階段一：預測期 (3 年)
    for t in range(1, years + 1):
        ri_t = b_t * (roe_dec - ke)
        pv_ri_sum += ri_t / ((1.0 + ke) ** t)
        retention = max(0.0, 1.0 - payout)
        b_t = b_t * (1.0 + roe_dec * retention)
        
    # 階段二：終值 (Terminal Value)
    safe_term_g = min(terminal_g, ke - 0.01)
    tv = (ri_t * (1.0 + safe_term_g)) / (ke - safe_term_g)
    pv_tv = tv / ((1.0 + ke) ** years)
    
    fair_v = current_b + pv_ri_sum + pv_tv
    if roe_dec >= ke:
        fair_v = max(current_b, fair_v)
    else:
        fair_v = max(0.5 * current_b, fair_v)
        
    return {
        'method': 'rim',
        'calib_key': 'rim',
        'bvps': round(current_b, 2),
        'roe': round(roe_dec * 100, 1),
        'ke': round(ke * 100, 2),
        'pv_ri': round(pv_ri_sum, 2),
        'pv_tv': round(pv_tv, 2),
        'fair': round(fair_v, 1)
    }

def calc_pe_pb_bands(prices, eps_annual, bvps=None):
    """
    動態本益比/股價淨值比河流圖分佈 (Dynamic PE/PB River Bands)
    計算歷史價格分佈之 Mean, ±1σ, ±2σ 軌道與目前分位數 (Percentile Rank)
    """
    if not prices or len(prices) < 20 or not eps_annual or eps_annual <= 0:
        return None
        
    n = len(prices)
    pe_series = [float(p) / eps_annual for p in prices]
    mean_pe = sum(pe_series) / n
    var_pe = sum((x - mean_pe) ** 2 for x in pe_series) / (n - 1) if n > 1 else 0
    std_pe = math.sqrt(var_pe)
    
    curr_price = float(prices[-1])
    curr_pe = curr_price / eps_annual
    pe_pctile = (sum(1 for x in pe_series if x <= curr_pe) / n) * 100.0
    
    pe_levels = {
        '-2sigma': max(1.0, mean_pe - 2 * std_pe),
        '-1sigma': max(1.0, mean_pe - std_pe),
        'mean': mean_pe,
        '+1sigma': mean_pe + std_pe,
        '+2sigma': mean_pe + 2 * std_pe,
    }
    price_levels = {
        k: round(v * eps_annual, 1) for k, v in pe_levels.items()
    }
    
    res = {
        'current_price': round(curr_price, 1),
        'current_pe': round(curr_pe, 1),
        'pe_percentile': round(pe_pctile, 1),
        'pe_mean': round(mean_pe, 1),
        'pe_std': round(std_pe, 1),
        'pe_bands': {k: round(v, 1) for k, v in pe_levels.items()},
        'price_bands': price_levels,
        # 可靠性旗標: pe_std >= 2.0x 且樣本數 >= 60 才視為有效歷史數據
        # is_reliable=False 時，防偽剪裁不應觸發
        'is_reliable': (std_pe >= 2.0 and n >= 60),
        'data_points': n,
    }
    
    if bvps and bvps > 0:
        pb_series = [float(p) / bvps for p in prices]
        mean_pb = sum(pb_series) / n
        var_pb = sum((x - mean_pb) ** 2 for x in pb_series) / (n - 1) if n > 1 else 0
        std_pb = math.sqrt(var_pb)
        curr_pb = curr_price / bvps
        pb_pctile = (sum(1 for x in pb_series if x <= curr_pb) / n) * 100.0
        pb_levels = {
            '-2sigma': max(0.1, mean_pb - 2 * std_pb),
            '-1sigma': max(0.1, mean_pb - std_pb),
            'mean': mean_pb,
            '+1sigma': mean_pb + std_pb,
            '+2sigma': mean_pb + 2 * std_pb,
        }
        res['current_pb'] = round(curr_pb, 2)
        res['pb_percentile'] = round(pb_pctile, 1)
        res['pb_mean'] = round(mean_pb, 2)
        res['pb_bands'] = {k: round(v, 2) for k, v in pb_levels.items()}
        res['price_pb_bands'] = {k: round(v * bvps, 1) for k, v in pb_levels.items()}
        
    return res

# ── 動態 CAPM 股權成本 (Cost of Equity ke) ──
def calc_capm_cost_of_equity(beta=1.0, market_cap_b=None, rf=None, erp=None):
    """
    動態 CAPM 股權成本估算器 (Dynamic Cost of Equity / ke)
    ke = Rf + Beta * ERP + Size_Premium
    Rf: 無風險利率 (預設取 core.macro_params 錨點 1.6%，可傳入覆寫)
    ERP: 股權風險溢價 (預設取 core.macro_params 錨點 5.5%，可傳入覆寫)
    Beta: 來自 Barra 多因子模型的特異系統風險 Beta
    Size_Premium: 規模風險溢價 (中小型股流動性補償)
    """
    # rf/erp 未給定時，一律由 macro_params 權威單源取得（含時效標註）
    rf_given = rf is not None
    erp_given = erp is not None
    mp = None
    if not rf_given or not erp_given:
        from core.macro_params import get_macro_params
        mp = get_macro_params()
        if not rf_given:
            rf = mp["risk_free_rate"]
        if not erp_given:
            erp = mp["erp"]

    safe_beta = max(0.20, min(2.50, float(beta))) if beta is not None else 1.0
    
    size_prem = 0.0
    if market_cap_b is not None and market_cap_b > 0:
        if market_cap_b < 300:
            size_prem = 0.008  # 小型股 +0.8%
        elif market_cap_b < 1000:
            size_prem = 0.004  # 中型股 +0.4%
            
    ke_raw = rf + safe_beta * erp + size_prem
    ke_clamped = max(0.045, min(0.140, ke_raw))
    res = {
        "ke": round(ke_clamped, 4),
        "ke_pct": round(ke_clamped * 100, 2),
        "beta": round(safe_beta, 2),
        "rf_pct": round(rf * 100, 2),
        "erp_pct": round(erp * 100, 2),
        "size_prem_pct": round(size_prem * 100, 2)
    }
    # 時效標註：任一參數來自預設 → 標 macro_params 基準日；兩者皆由呼叫方給定 → None
    if mp is not None:
        res["params_updated"] = mp.get("last_updated")
        # AUDIT A-21: 讓報告能標明「仍使用靜態錨點」而不只是印出 Rf 數值。
        res["params_static_anchor"] = bool(mp.get("is_static_anchor"))
    else:
        res["params_updated"] = None
        res["params_static_anchor"] = False
    # rf 來源：由呼叫方給定標 caller，否則標 macro_params 基準日
    if rf_given:
        res["rf_source"] = "caller"
    else:
        res["rf_source"] = "macro_params({})".format(mp.get("last_updated"))
    return res

# ── 杜邦五因子獲利質量調節器 ──
def calc_dupont_quality_adjustment(operating_margin=None, asset_turnover=None, leverage=None, f_score=None):
    """
    杜邦五因子獲利質量調節器 (5-Stage DuPont Quality Scoring)
    區分「本業高毛利真護城河 (Core Operating Driven)」vs「虛假借債高槓桿 (Leverage Driven)」
    """
    q_mult = 1.0
    notes = []
    
    # 1. 本業營利率驅動 (真護城河)
    if operating_margin is not None:
        om = float(operating_margin)
        if om >= 25.0:
            q_mult += 0.08
            notes.append(f"營業利益率優異 ({om:.1f}%) 具實質定價護城河 (+8%)")
        elif om >= 15.0:
            q_mult += 0.04
            notes.append(f"營業利益率良好 ({om:.1f}%) (+4%)")
        elif om < 5.0 and om > 0:
            q_mult -= 0.05
            notes.append(f"營業利益率微薄 ({om:.1f}%) 轉嫁能力弱 (-5%)")
            
    # 2. 財務槓桿風險 (資產/淨值)
    if leverage is not None:
        lev = float(leverage)
        if lev > 4.0:
            q_mult -= 0.12
            notes.append(f"財務槓桿過高 ({lev:.1f}x) 承擔脆弱債務風險 (-12%)")
        elif lev > 2.8:
            q_mult -= 0.05
            notes.append(f"財務槓桿偏高 ({lev:.1f}x) (-5%)")
            
    # 3. F-Score 基本面體質
    if f_score is not None:
        fs = int(f_score)
        if fs >= 8:
            q_mult += 0.05
            notes.append(f"Piotroski F-Score 高達 {fs}/9 基本面極為健康 (+5%)")
        elif fs <= 3:
            q_mult -= 0.08
            notes.append(f"Piotroski F-Score 僅 {fs}/9 獲利結構脆弱 (-8%)")
            
    q_final = max(0.80, min(1.25, round(q_mult, 2)))
    return {
        "quality_multiplier": q_final,
        "notes": notes,
        "is_core_driven": (operating_margin is not None and float(operating_margin) >= 15.0),
        "leverage_warning": (leverage is not None and float(leverage) > 3.0)
    }

# ── 彼得·林區動態成長衰退 PEG 模型 ──
def calc_growth_fade_peg(eps, growth, f_score=None, gross_margin=None, peg_target=1.15, stock_type='market_median', pe_override=None):
    """
    彼得·林區動態成長衰退 PEG 模型 (Growth Fade PEG Model)
    避免高成長股線性外推吹出荒謬本益比，導入幾何衰減率 (Fade Rate)
    """
    if eps is None or eps <= 0:
        return None
    if growth is None or growth <= 0:
        return None
    g_raw = float(growth)

    # 成長衰退計算 (兩段幾何收斂)
    # 第一段 (g > 20%)：向長期均衡 12% 幾何收斂 (衰減 35%)
    # 第二段 (g > 50%)：額外向 30% 基準再收斂一次，反映超高成長難以持續
    if g_raw > 50.0:
        g_stage1 = g_raw * 0.65 + 12.0 * 0.35         # 第一段衰減
        g_fade = g_stage1 * 0.75 + 30.0 * 0.25         # 第二段衰減 (拉向 30% 基準)
    elif g_raw > 20.0:
        g_fade = g_raw * 0.65 + 12.0 * 0.35
    else:
        g_fade = g_raw
    g_fade = max(5.0, min(55.0, g_fade))  # 上限從 40 → 55，給 ai_premium 留空間

    # 護城河乘數
    m_moat = 1.0
    if f_score is not None and f_score >= 7:
        m_moat += 0.08
    if gross_margin is not None:
        gm = float(gross_margin)
        if gm >= 40.0:
            m_moat += 0.08
        elif gm < 15.0:
            m_moat -= 0.08

    key = classify(stock_type) or 'market_median'
    lo, hi = get_pe_range(key, pe_override)
    # 各類型行業地板 PE 與天花板設定:
    #   ai_premium:    地板 22x / 天花板 60x (AI 高溢價不可被 PEG 殺破市場共識)
    #   foundry_leader/high_growth: 地板 22x / 天花板 42x
    #   其他:           地板 9x  / 天花板 42x
    if key == 'ai_premium':
        pe_floor = min(lo, 22.0)
        pe_ceiling = 60.0
    elif key in ('foundry_leader', 'high_growth'):
        pe_floor = min(lo, 22.0)
        pe_ceiling = 42.0
    else:
        pe_floor = 9.0
        pe_ceiling = 42.0
    target_pe = max(pe_floor, min(pe_ceiling, g_fade * peg_target * m_moat))
    fair = round(eps * target_pe, 1)
    
    return {
        'method': 'growth_fade_peg',
        'calib_key': 'growth_fade_peg',
        'g_raw': round(g_raw, 1),
        'g_fade': round(g_fade, 1),
        'target_pe': round(target_pe, 1),
        'peg_target': peg_target,
        'fair': fair,
        'range': (round(fair * 0.85, 1), round(fair * 1.15, 1))
    }

# ── 連續二維敏感度矩陣 ──
def calc_2d_sensitivity_matrix(fair_base, eps, growth=15.0, base_pe=18.0):
    """
    連續二維敏感度矩陣 (2D Valuation Sensitivity Grid)
    橫軸：成長率變化 {-10%, Base, +10%}
    縱軸：市場情緒/乘數變化 {-2.0x, Base, +2.0x}
    """
    if fair_base is None or fair_base <= 0 or eps is None or eps <= 0:
        return None
        
    g_base = float(growth) if (growth is not None) else 15.0
    pe_base = float(base_pe) if (base_pe is not None and base_pe > 0) else (fair_base / eps)
    
    g_deltas = [(-10.0, "悲觀減速 (-10%)"), (0.0, "基準預估 (Base)"), (10.0, "樂觀超預期 (+10%)")]
    pe_deltas = [(-2.0, "保守收縮 (-2.0x)"), (0.0, "基準情緒 (Base)"), (2.0, "樂觀擴張 (+2.0x)")]
    
    grid = []
    for g_d, g_lbl in g_deltas:
        row = {"growth_label": g_lbl, "growth_pct": round(g_base + g_d, 1), "cells": []}
        eps_adj = eps * (1.0 + g_d / 100.0 * 0.5)
        for pe_d, pe_lbl in pe_deltas:
            pe_curr = max(6.0, pe_base + pe_d)
            cell_fair = round(eps_adj * pe_curr, 1)
            row["cells"].append({
                "pe_label": pe_lbl,
                "pe": round(pe_curr, 1),
                "fair_price": cell_fair
            })
        grid.append(row)
        
    return {
        "base_fair": round(fair_base, 1),
        "base_pe": round(pe_base, 1),
        "base_growth": round(g_base, 1),
        "grid": grid
    }

# ── 可靠度加權合成 (2026-08-17 深化A) ──
def _method_weight(calib_key):
    """依校準偏差算可靠度權重, 偏差越小權重越高"""
    bias = METHOD_CALIB.get(calib_key, 0.0)
    return 1.0 / (1.0 + abs(bias))

def _weighted_fair(methods):
    """多方法 → 校準後加權中樞 + 可靠度%
    weight_i = 1/(1+|bias_i|); fair = Σ(fair_i·w_i)/Σw_i
    reliability = Σw_i(有效方法) / Σw_i(含N/A = 用類型基準) 之比例, 反映資料完整度
    """
    if not methods: return None, 0.0
    tot_w = 0.0; num = 0.0
    for m in methods:
        if m and m.get('fair'):
            w = _method_weight(m.get('calib_key'))
            tot_w += w; num += m['fair'] * w
    if tot_w <= 0: return None, 0.0
    fair = num / tot_w
    return round(fair,1), round(min(1.0, tot_w), 2)

def fair_value(stock_type, **kw):
    """主入口: 依股票類型自動選方法, 校準後加權合成 + 可靠度 + 三情境分析 (Bear / Base / Bull)
    
    特殊值 stock_type='auto': 自動根據產業代碼 + 財務指標選擇最適估值類型。
    需同時傳入 code=<股票代碼>，其餘財務參數 (roe, growth, eps) 越完整越準確。
    """
    # ── 自動估值類型推薦 (stock_type='auto') ──
    _auto_suggestion = None
    if (stock_type or '').lower() == 'auto':
        _code = kw.get('code', '')
        if _code:
            try:
                from core.sector_engine import SectorEngine
                _se = SectorEngine()
                _sug = _se.suggest_val_type(
                    code=_code,
                    roe=kw.get('roe'),
                    growth=kw.get('growth'),
                    eps=kw.get('eps'),
                    eps_prev=kw.get('eps_prev'),
                    market_cap_b=kw.get('market_cap_b') or (kw.get('market_cap', 0) / 1e8 if kw.get('market_cap') else None),
                    gross_margin=kw.get('gross_margin'),
                )
                stock_type = _sug['val_type']
                _auto_suggestion = _sug
                # 若 suggest_val_type 偵測到 KY 股且呼叫端未指定 country_risk_prem，自動加碼
                if _sug.get('country_risk_prem', 0) > 0 and 'country_risk_prem' not in kw:
                    kw = dict(kw, country_risk_prem=_sug['country_risk_prem'])
            except Exception:
                stock_type = 'market_median'  # 取得失敗時安全退化

    key = classify(stock_type) or 'market_median'
    methods = []

    
    # 0. 動態 CAPM 股權成本 (Cost of Equity ke)
    beta_in = kw.get('beta', 1.0)
    mcap_b_in = kw.get('market_cap_b') or (kw.get('market_cap', 0) / 1e8 if kw.get('market_cap') else None)
    # 若呼叫端未明確傳入 beta，依股票類型推導產業預設 Beta (改善 RIM ke 精確度)
    # 依 Barra 台股多因子模型歷史均值:
    #   ai_premium / high_growth: 高成長科技股 Beta ~1.4
    #   foundry_leader:           龍頭製造溢價 Beta ~1.2
    #   transforming / turnaround: 轉型/困境反轉 Beta ~1.15
    #   cyclical:                 景氣循環 Beta ~1.3
    #   stable:                   防禦型配息 Beta ~0.7
    #   其餘:                     市場中性 Beta = 1.0
    if 'beta' not in kw:
        _type_beta_defaults = {
            'ai_premium':     1.40,
            'high_growth':    1.40,
            'foundry_leader': 1.20,
            'transforming':   1.15,
            'turnaround':     1.15,
            'cyclical':       1.30,
            'stable':         0.70,
        }
        beta_in = _type_beta_defaults.get(key, 1.0)
    ke_info = calc_capm_cost_of_equity(beta=beta_in, market_cap_b=mcap_b_in)
    # 國家/政治風險溢價加碼 (Country Risk Premium)
    # 適用: KY 股、中國業務集中股、新興市場高風險標的
    # 傳入 country_risk_prem=0.015 → ke +1.5% (建議: KY股 +1.5%, 純中概 +2.0%)
    _crp = float(kw.get('country_risk_prem', 0.0))
    ke_used = kw.get('ke') or round(ke_info['ke'] + _crp, 4)
    if _crp > 0:
        ke_info = dict(ke_info)
        ke_info['country_risk_prem_pct'] = round(_crp * 100, 2)
        ke_info['ke'] = ke_used
        ke_info['ke_pct'] = round(ke_used * 100, 2)
    peg_res = None

    # 0.1 永續成長率 SGR 自動推導 (Higgins SGR Engine)
    growth_used = kw.get('growth')
    sgr_detail = None
    if growth_used is None or growth_used <= 0:
        roe_input = kw.get('roe')
        roe_history = kw.get('roe_history') or ([roe_input] if roe_input else None)
        payout_input = kw.get('payout')
        auto_g, sgr_method, sgr_rel = HigginsSGRCalculator.calculate_sgr(
            roe_history=roe_history,
            payout_ratio=payout_input,
            eps_history=kw.get('eps_history'),
            revenue_history=kw.get('revenue_history'),
            stock_type=key
        )
        growth_used = auto_g
        sgr_detail = {'sgr_growth': auto_g, 'method': sgr_method, 'reliability': sgr_rel}
        kw = dict(kw, growth=growth_used)

    # 1. 穩定型股票 (以 DDM / 殖利率為主, 缺股利時依 EPS 與配息率估算或以穩定 PE 輔助)
    if key in ('stable',):
        div_val = kw.get('dividend')
        if not div_val and kw.get('eps') and kw.get('eps') > 0:
            div_val = round(kw['eps'] * kw.get('payout', 0.65), 2)
        r1 = ddm(div_val, kw.get('div_growth', 0.03), req_return=ke_used)
        r2 = yield_method(div_val, kw.get('fair_yield', 0.038))
        methods = [r for r in (r1, r2) if r]
        if not methods and kw.get('eps') and kw.get('eps') > 0:
            r_pe = forward_pe(kw['eps'], kw.get('growth', 10.0), 'stable', kw.get('pe_override'))
            if r_pe:
                methods.append(r_pe)

    # 2. 景氣循環股 (以 Damodaran 正常化為主, 歷史數據不足時平滑約束)
    elif key in ('cyclical',):
        eps_hist = kw.get('eps_history')
        if not eps_hist and kw.get('eps') and kw.get('eps') > 0:
            eps_hist = [kw['eps'] * 0.80, kw['eps']]
        r = damodaran_normalized(eps_hist, kw.get('bvps'),
                                 kw.get('avg_roe'), kw.get('pe_override'))
        if r:
            methods.append(r)
        elif kw.get('eps') and kw.get('eps') > 0:
            # 防禦性折價正常化 (以 8~10x 景氣循環底部位階定價)
            r_pe = forward_pe(kw['eps'] * 0.80, kw.get('growth', 5.0), 'cyclical', kw.get('pe_override'))
            if r_pe:
                methods.append(r_pe)
    # 3. 其他類型 (前瞻 PE 為核心)
    else:
        if key == 'turnaround' and kw.get('revenue') and kw.get('shares'):
            # 轉虧為盈專用平滑連續混合 (消除 EPS 剛轉正時合理價腰斬斷裂)
            eps_val = kw.get('eps')
            rev_val = kw.get('revenue')
            sh_val = kw.get('shares')
            fair_ps = (kw.get('target_ps', 0.35) * rev_val) / sh_val if (rev_val and sh_val) else 0.0
            
            if eps_val is not None and eps_val > 0:
                r_pe = forward_pe(eps_val, kw.get('growth'), stock_type, kw.get('pe_override'))
                if r_pe and r_pe.get('fair'):
                    fair_pe = r_pe['fair']
                    # Sigmoid 權重：以 EPS Yield 為尺度不變量，
                    # 樞軸 = 2% yield (≈PE 50, 轉虧為盈合理過渡點)
                    _price = kw.get('current_price', 0) or (fair_ps if fair_ps > 0 else 1.0)
                    eps_yield = eps_val / _price if _price > 0 else 0.0
                    _PIVOT_YIELD = 0.02  # 2% earnings yield ≈ PE 50
                    w_pe = 1.0 / (1.0 + math.exp(-150.0 * (eps_yield - _PIVOT_YIELD)))
                    # 保底底線：轉虧為盈初期以營收資產淨值為地板價 (V_floor = V_ps)，盈餘超越門檻後平滑溢價
                    blended_fair = round(fair_ps + max(0.0, fair_pe - fair_ps) * w_pe, 1)
                    methods.append({
                        'method': 'turnaround_blended',
                        'calib_key': 'turnaround_fwd',
                        'eps': eps_val,
                        'fair': blended_fair,
                        'range': (round(blended_fair * 0.85, 1), round(blended_fair * 1.15, 1)),
                        'note': f'轉虧為盈平滑混合 (PE權重{w_pe*100:.1f}%, EPS Yield={eps_yield*100:.2f}%, PS保底{fair_ps:.1f}元)'
                    })
            else:
                ps = ps_method(rev_val, sh_val, kw.get('target_ps', 0.35), 'turnaround_ps')
                if ps:
                    methods.append(ps)
        else:
            r = forward_pe(kw.get('eps'), kw.get('growth'), stock_type, kw.get('pe_override'))
            if r:
                methods.append(r)
            if (key in ('transforming', 'turnaround') or (kw.get('eps') and kw.get('eps') < 1.5 and kw.get('current_price', 0) > 30)) and kw.get('revenue') and kw.get('shares'):
                ps = ps_method(kw['revenue'], kw['shares'], kw.get('target_ps', 1.0), 'ps')
                if ps:
                    methods.append(ps)

        # 動態 PEG 成長衰退模型 (Growth Fade PEG) 輔助
        eps_in = kw.get('eps')
        g_in = kw.get('growth')
        peg_res = None
        if eps_in and eps_in > 0 and g_in and g_in > 0 and key not in ('stable', 'cyclical'):
            peg_res = calc_growth_fade_peg(
                eps=eps_in,
                growth=g_in,
                f_score=kw.get('f_score'),
                gross_margin=kw.get('gross_margin'),
                peg_target=kw.get('peg_target', 1.15),
                stock_type=stock_type,
                pe_override=kw.get('pe_override')
            )
            if peg_res:
                # 轉虧為盈連續性保底：若 PEG 估值低於 PS 保底底線 (fair_ps)，
                # 將 PEG 結果強制錨定至 PS 底線，防止低 EPS 段腰斬干擾加權均值
                if key == 'turnaround' and kw.get('revenue') and kw.get('shares'):
                    _ps_floor = (kw.get('target_ps', 0.35) * kw['revenue']) / kw['shares']
                    if _ps_floor > 0 and peg_res.get('fair', 0) < _ps_floor:
                        peg_res = dict(peg_res)
                        peg_res['fair'] = round(_ps_floor, 1)
                        peg_res['range'] = (round(_ps_floor * 0.85, 1), round(_ps_floor * 1.15, 1))
                        peg_res['note'] = peg_res.get('note', '') + f' [轉虧為盈PS保底底線鎖定:{_ps_floor:.1f}元]'
                methods.append(peg_res)
                
    # 4. 機構級兩階段剩餘收益模型 (RIM / Edwards-Bell-Ohlson) 跨維度交叉驗證
    bvps_in = kw.get('bvps')
    roe_in = kw.get('roe') or (kw.get('avg_roe') * 100.0 if kw.get('avg_roe') else None)
    if bvps_in and roe_in and key not in ('stable', 'cyclical'):
        rim_res = residual_income_model(
            bvps=bvps_in,
            roe=roe_in,
            growth=kw.get('growth', 10.0),
            ke=ke_used,
            years=kw.get('rim_years', 3),
            terminal_g=kw.get('terminal_g', 0.02)
        )
        if rim_res:
            eps_ref = kw.get('eps')
            if key in ('foundry_leader', 'ai_premium', 'high_growth') and eps_ref and eps_ref > 0:
                lo_pe = get_pe_range(key, kw.get('pe_override'))[0]
                min_rim_fair = eps_ref * (lo_pe * 0.75)
                if rim_res['fair'] < min_rim_fair:
                    rim_res['fair'] = round(min_rim_fair, 1)
                    rim_res['range'] = (round(min_rim_fair * 0.85, 1), round(min_rim_fair * 1.15, 1))
            methods.append(rim_res)
            
    if not methods:
        if key == 'cyclical':
            return {'methods': [], 'fair': None, 'usecal': TYPE_RELIABLE[key],
                    'type': stock_type, 'note': '資料不足,無法正常化', 'ke_info': ke_info}
        return None
        
    fair, rel = _weighted_fair(methods)
    
    # 杜邦質量加成 (DuPont Quality Adjustment)
    dupont_info = calc_dupont_quality_adjustment(
        operating_margin=kw.get('operating_margin'),
        asset_turnover=kw.get('asset_turnover'),
        leverage=kw.get('leverage'),
        f_score=kw.get('f_score')
    )
    if fair and dupont_info.get('quality_multiplier') and dupont_info['quality_multiplier'] != 1.0:
        fair = round(fair * dupont_info['quality_multiplier'], 1)
    
    # 單方法時可靠度保底
    if len(methods) == 1:
        base = TYPE_RELIABLE.get(key, 0.6)
        rel = round(base * _method_weight(methods[0].get('calib_key')), 2)
    elif len(methods) > 1:
        # 多模型交叉驗證強化信心
        rel = min(0.95, round(rel + 0.05, 2))
        
    # 方法區間
    _lo = min((m.get('range') or (m['fair'], m['fair']))[0] for m in methods)
    _hi = max((m.get('range') or (m['fair'], m['fair']))[1] for m in methods)
    
    # 5. 籌碼與估值獨立對比 (保持財務估值獨立性，絕不因主力追高而抬轎改寫合理價)
    _insti = kw.get('insti_cost')
    _chip_note = None
    if _insti and fair:
        if _insti > fair * 1.15:
            _chip_note = f"籌碼溢價警示: 法人持倉成本({_insti:.2f})高於財務內在價值({fair:.2f})，存在估值過熱風險"
        elif _insti < fair * 0.85:
            _chip_note = f"籌碼安全折價: 法人持倉成本({_insti:.2f})低於財務內在價值({fair:.2f})，具實質基本面支撐"
        elif abs(fair - _insti) / fair <= 0.05:
            rel = min(0.95, rel + 0.05)
            _chip_note = "估值與籌碼共振(法人成本貼合財務中樞)"
            
    # 6. 動態 PE/PB 河流圖分佈 (Dynamic River Bands)
    prices = kw.get('prices')
    eps_val = kw.get('eps')
    bands = None
    if prices and eps_val and eps_val > 0:
        bands = calc_pe_pb_bands(prices, eps_val, bvps=bvps_in)
        
    # 7. 防偽剪裁與合理性約束 (Anti-Hallucination Plausibility Clamp)
    # 杜絕任何非營業單次獲利膨脹、暴衝營收年化與異常倍數輸出
    clamp_note = None
    if fair and fair > 0:
        # A. 動態河流圖 +2σ 上限平滑約束與 -1σ 防過度悲觀剪裁
        # [WARN] 可靠性前置檢查：
        #    is_reliable=False → PE 標準差不足或樣本數 < 60（合成/模擬/短期數據）
        #    此時河流圖無統計代表性，禁止用於剪裁，改為輸出警示以保護財務估值完整性
        _pe_std_ok = bands and bands.get('is_reliable', False)
        if bands and not _pe_std_ok:
            clamp_note = (f"河流圖可靠性不足 (pe_std={bands.get('pe_std',0):.1f}x"
                          f" / {bands.get('data_points',0)}筆資料)，"
                          f"跳過河流圖剪裁，財務估值 {fair:.1f} 元維持原值")
        if bands and bands.get('price_bands') and _pe_std_ok:
            pos2 = bands['price_bands'].get('+2sigma')
            neg2 = bands['price_bands'].get('-2sigma')
            neg1 = bands['price_bands'].get('-1sigma')
            if pos2 and fair > pos2 * 1.15:
                clamped_fair = round(pos2 * 1.05, 1)
                clamp_note = f"估值防偽剪裁: 前瞻估值({fair:.1f})突破歷史PE河流圖+2σ極端上限({pos2:.1f})，已依統計防暴衝邊界平滑約束至 {clamped_fair:.1f}元"
                fair = clamped_fair
            elif neg2 and fair < neg2 * 0.85 and neg2 > 0:
                clamped_fair = round(neg2 * 0.95, 1)
                clamp_note = f"估值防偽剪裁: 前瞻估值({fair:.1f})跌破歷史PE河流圖-2σ下限({neg2:.1f})，已依統計防暴衝邊界平滑約束至 {clamped_fair:.1f}元"
                fair = clamped_fair
            elif neg1 and fair < neg1 * 0.65 and neg1 > 5.0 and kw.get('current_price', 0) > neg1 * 1.5:
                clamped_fair = round(neg1 * 0.80, 1)
                clamp_note = f"估值防過度悲觀剪裁: 估值({fair:.1f})過度偏離歷史河流圖防守下限({neg1:.1f})，平滑錨定至 {clamped_fair:.1f}元"
                fair = clamped_fair
                
        # B. 現價硬邊界熔斷防呆 (成熟獲利個股合理價不可超過現價 2.0 倍)
        curr_price_in = prices[-1] if (prices and len(prices) > 0) else kw.get('current_price')
        if curr_price_in and curr_price_in > 30 and fair > curr_price_in * 2.0:
            if bands and bands.get('price_bands', {}).get('+2sigma'):
                ceiling = round(bands['price_bands']['+2sigma'] * 1.08, 1)
            else:
                ceiling = round(curr_price_in * 1.60, 1)
            if fair > ceiling:
                fair = ceiling
                clamp_note = f"獲利過度膨脹熔斷: 前瞻合理價偏離市價達 100%+，啟動防暴衝約束至 {fair:.1f}元"

        # C. 極端過度悲觀底限平滑保護 (Floor Convergence Protection)
        # 針對非破產營運中個股，合理價不可跌穿現價之 20% (消除過渡期微利與資料時間差導致的假性崩跌)
        if curr_price_in and curr_price_in > 25.0 and fair < curr_price_in * 0.20:
            floor_anchor = round(curr_price_in * 0.22, 1)
            if bands and bands.get('price_bands', {}).get('-1sigma') and bands['price_bands']['-1sigma'] > floor_anchor:
                floor_anchor = round(min(curr_price_in * 0.40, bands['price_bands']['-1sigma']), 1)
            elif bvps_in and bvps_in * 0.80 > floor_anchor:
                floor_anchor = round(min(curr_price_in * 0.40, bvps_in * 0.80), 1)
                
            if fair < floor_anchor:
                fair = floor_anchor
                clamp_note = f"估值底限平滑保護: 原始估值偏離過劇(<20%)，依資產與現價安全底限約束至 {fair:.1f}元"

    # 8. 三情境敏感度矩陣 (Tri-Scenario: Bear / Base / Bull)
    if fair is None or fair <= 0:
        return {
            'methods': methods,
            'fair': None,
            'fair_bear': None,
            'fair_base': None,
            'fair_bull': None,
            'bands': bands,
            'reliable': 0.0,
            'range': (None, None),
            'type': stock_type,
            'chip_note': _chip_note,
            'clamp_note': clamp_note
        }

    fair_base = fair
    if bands:
        p_bands = bands.get('price_bands', {})
        b_neg1 = p_bands.get('-1sigma')
        b_pos1 = p_bands.get('+1sigma')
        # 悲觀防守場景 (Bear Case): 歷史河流圖 -1σ 或基準折價 12~35%，設有 0.60x 底限防過度悲觀撕裂
        if b_neg1 and b_neg1 > 0:
            bear_cand = max(fair_base * 0.60, min(fair_base * 0.88, b_neg1))
        else:
            bear_cand = fair_base * 0.88
            
        # 樂觀天花板場景 (Bull Case): 歷史河流圖 +1σ 或基準溢價 12~50%，設有 1.60x 上限防過度樂觀吹泡泡
        if b_pos1 and b_pos1 > 0:
            bull_cand = min(fair_base * 1.60, max(fair_base * 1.12, b_pos1))
        else:
            bull_cand = fair_base * 1.12
            
        fair_bear = round(min(fair_base, bear_cand), 1)
        fair_bull = round(max(fair_base, bull_cand), 1)
    else:
        fair_bear = round(max(fair_base * 0.60, min(fair_base * 0.88, _lo)), 1)
        fair_bull = round(min(fair_base * 1.60, max(fair_base * 1.12, _hi)), 1)
        
    fair_bear = min(fair_bear, fair_base)
    fair_bull = max(fair_bull, fair_base)

    # 9. 二維情境敏感度矩陣 (2D Sensitivity Grid)
    pe_for_sens = (fair_base / eps_val) if (eps_val and eps_val > 0 and fair_base and fair_base > 0) else 18.0
    sensitivity_grid = calc_2d_sensitivity_matrix(fair_base, eps_val, growth=kw.get('growth', 15.0), base_pe=pe_for_sens)

    # 10. 估值準確度帳本自動入帳 (ValuationTracker)
    _current_px = kw.get('current_price') or kw.get('price')
    _raw_code = kw.get('code')
    _code = str(_raw_code).strip() if _raw_code is not None else ""
    if _code and _current_px and fair_base:
        try:
            from core.valuation_tracker import get_tracker
            _tracker = get_tracker()
            _crp = ke_info.get('country_risk_prem_pct', 0.0) / 100.0 if ke_info else 0.0
            _tracker.record(
                code=_code,
                stock_type=stock_type,
                fair=fair_base,
                current_price=float(_current_px),
                fair_bear=fair_bear,
                fair_bull=fair_bull,
                ke=ke_info.get('ke') if ke_info else None,
                reliable=rel,
                auto_suggested=(_auto_suggestion is not None),
                country_risk_prem=_crp,
                clamp_fired=bool(clamp_note),
                methods_used=[m.get('method') or m.get('calib_key') or '' for m in methods],
            )
        except Exception as _e:
            # 帳本錯誤不得影響主估值流程 (但需留痕, 供偵錯)
            import logging
            logging.getLogger('valuation').warning('ValuationTracker 入帳失敗: %s', _e)

    return {
        'methods': methods,
        'fair': fair_base,
        'fair_bear': fair_bear,
        'fair_base': fair_base,
        'fair_bull': fair_bull,
        'bands': bands,
        'reliable': rel,
        'range': (fair_bear, fair_bull),
        'type': stock_type,
        'chip_note': _chip_note,
        'clamp_note': clamp_note,
        'ke_info': ke_info,
        'dupont_info': dupont_info,
        'peg_info': peg_res,
        'sensitivity_grid': sensitivity_grid,
        'auto_type_suggestion': _auto_suggestion,  # None 除非傳入 stock_type='auto'
    }

def _fmt_reliability(rel):
    """可靠度% 轉 文字標籤"""
    if rel is None: return "未知"
    if rel >= 0.85: return f"高({int(rel*100)}%)"
    if rel >= 0.65: return f"中({int(rel*100)}%)"
    return f"低({int(rel*100)}%)"

if __name__ == '__main__':
    # ===== 5檔校準錨自動測試 (深化E: 防回歸) =====
    tests = [
        ('台積電2330(高成長龍頭)', {'stock_type':'high_growth','eps':140,'growth':30},
         '期望前瞻PE ~3000-3500, 中樞~3016, 可靠度高'),
        ('聯發科2454(AI高溢價)', {'stock_type':'ai_premium','eps':85,'growth':63},
         '期望PE 35-45x, 中樞~3400, 可靠度高'),
        ('鴻海2317(代工轉型)', {'stock_type':'transforming','eps':18,'growth':30},
         '期望PE 15-18x, 中樞~290-320'),
        ('遠傳4904(穩定配息)', {'stock_type':'stable','dividend':3.85,'div_growth':0.03,'eps':3.93,'growth':4},
         '期望DDM/殖利率中樞~100, 可靠度高'),
        ('長榮2603(景氣循環)', {'stock_type':'cyclical','eps_history':[16.7,31.68,30.39],'bvps':259.09,'avg_roe':0.10},
         '期望正常化 ~240-270, 可靠度中'),
    ]
    for name, kw, expect in tests:
        print(f"=== {name} ===")
        r = fair_value(kw.pop('stock_type'), **kw)
        if r:
            print(json.dumps(r, ensure_ascii=False, indent=1))
        else:
            print("None")
        print(f"  期望: {expect}\n")
    print("="*50)
    print("榮科4989(轉虧為盈)→可靠度應低(信仰成分):")
    rk = fair_value('turnaround', eps=1.29, growth=40)
    print(json.dumps(rk, ensure_ascii=False, indent=1))
    print("\n2379瑞昱(高成長):")
    ry = fair_value('high_growth', eps=38.75, growth=20)
    print(json.dumps(ry, ensure_ascii=False, indent=1))
