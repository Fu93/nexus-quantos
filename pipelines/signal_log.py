#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / signal_log.py
「信號日誌 + 前向驗證」— 自動記錄 pipeline 選出的候選信號，供週五驗證。

量化規範(14:51)：不回測，改「前向驗證」。系統每天自動記錄信號，
每週五收盤後統計「上週選出的股票表現如何」回報量化規範。

record_signals(candidates, regime): 每天 pipeline 完成後呼叫, 存入 signals.db
  candidates = stage5 通過最終檢查的台股決策卡

weekly_stats(): 計算上週記錄信號的驗證統計(觸及進場區/反彈/破損/盈虧比)

DB: data/signals.db
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, sqlite3, json
from datetime import datetime, timedelta
from core.db_helper import get_db_connection

BASE=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB=os.path.join(BASE,"data","signals.db")
_weekday_checked=False

def _init():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    con = get_db_connection(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS signals (
        record_date TEXT, code TEXT, sym TEXT, score REAL,
        entry_low REAL, entry_high REAL, stop REAL, target1 REAL,
        close REAL, regime TEXT, features_json TEXT)""")
    # 無損遷移: 舊表若無 features_json 則自動新增欄位
    cols = [r[1] for r in con.execute("PRAGMA table_info(signals)").fetchall()]
    if "features_json" not in cols:
        try:
            con.execute("ALTER TABLE signals ADD COLUMN features_json TEXT")
        except Exception:
            pass
    con.execute("CREATE INDEX IF NOT EXISTS idx_signals_date_code ON signals (record_date DESC, code)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_signals_code ON signals (code, record_date DESC)")
    con.commit()
    return con

def _extract_features(c):
    """自 candidate 或 card 中提取全量多維特徵向量 (Feature Vector)"""
    feat = {}
    card = c.get('card')
    if card:
        feat["confidence"] = round(card.confidence, 1)
        feat["action"] = card.action
        feat["regime"] = card.regime.value if hasattr(card.regime, 'value') else str(card.regime)
        feat["staged_entry"] = card.staged_entry
        feat["staged_exit"] = card.staged_exit
        feat["rr_limit"] = card.rr_limit
        feat["rr_market"] = card.rr_market
        if card.raw_data:
            rd = card.raw_data
            feat["base_score"] = rd.get("base_score")
            feat["fscore"] = rd.get("fscore")
            feat["sub_pillar_formulas"] = rd.get("sub_pillar_formulas")
            feat["penalties"] = rd.get("penalties")
            feat["fair_price"] = rd.get("fair_price")
            feat["fair_bull"] = rd.get("fair_bull")
            feat["fair_bear"] = rd.get("fair_bear")
            feat["plan_status"] = rd.get("plan_status")
            feat["plan"] = rd.get("plan")
            feat["data_date"] = rd.get("data_date")
            feat["trailing_stop"] = rd.get("trailing_stop")
        if card.dimensions:
            feat["dimensions_summary"] = [
                {"name": d.get("name"), "score": d.get("score"), "summary": d.get("desc", "").split("\n")[0]}
                for d in card.dimensions
            ]
    elif c.get('raw_data') or c.get('features'):
        feat = c.get('raw_data') or c.get('features')
    return json.dumps(feat, ensure_ascii=False, allow_nan=False) if feat else None

def record_signals(candidates, regime="?", *, session=None):
    """Keep the first approved observation per symbol, close and regime.

    Read prices from the final card, never from an earlier stage's copied zone.
    SQLite's writer lock serializes simultaneous scheduled and manual scans.
    """
    from contextlib import closing
    from core.decision_policy import last_closed_session, scan_rejection

    day = session or last_closed_session()
    rows = []
    for item in candidates:
        card = item.get("card")
        code = item.get("code")
        if (not code or item.get("engine_ok") is False or item.get("entry_allowed") is not True
                or scan_rejection(card, day, code=code)):
            continue
        rows.append((day, code, code + card.raw_data["board"], card.confidence,
                     *card.entry_range, card.stop_loss, card.take_profit, card.price,
                     regime, _extract_features(item)))
    if not rows:
        return 0
    with closing(_init()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        count = 0
        for row in rows:
            cursor = con.execute(
                """INSERT INTO signals (record_date, code, sym, score, entry_low, entry_high,
                                        stop, target1, close, regime, features_json)
                   SELECT ?,?,?,?,?,?,?,?,?,?,? WHERE NOT EXISTS
                       (SELECT 1 FROM signals WHERE record_date=? AND code=? AND regime=?)""",
                (*row, row[0], row[1], regime),
            )
            count += cursor.rowcount
    return count


def load_signals(since=None):
    """載入信號(可指定起始日期)。回傳 list[dict]"""
    con = _init()
    cols = ['record_date','code','sym','score','entry_low','entry_high','stop','target1','close','regime','features_json']
    cur_cols = [r[1] for r in con.execute("PRAGMA table_info(signals)").fetchall()]
    use_cols = [c for c in cols if c in cur_cols]
    col_str = ", ".join(use_cols)
    if since:
        rows = con.execute(f"SELECT {col_str} FROM signals WHERE record_date>=? ORDER BY record_date", (since,)).fetchall()
    else:
        rows = con.execute(f"SELECT {col_str} FROM signals ORDER BY record_date").fetchall()
    con.close()
    return [dict(zip(use_cols, r)) for r in rows]

def _date_after_kbars(dates, t_str, n):
    """回傳記錄日 t_str「之後」(不含當日) 的 n 根日K索引範圍。

    2026-09-30 修復(debug-deep11): 原寫 `>= t` → 第一根就是記錄日自己。進場區/止損都是
    用記錄日收盤算出來的, 該根盤中「觸及進場區」可能發生在訊號存在之前 → 觸及率/反彈率
    被一根不存在的委託灌水。改成嚴格 `> t`, 與 forward_validate.py:93 的
    `t_ms < k["ts_ms"]`、research/backtests/tw_forward_validate.py:91 的 `dates[start+1:]`
    同一口徑。副作用: 記錄當天與尚未滿 3 根的訊號不可評估 (呼叫端須同步扣分母)。
    """
    try:
        t=datetime.strptime(t_str,"%Y-%m-%d").date()
    except Exception:
        return None
    idx=[i for i,d in enumerate(dates) if datetime.strptime(str(d),"%Y-%m-%d").date()>t]
    if not idx: return None
    return list(range(idx[0], min(idx[0]+n, len(dates))))


def weekly_stats(regime=None):
    """統計近 7 天記錄的信號驗證。regime 可指定 'stock'/'crypto' 分開統計。回傳 dict
    [WARN] 2026-08-17 修正: 改用 record_date 對齊「記錄日後 N 根」日K, 不再用「最近 N 根」→ 修時序錯位"""
    since=(datetime.now()-timedelta(days=6)).strftime("%Y-%m-%d")
    sigs=[s for s in load_signals(since) if s.get('entry_low')]
    if regime: sigs=[s for s in sigs if s.get('regime')==regime]
    if not sigs:
        return {"n":0,"since":since}
    import tw_technical as ta
    n=len(sigs); evaluated=0; touched=0; bounced=0; stopped=0; total_rr_num=0; total_rr=0; avg_ret=[]
    for s in sigs:
        try:
            dates,o,h,l,c,v=ta.fetch_ohlcv(s['sym'])
            lo=ta.clean(l); c_=ta.clean(c)
            # [WARN] 修正: 用「記錄日後 LOOKBACK 根」而非「最近 LOOKBACK 根」
            idx=_date_after_kbars(dates, s['record_date'], 6)
            if not idx or len(idx)<3:
                # 2026-09-30 修復(debug-deep11): 記錄日當天/近根的訊號還沒有「記錄日之後」的
                # K棒可驗證 → 不可評估。分母必須同步扣除, 否則觸及率被未驗證樣本灌水。
                continue
            evaluated+=1
            recent_lo=min(lo[i] for i in idx)   # 記錄日後最低
            recent_hi=max(c_[i] for i in idx)
            entry_low=s['entry_low']; entry_high=s['entry_high']; stop=s['stop'] or 0
            score_val = s.get('score') or 0
            # 觸及進場區: 強勢股 (score>=70) 啟用雙階梯 Tier1 淺回踩 (1.5% 容差) 避免踏空
            entry_upper = entry_high * 1.015 if score_val >= 70 else entry_high
            hit = recent_lo<=entry_upper and recent_hi>=entry_low
            touched+=hit
            if hit:
                # 進場價: 嚴格不利撮合，唯有最低價確實跌至中點時方能以中點成交，否則以進場區上緣成交
                mid_p = (entry_low + entry_high) / 2
                entry = mid_p if recent_lo <= mid_p else entry_high
                # 跌破止損?
                if recent_lo<stop:
                    stopped+=1
                    rr=-(entry-stop)/((entry_high-entry_low) or max(entry*0.01, 0.01))*0.5  # 簡化
                else:
                    bounced+=1
                    rr=(recent_hi-entry)/((entry-entry_low) or max(entry*0.01, 0.01))
                    avg_ret.append((c_[idx[-1]]/entry-1)*100 if entry else 0)
                total_rr+=rr; total_rr_num+=1
        except Exception:
            pass
    stats={"n":n,"evaluated":evaluated,"touched":touched,"bounced":bounced,"stopped":stopped,
           "touch_rate":round(touched/evaluated*100,1) if evaluated else 0,
           "bounce_rate":round(bounced/touched*100,1) if touched else 0,
           "stop_rate":round(stopped/evaluated*100,1) if evaluated else 0,
           "avg_rr":round(total_rr/total_rr_num,2) if total_rr_num else None,
           "avg_ret":round(sum(avg_ret)/len(avg_ret),2) if avg_ret else None}
    return stats


def track_recent_signals(days=5, limit=10, regimes=None):
    """追蹤過去 days 天記錄的股票信號, 比對「今日現價」是否到/接近進場區。
    （系統規格 2026-08-18: 台股每日推送順便追蹤過去信號是否到進場點）
    regimes: tuple 過濾特定體制，傳入 None（預設）表示不過濾（追蹤所有體制信號）。
    回傳 dict:
      {"n":總信號數, "at_zone":[信號已跌入進場區],
       "near_zone":[接近進場區(距上緣<3%)], "stopped":[已跌破止損],
       "waiting":[仍在進場區上方等回撤], "errors":失敗數}
    """
    since=(datetime.now()-timedelta(days=days)).strftime("%Y-%m-%d")
    sigs=[s for s in load_signals(since)
          if s.get('entry_low') is not None and s.get('entry_high') is not None
          and (not regimes or s.get('regime') in regimes)]
    # 抓今日現價
    import tw_technical as ta
    out={"n":len(sigs),"at_zone":[],"near_zone":[],"stopped":[],"waiting":[]}
    err=0
    for s in sigs[-limit:]:  # 最多處理最近 limit 檔
        try:
            sym = s.get('sym')
            if not sym:
                # 2026-09-29 修復(debug-deep9): 板別改用權威 registry 並加雙板後備 —
                #   舊啟發式('6','8','9'→.TWO)把 6415/6409/6669/6533/6770(上市例外)與
                #   5字頭上櫃(如5288)全部猜錯 → fetch 失敗 → 該訊號被 except 靜默剔除追蹤。
                from core.board_registry import guess_board
                _code = str(s['code'])
                sym = _code + guess_board(_code)
            dates,o,h,l,c,v = ta.fetch_ohlcv(sym)
            if not (c and ta.clean(c)):
                # 雙板後備: 主猜板失敗時換另一板再試一次 (僅台股)
                if '-' not in sym and ('.' in sym):  # 排除加密貨幣符號如 BTC-USD
                    alt = (sym[:-3] + (".TW" if sym.endswith(".TWO") else ".TWO"))
                    dates,o,h,l,c,v = ta.fetch_ohlcv(alt)
            c = ta.clean(c)
            if not c: raise ValueError("no data")
            px = c[-1]
            el, eh, st = s['entry_low'], s['entry_high'], (s.get('stop') or 0)
            entry_mid = (el+eh)/2 if eh>el else el
            item={"record_date":s['record_date'],"code":s['code'],"sym":sym,
                  "price":round(px,2),"entry_low":el,"entry_high":eh,"stop":st,
                  "gap_pct":round((px-entry_mid)/entry_mid*100,1) if entry_mid else 0}
            if st and px < st:
                out['stopped'].append(item)
            elif px <= eh:
                out['at_zone'].append(item)
            elif px <= eh*1.03:
                out['near_zone'].append(item)
            else:
                out['waiting'].append(item)
        except Exception:
            err+=1
    out['errors']=err
    return out


if __name__=="__main__":
    pass
