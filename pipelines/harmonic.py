#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / harmonic.py
「和諧交易形態 (Harmonic Patterns)」— 蝴蝶/蝙蝠/加特利/螃蟹/伽利

量化規範(15:18)：研究他人 skill/GitHub 專案(djoffrey/HarmonicPatterns,
niall-oc/pyharmonics)後自建。核心價值借鑒: ZigZag 找擺點 + 費波納奇比例驗證。

XABCD 五點結構:
  X → A → B → C → D
  各段比例決定形態(見 PATTERN_RATIOS)。D 點 = 潛在反轉區(PRZ), 進場參考。

原理(墨菲+Scott Carney《和諧交易》):
  - ZigZag/擺點偵測抓出 X/A/B/C/D 轉折
  - 每種形態有特定費波比例(B 回測XA, C 回測AB, D 是XA的延伸/回撤)
  - 容差(tolerance)內才認定成型, 避免硬湊

用法:
  python3 harmonic.py 3034.TW            # 分析單檔
  from harmonic import detect_harmonic    # 程式呼叫(整合進 analyze.py)
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import patterns as pt
import tw_technical as ta

# ── 形態定義表(研究自 djoffrey/HarmonicPatterns + pyharmonics) ──
# 欄: AB=X,A. BC=AB. CD=BC. D=XA 目標; 各為費波比例(帶許可容差)
#
# [WARN] 方向定義(2026-08-26 校正, 量化規範):
#    X→A 方向 == 形態方向! (Scott Carney 標準)
#      - 看漲(bullish): X→A 是【上升段】(A > X), D 在 XA 0.786 回撤(高於 X)→ 買點結構
#      - 看跌(bearish): X→A 是【下跌段】(A < X), D 在 XA 0.786 回撤(低於 X)→ 賣點結構
#    舊 bug: detect_harmonic 曾寫 `direction=bullish if ap<xp`(A比X低→看漲)→ 錯!!
#      導致「下跌→反彈」結構全被誤標看漲(全看漲偏見)。已改為 `ap>xp→bullish`。
#    影響: detect_harmonic / detect_incomplete / decision_card / 繪圖方向 皆同步。
#    驗證: 教科書看漲G(X100→A120)→bullish[OK] 看跌G(X120→A100)→bearish[OK]
PATTERN_RATIOS = {
    # 六種和諧形態(2026-08-26 量化規範「6個 HARMONY 齊全」定案):
    #   加特利 Gartley / 蝙蝠 Bat / 蝴蝶 Butterfly / 螃蟹 Crab  +  賽弗 Cypher / 鯊魚 Shark
    #   (原 8/13 僅 4 種; 8/26 補 Cyper/Shark 達 6 種, 方向/PRZ/評分全對齊 Pine harmonix_trade_sim)
    # [WARN][WARN] 2026-08-26 根本比例語意修正(對齊 Pine reees):
    #   各欄語意: BC=BC/AB, CD=CD/BC, D = AD/XA(= |D−A|/|X−A|; Cypher 例外用 CD/XC)。
    #   (舊 bug: 用 r_d=|D−X|/XA 比對 0.786/0.886 → 看漲回撤型 D 貼 X 時 r_d=0.214,
    #   舊定義誤把「AD/XA」當「r_d」比, 真形態被拒、假形態(貼A位)被誤標。)
    #   看漲(X低→A高): D 在 X 上方 XA 內(貼X)=回撤型(AD/XA<1); D 破X向下=延伸型(AD/XA>1)。
    # Gartley(加特利): D 在 XA 0.786 回撤(AD/XA=0.786)
    "Gartley": {
        "bullish":  {"AB":(0.382,0.886),"BC":(0.382,0.886),"CD":(1.272,1.618),"D":(0.786,0.786)},
        "bearish":  {"AB":(0.382,0.886),"BC":(0.382,0.886),"CD":(1.272,1.618),"D":(0.786,0.786)},
    },
    # Bat(蝙蝠): D 在 XA 0.886 回撤(AD/XA=0.886)
    "Bat": {
        "bullish":  {"AB":(0.382,0.886),"BC":(0.382,0.886),"CD":(1.618,2.618),"D":(0.886,0.886)},
        "bearish":  {"AB":(0.382,0.886),"BC":(0.382,0.886),"CD":(1.618,2.618),"D":(0.886,0.886)},
    },
    # Butterfly(蝴蝶): D 超越 X, XA 1.27/1.618 延伸
    #   2026-08-26: CD 上限 2.24→3.2 (幾何驗證標準蝴蝶CD下界~3.1, 舊上限錯殺合法蝴蝶)
    "Butterfly": {
        "bullish":  {"AB":(0.382,0.886),"BC":(0.382,0.886),"CD":(1.618,3.2),"D":(1.27,1.618)},
        "bearish":  {"AB":(0.382,0.886),"BC":(0.382,0.886),"CD":(1.618,3.2),"D":(1.27,1.618)},
    },
    # Crab(螃蟹): D 在 XA 2.0~2.618 深延伸(AD/XA)
    "Crab": {
        "bullish":  {"AB":(0.382,0.886),"BC":(0.382,0.886),"CD":(2.24,3.618),"D":(2.0,2.618)},
        "bearish":  {"AB":(0.382,0.886),"BC":(0.382,0.886),"CD":(2.24,3.618),"D":(2.0,2.618)},
    },
    # Cypher(賽弗, Carney): D 判定用 CD/XC(Pine 特判), 落在 1.13~1.618
    #   B 回測 XA 0.382~0.618; C 回撤 AB 後延伸穿過 A (BC/AB 可達 1.27~2.0)
    "Cypher": {
        "bullish":  {"AB":(0.382,0.886),"BC":(1.272,2.0),"CD":(0.786,3.5),"D":(1.13,1.618)},
        "bearish":  {"AB":(0.382,0.886),"BC":(1.272,2.0),"CD":(0.786,3.5),"D":(1.13,1.618)},
    },
    # Shark(鯊魚, Carney): 深鯊 = 「0-5 後段」延伸結構
    #   B 延伸 XA 0.886~1.13(穿過 X) → AB/XA = 1.0~1.13; C 回撤 0.886~1.618 的 AB;
    #   D 落在 XA 1.13~1.618 延伸(AD/XA)。與回撤式(蝴蝶等)之關鍵區別在 B 穿過 X。
    "Shark": {
        "bullish":  {"AB":(1.0,1.13),"BC":(0.886,1.618),"CD":(0.886,3.0),"D":(1.13,1.618)},
        "bearish":  {"AB":(1.0,1.13),"BC":(0.886,1.618),"CD":(0.886,3.0),"D":(1.13,1.618)},
    },
}

def _zigzag(highs, lows, window=5):
    """ZigZag: 用 pivot 抓到轉折序列(依時間序, 交替高低). 回傳 [(idx, price, is_high)]"""
    peaks, troughs = pt.find_pivots(highs, lows, window)
    # 合併並排序(同 index 衝突時, 保留較顯著的極值)
    d={}
    for i in peaks:
        if i not in d or d[i][2]==False:
            d[i]=(i, highs[i], True)
        elif highs[i]>d[i][1]: d[i]=(i,highs[i],True)
    for i in troughs:
        if i not in d or d[i][2]==True:
            d[i]=(i, lows[i], False)
        elif lows[i]<d[i][1]: d[i]=(i,lows[i],False)
    pts=sorted(d.values(), key=lambda x:x[0])
    # 過濾: 強制高低交替(同型連續取最後一個)
    out=[]; last=None
    for i,p,ish in pts:
        if last is not None and ish==last:
            if out: out[-1]=(i,p,ish)  # 同型替換為更近的
            continue
        out.append((i,p,ish)); last=ish
    return out

def detect_harmonic(highs, lows, closes, tolerance=0.035, window=5, span=200):
    """偵測 XABCD 和諧形態. 回傳 list[dict]:
    {pattern, direction, X,A,B,C,D(idx/price), prz(D點), note}"""
    n=len(highs)
    zz=_zigzag(highs[-span:], lows[-span:], window)
    if len(zz)<5: return []
    res=[]
    # 滑動 5 點窗口當 X,A,B,C,D
    for i in range(len(zz)-4):
        xi, xp, xh = zz[i]
        ai, ap, ah = zz[i+1]
        bi, bp, bh = zz[i+2]
        ci, cp, ch = zz[i+3]
        di, dp, dh = zz[i+4]
        # XA 段(方向決定看多/空)
        xa=abs(ap-xp) or 1e-9
        ab=abs(bp-ap) or 1e-9
        bc=abs(cp-bp) or 1e-9
        cd=abs(dp-cp) or 1e-9
        if min(xa,ab,bc,cd)<=0: continue
        # 比例
        r_ab=ab/xa; r_bc=bc/ab; r_cd=cd/bc
        ad=abs(dp-ap) or 1e-9          # Pine 式: D 距 A 距離
        r_adxa = ad/xa                 # AD/XA(Pine 非Cypher 判定基準)
        xc_ = abs(cp-xp)
        r_cdxc = (cd/xc_) if xc_>0 else 0.0   # CD/XC(Pine Cypher 判定基準)
        # 方向: X→A 方向 == 形態方向 (2026-08-26 校正 Scott Carney 標準)
        direction = "bullish" if ap>xp else "bearish"
        for pname, pdat in PATTERN_RATIOS.items():
            pd=pdat[direction]
            # 檢查每個比例在容差內
            def ok(ratio, lohi):
                lo,hi=lohi
                return lo*(1-tolerance)<=ratio<=hi*(1+tolerance)
            if not ok(r_ab, pd['AB']): continue
            if not ok(r_bc, pd['BC']): continue
            if not ok(r_cd, pd['CD']): continue
            # D 判定: Cypher 用 CD/XC, 其餘用 AD/XA (2026-08-26 對齊 Pine reees)
            r_d_check = r_cdxc if pname=='Cypher' else r_adxa
            if not ok(r_d_check, pd['D']): continue
            # [WARN] 結構方向保證 (2026-08-26): D 落點須符合形態類型
            #   AD/XA<1(回撤型 Gartley/Bat): D 在 X 內(看漲 D>X, 看跌 D<X)
            #   AD/XA>1(延伸型 Butterfly/Crab/Cypher/Shark): D 破 X(看漲 D<X, 看跌 D>X)
            #   排除「比例湊對但 D 未落在形態方向側」的假命中(如 2377 Gartley D低於X)。
            if r_d_check < 1.0:
                if not ((direction=='bullish' and xp < dp < ap) or (direction=='bearish' and ap < dp < xp)):
                    continue
            else:
                if not ((direction=='bullish' and dp < xp) or (direction=='bearish' and dp > xp)):
                    continue
            res.append({"pattern":pname,"direction":direction,
                "X":xi,"A":ai,"B":bi,"C":ci,"D":di,
                "points": [(xi, round(xp, 2)), (ai, round(ap, 2)), (bi, round(bp, 2)), (ci, round(cp, 2)), (di, round(dp, 2))],
                "prz":round(dp,2),
                "note":f"{pname}({'看漲' if direction=='bullish' else '看跌'}) D={round(dp,2)}",
                "ratios":{"AB":round(r_ab,2),"BC":round(r_bc,2),"CD":round(r_cd,2),
                           "AD/XA":round(r_adxa,2),"CD/XC":round(r_cdxc,2)}})
    return res


def _trend_at(closes, idx, fast=50, slow=200):
    """在 idx 時點的主趨勢方向(結構方向過濾, 2026-08-26 實盤校準)。
    用 MA(fast) vs MA(slow) 在 idx(閉口)的位置。回傳 'up'/'down'/None(資料不足)。"""
    if idx < slow or idx >= len(closes):
        return None
    seg = closes[:idx+1]
    ma_f = sum(seg[-fast:]) / fast
    ma_s = sum(seg[-slow:]) / slow
    if ma_f > ma_s: return 'up'
    if ma_f < ma_s: return 'down'
    return None


def _score_harmonic(pname, direction, xp, ap, bp, cp, dp=None, x_i=None, a_i=None, b_i=None, c_i=None, d_i=None,
                    tolerance=0.10):
    """Pine(reees) 四組件百分制評分 (2026-08-26 深度對齊說明頁)。
    (1) Retracement % Accuracy: 各段回撤距理論費波值的接近度
    (2) PRZ Level Confluence: 最近 XA/BC 層級靠近度 ÷ PRZ 總高度
    (3) Point D / PRZ Confluence: D 到最近層級靠近度 ÷ PRZ 高度 (無 D(不完整)則用 potential)
    (4) Leg Length Symmetry: 各腿 bar 數對稱度 (需 index)
    回傳 {score0_1, retr, prz_conf, d_conf, sym} (各 0~1, score 為加權平均, Pine預設四等權)。
    """
    pd = PATTERN_RATIOS[pname]['bullish' if direction == 'bullish' else 'bearish']
    xa = abs(ap - xp) or 1e-9
    ab = abs(bp - ap) or 1e-9
    bc = abs(cp - bp) or 1e-9
    # (1) Retracement Accuracy: AB/XA, BC/AB 距理論中心的比例誤差(反比)
    r_ab = ab / xa if xa else 0.0
    r_bc = bc / ab if ab else 0.0
    mid_ab = 0.5 * (0.382 + 0.886)   # 標準 AB 區間中心
    mid_bc = 0.5 * (pd['BC'][0] + pd['BC'][1])
    err = abs(r_ab - mid_ab) / mid_ab + abs(r_bc - mid_bc) / mid_bc
    retr = max(0.0, 1.0 - err / 2.0)   # 誤差越大分越低
    # PRZ 層級(用 XA+BC 兩源, 與 harmonix_trade_sim 同)
    lvls = []
    # 2026-09-29 修復(debug-deep9): XA 回撤位應從 A 起算(落在 X~A 之間) — 舊碼從 X 起算
    #   得到的是 1.618/1.786 延伸位, 教科書 D 點(貼 X 的 0.786)被評低分。
    for r in (0.618, 0.786):
        lvls.append(ap - xa * r if direction == 'bullish' else ap + xa * r)
    for r in (1.272, 1.618):
        lvls.append(cp - bc * r if direction == 'bullish' else cp + bc * r)
    lvls = sorted(lvls)
    if len(lvls) >= 2:
        gap = min(abs(lvls[i+1] - lvls[i]) for i in range(len(lvls)-1))
        total_h = (lvls[-1] - lvls[0]) or 1e-9
        prz_conf = max(0.0, 1.0 - gap / total_h)   # 最近層級越近分越高
        band_lo, band_hi = lvls[0], lvls[-1]
    else:
        prz_conf = 0.0; band_lo, band_hi = ap, xp
    # (3) D / PRZ confluence
    if dp is not None:
        d_ref = dp
    else:
        # 不完整形態: 用 C 之後方向延伸(看漲取pot，此處用入参 dp 的 caller 供 potential)
        d_ref = dp if dp is not None else (cp - bc * 1.618 if direction == 'bullish' else cp + bc * 1.618)
    band_h = (band_hi - band_lo) or 1e-9
    if band_lo <= d_ref <= band_hi:
        d_conf = 1.0
    else:
        d_gap = min(abs(d_ref-band_lo), abs(d_ref-band_hi))
        d_conf = max(0.0, 1.0 - d_gap / band_h)
    # (4) Leg length symmetry (需 index; 無則中性 0.5)
    if all(x is not None for x in (x_i, a_i, b_i, c_i, d_i)):
        legs = [a_i-x_i, b_i-a_i, c_i-b_i, (d_i-c_i if d_i else 1)]
        legs = [max(1, x) for x in legs]
        avg = sum(legs)/len(legs); mx = max(legs); mn = min(legs)
        sym = max(0.0, 1.0 - (mx-mn)/avg) if avg else 0.5
    else:
        sym = 0.5
    score = (retr + prz_conf + d_conf + sym) / 4.0   # 四等權(Pine 可調, 預設等權)
    return {'score': round(score, 3), 'retr': round(retr, 3), 'prz_conf': round(prz_conf, 3),
            'd_conf': round(d_conf, 3), 'sym': round(sym, 3)}



def detect_incomplete(highs, lows, closes, tolerance=0.05, window=5, span=200, tail_min=3):
    """偵測「不完整/潛在」和諧形態(Pine Potential 風格, 2026-08-26 實盤校準)。
    只驗 XABC(AB/XA + BC/AB 比例合理落在Gartley/Bat/Butterfly/Crab 任一), D 尚未確認。
    potential_D 用「C 之後到目前為止的最大延伸極值」(看漲=最低/看跌=最高)當候選。
    回傳 list[dict]: {pattern_candidate, direction, X,A,B,C(idx/price), potential_D(idx/price), status='incomplete'}。
    用途: 視覺輔助標記 — 標出「這裡可能在形成和諧, 潛在 D 落在哪」, 非進場訊號。
    """
    n = len(highs)
    zz = _zigzag(highs[-span:], lows[-span:], window)
    if len(zz) < 4:
        return []
    res = []
    base_off = max(0, n - span)
    candidates = []
    for i in range(len(zz) - 3):
        xi, xp, xh = zz[i]
        ai, ap, ah = zz[i+1]
        bi, bp, bh = zz[i+2]
        ci, cp, ch = zz[i+3]
        xa = abs(ap - xp) or 1e-9
        ab = abs(bp - ap) or 1e-9
        bc = abs(cp - bp) or 1e-9
        if min(xa, ab, bc) <= 0:
            continue
        r_ab = ab / xa
        r_bc = bc / ab
        direction = 'bullish' if ap > xp else 'bearish'
        # 方向正確性(看漲: A>X 且 C比B低(次高回檔); 看跌: A<X(下跌段) 且 C比B高(次低反彈))
        dir_ok = (direction == 'bullish' and ap > xp and cp < bp) or \
                 (direction == 'bearish' and ap < xp and cp > bp)
        for pname, pdat in PATTERN_RATIOS.items():
            pd = pdat['bullish' if direction == 'bullish' else 'bearish']
            lo_bc, hi_bc = pd['BC']
            if lo_bc*(1-tolerance) <= r_bc <= hi_bc*(1+tolerance):
                # 分層(2026-08-26 實盤校準 Quality Tiers):
                #   Lv1: 僅 BC 符合
                #   Lv2: BC + AB/XA 符合(標準 AB∈0.382~0.886, 容許 ~15%)
                #   Lv3: Lv2 + 方向正確 + C 後 ≥5 根延伸
                conf = 'Lv.1'
                if 0.382*(1-0.15) <= r_ab <= 0.886*(1+0.15):
                    conf = 'Lv.2'
                # C 後延伸長度
                ext = n - 1 - (ci + base_off)
                if conf == 'Lv.2' and dir_ok and ext >= 5:
                    conf = 'Lv.3'
                # 主趨勢過濾器(2026-08-26 實盤校準): 結構方向 vs 趨勢方向
                #   一致 → 維持層級; 不一致 → 降一級, 標示不一致
                trend = _trend_at(closes, ci + base_off)
                str_dir = 'up' if direction == 'bullish' else 'down'
                trend_ok = (trend is None) or (trend == str_dir)
                if not trend_ok and conf == 'Lv.3':
                    conf = 'Lv.2'
                elif not trend_ok and conf == 'Lv.2':
                    conf = 'Lv.1'
                candidates.append({
                    'pattern_candidate': pname, 'direction': direction,
                    'X': xi + base_off, 'A': ai + base_off, 'B': bi + base_off, 'C': ci + base_off,
                    '_xp': xp, '_ap': ap, '_bp': bp, '_cp': cp,
                    'r_ab': round(r_ab, 2), 'r_bc': round(r_bc, 2),
                    'C_idx_local': ci + base_off, 'confidence': conf,
                    'trend': trend, 'trend_ok': trend_ok,
                    # 2026-08-26 Pine 四組件百分制評分(深度對齊)
                    'score': _score_harmonic(pname, direction, xp, ap, bp, cp,
                                             dp=None, x_i=xi, a_i=ai, b_i=bi, c_i=ci),
                })
                break
    if not candidates:
        return []
    # C 最新者優先; 同 C 時取 Lv 最高者
    cand = max(candidates, key=lambda c: (c['C_idx_local'],
              {'Lv.3': 3, 'Lv.2': 2, 'Lv.1': 1}.get(c['confidence'], 0)))
    xp, ap, bp, cp = cand['_xp'], cand['_ap'], cand['_bp'], cand['_cp']
    bullish = cand['direction'] == 'bullish'
    c_gi = cand['C_idx_local']
    # C-3 fix: 潛在 D 點 (PRZ) 應依賴形態標準斐波那契目標位推算，而非用 tail 區間已發生的歷史極值 (前視偏差)
    xa = abs(ap - xp)
    pd = PATTERN_RATIOS.get(cand.get('pattern') or cand.get('pattern_candidate'), {}).get(cand['direction'], {})
    d_ratio = (pd.get('D', (0.786, 0.786))[0] + pd.get('D', (0.786, 0.786))[1]) / 2.0
    if bullish:
        pot_d = xp - xa * (d_ratio - 1.0) if d_ratio > 1.0 else (xp + xa * (1.0 - d_ratio))
    else:
        pot_d = xp + xa * (d_ratio - 1.0) if d_ratio > 1.0 else (xp - xa * (1.0 - d_ratio))
    cand['potential_D'] = round(pot_d, 2)
    cand['potential_D_idx'] = c_gi
    cand['status'] = 'incomplete'
    res.append(cand)
    return res


def analyze(highs, lows, closes):
    """整合入口: 回傳人類可讀的和諧形態摘要字串(無則空)"""
    pats=detect_harmonic(highs, lows, closes)
    if not pats: return ""
    s=""
    for p in pats[:2]:
        s+=f"  [和諧形態] {p['note']} | D反轉區≈{p['prz']} | 比例AB{p['ratios']['AB']} BC{p['ratios']['BC']} CD{p['ratios']['CD']}"
        s+="\n"
    s+="  (和諧形態供參考, D為潛在反轉區/進場參考, 需次根K/莊家確認)"
    return s

if __name__=="__main__":
    if len(sys.argv)<2:
        print("用法: python3 harmonic.py 3034.TW"); sys.exit(1)
    sym=sys.argv[1]
    d,o,h,l,c,v=ta.fetch_ohlcv(sym)
    hc=ta.clean(h); lc=ta.clean(l); cc=ta.clean(c)
    out=analyze(hc, lc, cc)
    print(f"{sym} 和諧形態:")
    print(out if out else "  (未偵測到明顯和諧形態)")


# 向後相容別名導出
detect_harmonic_patterns = detect_harmonic
