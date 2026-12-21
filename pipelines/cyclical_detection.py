#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cyclical_detection.py — 台股景氣循環股判定 (純 Python, 子代理研究落地)
================================================================
解決估值系統把景氣循環股(2603長榮/3034聯詠/2408南亞科/6274台燿)誤判成穩定股 → DDM高估。

設計原則「寧漏勿貴」: 把景氣誤判成穩定(DDM高估→高峰追高套牢)最痛;
穩定誤判成景氣只是低估少賺 → 拿不準且帶景氣特徵, 寧可標 cyclical 保守正常化。

資料現實: roe_monthly.json 多數股僅1-4點, 2603/3034無ROE → 產業黑名單(最高權重)是救出關鍵。
Layer A: 黑名單+低PE反指標+高殖利率該訊號(立即見效)
Layer B: ROE振幅/CV(資料≥4點才用)
Layer C: EPS巨賺到虧損(資料夠才用)

用法: python3 cyclical_detection.py   (自測對照)
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import statistics

# [瞬態]呼叫陷阱: signature 序 = (roe, eps, rev, yield, pe, tag), 務必用關鍵字參數, 勿位置塞錯
def _to_f(x):
    """安全轉 float: 清除逗號/百分號, 髒資料→None"""
    if x is None or x == '': return None
    try: return float(str(x).replace(',', '').replace('%', '').strip())
    except (ValueError, TypeError, IndexError): return None

# 產業黑名單(最高權重, 無資料也能救出) — code 綁定避免 alias 混淆
CYCLICAL_CODES = {
    "2603":"航運(長榮)", "2609":"航運(陽明)", "2615":"航運(萬海)",
    "2610":"航空(華航)", "2618":"航空(長榮航)",
    "2408":"DRAM(南亞科)", "2344":"DRAM(華邦電)", "6770":"代工/DRAM(力積電)", "3034":"驅動IC(聯詠)",
    "2327":"被動(國巨)", "2492":"被動(華新科)",
    "2002":"鋼鐵(中鋼)", "2027":"鋼鐵(大成鋼)",
    "3481":"面板(群創)", "2409":"面板(友達)", "6116":"面板(彩晶)",
    "6274":"PCB/CCL(台燿)", "1101":"水泥(台泥)", "1102":"水泥(亞泥)",
    "1301":"塑化(台塑)", "1303":"塑化(南亞)", "1326":"塑化(台化)", "1314":"石化(中石化)",
    "3260":"記憶體模組(威剛)", "4967":"記憶體模組(十銓)",
    "3576":"太陽能(聯合再生)", "6244":"太陽能(茂迪)", "6443":"太陽能(元晶)",
}
BLACK_KW = ['航運','海運','空運','貨櫃','散裝','鋼鐵','水泥','塑化','石化','玻璃','紙業',
            'DRAM','記憶體','面板','驅動IC','被動','MLCC','太陽能','PCB','銅箔基板',
            'CCL','矽晶圓','化工']

# 高階利基科技/特化/航太免疫名單 (防止 AI 伺服器 CCL/PCB、特化、水冷、光學被大宗原物料誤殺)
NICHE_IMMUNE_KW = [
    '高階 PCB', 'AI 伺服器', 'ABF', '載板', 'M8/M9', 'HVLP',
    '特用化學', '半導體特化', '電子級', '氣體', '特化',
    '航太', '國防', '鈦合金', '水冷', '散熱', '矽光子', 'CPO',
    '鏡頭', '光學', '感測', '感測半導體', '化合物半導體'
]

def is_cyclical_stock(code, industry_tag=None):
    """便捷判斷代碼或產業是否屬於景氣循環股"""
    if code and str(code) in CYCLICAL_CODES:
        return True
    is_cyc, _, _ = is_cyclical(industry_tag=industry_tag)
    return is_cyc

def is_cyclical(roe_history=None, eps_history=None, revenue_history=None,
                dividend_yield=None, pe=None, industry_tag=None):
    """判定是否景氣循環股。回傳 (is_cyc: bool, confidence: float 0~1, reasons: list[str])
    設計: 明確門檻非模糊加權; 寧漏勿貴。注意 signature 序勿用位置參數!"""
    reasons = []; score = 0.0

    # ── A. 產業黑名單 (最高權重, 無財務資料也能救出, 但利基高階科技免疫) ──
    _black_hit = False
    if industry_tag:
        tag = str(industry_tag)
        is_immune = any(im in tag for im in NICHE_IMMUNE_KW)
        if not is_immune and any(b == tag or b in tag for b in BLACK_KW):
            score += 0.9; reasons.append(f"產業屬景氣週期({tag})"); _black_hit = True

    # ── B. ROE 振幅 (資料≥4點才用) ──
    roes = [_to_f(r) for r in (roe_history or [])]
    roes = [r for r in roes if r is not None]
    p_val = _to_f(pe)
    # [瞬態]2026-08-17 修補: 高PE排除。景氣高峰是「低PE」(高峰獲利壓PE), 若當期PE極高(≥30)
    #   代表市場以成長/轉型盛宴估值, 與景氣高峰矛盾 → ROE波動判景氣需降權(除非產業黑名單加持)
    _hi_pe_growth = (p_val is not None and p_val >= 30)
    if len(roes) >= 4:
        ampl = max(roes) - min(roes)
        m = abs(statistics.mean(roes)) if roes else 0.0
        cv = statistics.pstdev(roes) / m if m > 1e-9 else 0.0
        # 高PE時ROE波動分數打折(轉型股ROE也劇烈, 且市場未當景氣高峰估)→ 避免誤判 8033雷虎
        _b_mult = 0.35 if _hi_pe_growth else 1.0
        # [瞬態]2026-08-17 修補: 連虧/轉盈保護。景氣循環「當下需有可觀獲利」(高峰或近高峰),
        #   若最新ROE≤0或近半年獲利弱(6869雲豹/6547高端/4989榮科連虧或剛轉盈) → 是轉型/連虧股非景氣
        _recent = roes[-4:]  # 最近4期ROE
        _rec_mean = (sum(_recent)/len(_recent)) if _recent else 0.0
        _weak_rec = (_rec_mean <= 8)   # 近期獲利太弱→連虧/轉盈, ROE波動不該判景氣
        if _weak_rec: _b_mult *= 0.4
        if ampl >= 35:            score += 0.5*_b_mult;  reasons.append(f"ROE振幅高({ampl:.0f}pp)")
        elif ampl >= 18:          score += 0.25*_b_mult; reasons.append(f"ROE振幅中({ampl:.0f}pp)")
        if cv >= 0.8:             score += 0.3*_b_mult;  reasons.append(f"ROE相對波動大(CV={cv:.2f})")
        dy = _to_f(dividend_yield)
        if dy is not None and dy >= 3.5 and cv >= 0.6:
            score += 0.4*_b_mult; reasons.append("高殖利率+高ROE波動 → 疑似景氣高峰高息(非穩定)")

    # ── C. EPS 巨賺到虧損 (資料夠才用) ──
    eps = [_to_f(e) for e in (eps_history or [])]
    eps = [e for e in eps if e is not None]
    if len(eps) >= 4:
        eps_span = max(eps) - min(eps)
        if min(eps) < 0 and (max(eps) >= 3.0 or eps_span >= 5.0):
            score += 0.8; reasons.append(f"EPS由虧({min(eps):.1f})到大幅轉盈({max(eps):.1f}, 振幅{eps_span:.1f})")
        elif len(roes) < 4 and eps_span > 10.0:
            score += 0.3; reasons.append(f"EPS振幅大({eps_span:.1f}, 無ROE輔證)")

    # ── D. 低PE反指標 (Getz: 景氣高峰當期PE低反而該警惕) ──
    p = _to_f(pe); dyc = _to_f(dividend_yield)
    if p is not None and p > 0 and p < 10:
        if score > 0.3:
            score += 0.4; reasons.append(f"低當期PE({p:.0f})但證據顯示景氣高峰(反指標)")
        elif dyc is not None and dyc >= 3.5 and len(roes) < 4:
            score += 0.3; reasons.append(f"低PE({p:.0f})+高殖利({dyc:.1f}%)無ROE→保守視景氣")
    elif p is not None and 0 < p < 12 and roes and max(roes) > 40:
        score += 0.3; reasons.append("低PE但ROE曾>40%(高峰獲利被壓PE)")

    conf = min(1.0, score)
    # [瞬態]2026-08-17 修補: 無黑名單時純ROE波動僅是「低信心提醒」, 封頂0.55(<門檻60)不確診
    #   避免把 成長爆發(3081聯亞/3374精材/3211順達) 或 轉盈股 誤判成景氣循環;
    #   黑名單(景氣產業硬證據)才給高信心確診。
    if not _black_hit:
        conf = min(0.55, conf)   # 無黑名單僅ROE波動 → 壓到門檻60%以下, 只當提醒不確診
    is_cyc = conf >= 0.6
    if is_cyc:
        reasons.append(f"景氣循環信心{conf:.0%}(門檻60%)→建議Damodaran正常化")
    return (is_cyc, conf, reasons)


if __name__ == '__main__':
    # 自測對照(§3.3): 用黑名單+資料驗證
    print("═"*64)
    print("  cyclical_detection 自測 (code→黑名單tag)")
    print("═"*64)
    cases = [
        ('2603', '航運', None, None, 6, 3.2),      # 長榮: 黑名單+低PE+高殖利
        ('3034', '驅動IC', None, None, 20, 5.0),    # 聯詠: 黑名單
        ('2408', 'DRAM', [-4.72,-10.3,27.3,57.38], None, None, 6.0),  # 南亞科: 黑名單+ROE幅68
        ('6274', 'PCB', [24.45,9.4,-7.35,44.37], None, None, 1.5),    # 台燿: 黑名單+ROE幅52含負
        ('2002', '鋼鐵', [-2.6,-3.5], None, None, 4.0),  # 中鋼: 黑名單
        ('2412', '電信', [11.2,11.0,10.8,10.5], None, None, 4.5),  # 中華電: 非黑名單+低波動→stable
        ('4904', '電信', [9.5,9.8,10.0,10.2], None, None, 4.0),    # 遠傳: 非黑名單→stable
        ('2330', '半導體', [37.8,37.5,40.7,45.87], None, 26, 2.8), # 台積電: 非黑名單+PE高→growth
        ('8033', None, [-27.7,25.6,0.9,-6.3,10.6,7.1], None, 419, None),  # 雷虎: 高PE轉型股→不誤判
        ('6869', None, [67.0,-55.9,-8.8,-10.2], None, None, None),  # 雲豹: 連虧股→不誤判
        ('3081', None, [10.1,18.6,30.1,41.8], None, None, None),    # 聯亞: ROE波動成長股無黑名單→不確診
    ]
    for code, tag, roe, eps, pe, dy in cases:
        c, cf, rs = is_cyclical(roe_history=roe, eps_history=eps,
                                dividend_yield=dy, pe=pe, industry_tag=tag)
        expect = 'cyclical' if code in ('2603','3034','2408','6274','2002') else 'stable/growth'
        mark = '[OK]' if (c==(expect=='cyclical')) else '[FAIL]WRONG'
        print(f"  {mark} {code} [{tag}] 判定={'cyclical' if c else 'stable/growth'} 信心{cf:.0%} (期望:{expect})")
        for r_ in rs: print(f"      - {r_}")
