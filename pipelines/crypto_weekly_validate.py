#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / crypto_weekly_validate.py
加密前向驗證每週回報 (純 Python, 不經 LLM, 不吃 deepseek)
================================================================
取代原先 OpenClaw agentTurn job。跑 forward_validate 統計 + 組 LINE 文字。

用法: python3 crypto_weekly_validate.py
系統排程: 週五 18:00 (Windows: run_weekly_validate.bat → cron_runner.py weekly)
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, datetime

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
import urllib.request, json
from core.db_helper import get_db_connection

# [瞬態]2026-08-18: 逐筆 fix-v2 信號結算(浮動/已平倉), 供週報與追蹤
def _dedup(rows):
    """獨立性去重(2026-08-23 統一鍵D): 同幣+同方向+同進場區+同日期 保留最新一筆。
    移除『同日內同幣同向同進場區、僅時點不同的掃描重複灌水』；
    保留『跨日的獨立決策訊號』(不去重過度, 避免喪失獨立決策點)。"""
    seen = {}
    for r in sorted(rows, key=lambda x: x['ts'], reverse=True):
        key = (r['symbol'], r['direction'],
               round(r.get('entry_low') or 0, 4), round(r.get('entry_high') or 0, 4),
               r['ts'][:10])  # 含日期: 跨日同價位仍算獨立決策
        if key not in seen: seen[key] = r
    return list(seen.values())


def settlement_details():
    """回傳 [(幣,方向,進場中點,現價,浮動%,狀態,訊號ts)] 依目前價格與 stop/target 判定。
    2026-08-23 修正(量化規範抓「持有中+48%很怪」): 未觸發=等回檔沒等到→無持倉→不該有浮盈。
    只有 validate_signal 回「持有中」(已觸發、未到TP/SL)才計浮盈;
    未觸發/資料不足 標為「未觸發」亦不計入持有中平均。
    2026-08-23 22:15 量化規範: 回傳帶訊號ts, 供週報顯示「最新成交5筆+訊號時間」。"""
    import sqlite3, forward_validate as fv
    db=os.path.join(BASE,'data','crypto_signals.db')
    try:
        con=get_db_connection(db); con.row_factory=sqlite3.Row
        rows=[dict(r) for r in con.execute("SELECT * FROM crypto_sig WHERE gen_ver='fix-v2' ORDER BY ts").fetchall()]
        con.close()
        rows=_dedup(rows)  # 2026-08-18: 同幣同向去重, 避免重複灌水
    except Exception:
        return []
    _cache={}
    def cur(sym):
        if sym in _cache: return _cache[sym]
        try:
            u=f"https://api.binance.com/api/v3/ticker/price?symbol={sym}"
            # 2026-09-29 修復(debug-deep7): with 包裹 — deep5 同類 socket 洩漏修復的漏網之魚,
            #   對每個持有中訊號逐一呼叫, HTTPError/逾時例外路徑不關連線。
            with urllib.request.urlopen(u,timeout=8) as _r:
                _cache[sym]=float(json.load(_r)['price'])
        except Exception:
            _cache[sym]=None
        return _cache[sym]
    out=[]
    for r in rows:
        res=fv.validate_signal(r)  # 用 ts 對齊判定已平倉/持有/未觸發
        d=r['direction']; ts=r['ts']
        outcome=res.get('result','未觸發')
        # 2026-09-27 修復: 保本/時間止損都是「已實現出場」, 原漏列會掉進下方持有中分支誤估浮盈
        if outcome in ('達標','止損','到期','保本','時間止損'):
            # 已平倉使用 validate_signal 算好的報酬, e 為佔位(eth_long 無進場區)
            out.append((r['symbol'],d,0.0,None,res.get('ret_pct',0),outcome,ts))
            continue
        if outcome=='未觸發':
            # 未觸發=等回檔/等反彈未成交, 無持倉, 不給浮盈
            out.append((r['symbol'],d,0.0,None,0.0,'未觸發',ts))
            continue
        if outcome=='資料不足':
            # 2026-09-18 修復: validate_signal 的信號太新/無K線/缺進場 皆為「資料不足」,
            # 不得落入下方持有中分支(會拿殘缺 entry 估浮盈)。明確獨立標記。
            out.append((r['symbol'],d,0.0,None,0.0,'資料不足',ts))
            continue
        # 此處僅剩「持有中」(已觸發、7天窗口未滿且未觸 TP/SL)。
        # 2026-09-18 修復: 歷史髒資料 entry 可能為 None/退化(一律非零),
        # 直接相加會 TypeError 拖垮整份明細; 有缺欄視為資料不足不估浮盈。
        lo, hi = r.get('entry_low'), r.get('entry_high')
        if not lo or not hi or not (hi > lo):
            out.append((r['symbol'], d, 0.0, None, 0.0, '資料不足', ts))
            continue
        e = (lo + hi) / 2.0
        # 真正的「持有中」(已觸發未 TP/SL) 才用現價算浮盈
        p=cur(r['symbol'])
        if not p:
            out.append((r['symbol'],d,e,None,0.0,'資料不足',ts))
            continue
        pnl=(p/e-1)*100 if d=='long' else (1-p/e)*100
        out.append((r['symbol'],d,e,p,round(pnl,2),'持有中',ts))
    return out

def notify_line(text):
    try:
        import crypto_futures as cf
        return cf.notify_line(text)
    except Exception as e:
        print(f"LINE推送失敗: {e}")
        return False

def fmt_num(v, suffix="", dec=2):
    if v is None: return "N/A"
    return f"{v:.{dec}f}{suffix}"

def main():
    now=datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    import forward_validate as fv
    st=fv.quick_stats()
    n=st.get('n',0); closed=st.get('closed',0); wins=st.get('wins',0); losses=st.get('losses',0)
    exp=st.get('expectancy'); pf=st.get('pf'); wr=st.get('wr'); note=st.get('note','')
    lines=[f"[{now}] 加密前向驗證週報"]
    lines.append(f"可信信號(去重後): {n}筆 | 已平倉: {closed}筆 (達標{wins}/止損{losses})")
    # 誠實口徑(2026-08-23 量化規範): 同時呈現『已結算勝率』與『訊號整體勝率』
    # 已結算勝率 = 已成交單實際結果; 訊號整體勝率 = 含未觸發(真實可交易勝率)
    wv=st.get('untouched_rate') if 'untouched_rate' in st else None
    lines.append(f"已結算勝率 {fmt_num(wr,'%')} (已成交{closed}筆中)")
    # 2026-09-27: 毛料(未扣成本)/淨料(已扣成本)兩套口徑並陳(strategy profile 結算才有意義)
    _gross=st.get('gross') or {}; _net=st.get('net') or {}
    if _net.get('expectancy') is not None and _gross.get('expectancy') is not None:
        lines.append(f"淨口徑(已扣成本): 期望{_net['expectancy']:+.2f}%/筆 PF {fmt_num(_net['pf'])} 勝率{fmt_num(_net['wr'],'%')} | 毛口徑(未扣成本): 期望{_gross['expectancy']:+.2f}%/筆 PF {fmt_num(_gross['pf'])} 勝率{fmt_num(_gross['wr'],'%')}")
    if wv is not None:
        # 2026-09-29 修復(debug-deep7): 原近似 wr×(1-未觸發率) 把「持有中/資料不足」都當成
        #   會結算 → 只要存在此類樣本輸出值恆高估。正確恆等式: wr × (已結算/總信號)。
        _n=st.get('n') or 0
        _closed_ratio=((st.get('closed') or 0)/_n) if _n else 0.0
        lines.append(f"[WARN] 訊號整體勝率(含未觸發)約 {fmt_num(wr*_closed_ratio,'%')} | 未觸發率 {fmt_num(wv*100,'%')} — 未觸發≠虧損, 但會錯過行情")
    # 文案修正(2026-09-18): note 已含「樣本N筆(...)」, 不再重複包裝
    if closed>=100:
        lines.append(f"[OK] {note} — 可開始參考")
    elif closed>=30:
        lines.append(f"[中立] {note}, 初步觀察(勿實盤)")
    else:
        lines.append(f"[WARN] {note}, '不可信', 持續累積中")
    # 分方向
    import sqlite3
    db=os.path.join(BASE,'data','crypto_signals.db')
    try:
        con=get_db_connection(db); con.row_factory=sqlite3.Row
        rows=[dict(r) for r in con.execute("SELECT * FROM crypto_sig WHERE gen_ver='fix-v2' ORDER BY ts").fetchall()]
        con.close()
        rows=_dedup(rows)  # 2026-08-18: 同幣同向去重
        from collections import Counter
        d=Counter(r['direction'] for r in rows)
        lines.append(f"fix-v2乾淨樣本: {len(rows)}筆 (多{d.get('long',0)}/空{d.get('short',0)}/ratio{d.get('eth_long',0)})")
        lines.append("── 最新成交5筆(含訊號時間) ──")
        det=settlement_details()
        if not det:
            lines.append("  (無 fix-v2 信號或抓不到現價)")
        # 已成交(達標/止損/到期/保本/時間止損)按訊號時間排序, 取最新5筆 (2026-09-27 併入保本/時間止損)
        closed_sorted=sorted([x for x in det if x[5] in ('達標','止損','到期','保本','時間止損')], key=lambda x:x[6], reverse=True)[:5]
        untrig=[x for x in det if x[5]=='未觸發']
        holds=[x for x in det if x[5]=='持有中']
        for sym,d,e,p,pnl,st,ts in closed_sorted:
            arrow='[多]' if pnl>=0 else '[空]'
            lines.append(f"  {arrow}[{ts[5:]}] {sym.replace('USDT','')}{'多' if d=='long' else '空'} {st} {pnl:+.2f}%")
        if holds:
            tot=sum(x[4] for x in holds)
            lines.append(f"  持有中: {len(holds)}筆 平均浮動{tot/len(holds):+.2f}%")
        if untrig:
            lines.append(f"  [中立] 未觸發(等回檔未成交): {len(untrig)}筆 — 不計浮盈")
    except Exception as e:
        lines.append(f"  [WARN] 成交明細載入失敗: {type(e).__name__}: {e}")
    msg="\n".join(lines)
    print(msg)
    notify_line(msg)
    return 0

if __name__=="__main__":
    sys.exit(main())
