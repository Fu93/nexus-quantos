#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / forward_validate.py
「加密前向驗證」— 驗證 crypto_signals.db 信號後續實際走勢。

規則(量化規範 2026-08-13 18:41, 統計口徑固定, 確保數據可比):
  - 持有周期: 24 小時(=6根4h K線), 超過未定則以期末價計算
  - 觸發條件: 做多需低點進進場區 / 做空需高點觸進場區 → 視為觸發(可成交)
  - 觸發後: 先觸止損→虧損; 先觸止盈→達標; 24h內皆未觸→以期末價計
  - 未觸發: 另計「未觸發率」(<70%才是合理進場區)

[WARN] 2026-08-17 修正(重要): 之前用「最近6根4h」當持有窗口是時序錯位(忽略每筆信號 ts),
   已證實 25%信號結果被污染。現改為用每筆信號真實 ts 對齊「信號後24h」的K棒(Binance帶時間戳)。

用法:
  python3 forward_validate.py            # 驗證所有可驗證信號(信號+24h已過)
  python3 forward_validate.py --hours 24 # 只看≥24小時前產生的信號
  python3 forward_validate.py --resettle # 忽略歷史保護截止線, 全量以 SETTLE_PROFILE 重算(預設不開)

[2026-09-27] 結算口徑統一(SETTLE_PROFILE):
  舊口徑(legacy)=7天窗口+單一TP+不扣成本, 與實際策略口徑錯位 → 儀表板/ML標籤量測的不是實際策略。
  新口徑(strategy, 預設)=16h時間止損(_TIME_STOP_BARS=4) + 三階止盈(TP1 50%/TP2 30%/Runner 20%
  Chandelier n=22 mult=2.5) + TP1後移保本 + 1.5R保本棘輪 + 扣成本(進/出場maker+滑點+資金費)。
  歷史保護: 訊號 ts 早於 SETTLE_PROFILE_CUTOFF 者一律沿用 legacy 口徑(不重算覆寫歷史已結算),
  之後的訊號才套用 SETTLE_PROFILE; --resettle 可強制全量重算。輸出加欄位不刪欄位
  (gross_ret_pct/net_ret_pct/exit_reason/exit_detail/cost_pct), quick_stats 同時提供 gross/net 兩套統計。
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, sqlite3, json, time, urllib.request
from datetime import datetime, timedelta

pwd=os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, pwd)
sys.path.insert(0, os.path.dirname(pwd))
import crypto_futures as cf
import core.market_time as mt   # 2026-09-28 時區釘住: 訊號ts解析統一 London 語義(見 core/market_time.py)
from core.db_helper import get_db_connection

DB=os.path.join(os.path.dirname(pwd),"data","crypto_signals.db")
HOLD_4H=6          # (已棄用) 早期硬性24h窗口, 改為無限期觸到+7天上限
MAX_HOLD_H=168      # 2026-08-20 量化規範驗證定案: 最長持有上限 7天(168h) — 暫擕回, 見 MIN_BARS 衝突(2026-08-21)
SETTLE_INTERVAL="1h"  # 2026-08-20 粒度研究定案: 結算判定改用 1h (4h 高/低有 intrabar 50:50 歧義)
SETTLE_BARS_PER_DAY=24
MIN_BARS=24         # 至少需 24根1h(=24h) 才能評「未定」, 否則標「資料不足」(原4h需4根=16h)
ETHBTC_HOLD_DAYS=20  # ETH/BTC比率反轉: 觸發後持20天(研究結論, t~2.8)
UA={'User-Agent':'Mozilla/5.0'}
_CACHE={}          # ts對齊用: {(bsym,interval): [kline dicts帶ts_ms]}

# ── 2026-09-27 結算 profile 開關(統一驗證口徑與實際策略) ──
# 'strategy'=實際策略口徑(預設) / 'legacy'=舊驗證口徑(7天+單一TP+不扣成本, 供A/B對照)
SETTLE_PROFILE=os.environ.get('SETTLE_PROFILE','strategy').strip().lower()
if SETTLE_PROFILE not in ('strategy','legacy'): SETTLE_PROFILE='strategy'
# 歷史保護截止線: 訊號 ts 早於此 → 一律 legacy(保護歷史已結算口徑不被重算覆寫); 可環境變數覆寫
SETTLE_PROFILE_CUTOFF=os.environ.get('SETTLE_PROFILE_CUTOFF','2026-09-27 00:00')
# strategy 口徑參數(對齊 crypto_futures.py, 該檔由另一 agent 維護中 → 用 getattr 取值+字面預設備援)
_STRAT_TIME_STOP_H=int(os.environ.get('STRAT_TIME_STOP_H','16'))   # 16h=4根4h (crypto_futures.py:2367 _TIME_STOP_BARS=4)
_STRAT_TRAIL_N=int(os.environ.get('STRAT_TRAIL_N','22'))           # Chandelier n (crypto_futures.py:1229 _trail_after_tp)
_STRAT_TRAIL_MULT=float(os.environ.get('STRAT_TRAIL_MULT','2.5'))  # Chandelier mult (同上)
# 成本假設(crypto_futures.py:179-183): 進場 maker + 出場 maker + 滑點 + 資金費/8h
_COST_ENTRY_MAKER=float(getattr(cf,'COST_MAKER',0.0002))   # 進場掛單 0.02%
_COST_EXIT_MAKER=float(getattr(cf,'COST_MAKER',0.0002))    # 出場掛單 0.02%(TP限價; 市價出場誤差以滑點項覆蓋)
_COST_SLIP=float(getattr(cf,'COST_SLIP',0.0008))           # 滑點 0.08%(單趟, 依任務定義計一趟)
_STRAT_FUNDING_8H=float(getattr(cf,'FUNDING_PER_8H',0.0001))  # 資金費 0.01%/8h


def _fetch_ts_klines(bsym, interval="4h", limit=1500):
    """抓帶時間戳的 Binance K線(ts對齊用)。回傳 [{ts_ms,o,h,l,c}] 由舊到新。快取。"""
    key=(bsym,interval)
    if key in _CACHE: return _CACHE[key]
    try:
        url=f"https://fapi.binance.com/fapi/v1/klines?symbol={bsym}&interval={interval}&limit={limit}"
        # 2026-09-29: with 包裹, 例外路徑不洩漏 socket
        with urllib.request.urlopen(urllib.request.Request(url,headers=UA),timeout=20) as _resp:
            d=json.load(_resp)
        out=[{"ts_ms":int(x[0]),"o":float(x[1]),"h":float(x[2]),"l":float(x[3]),"c":float(x[4])} for x in d]
        _CACHE[key]=out if len(out)>=20 else []
    except Exception:
        # 2026-09-29 修復(debug-deep7): 網路失敗不得負快取 — 舊碼把一次限流/逾時快取成空,
        #   該幣所有訊號在整個 process 生命週期都變「資料不足」, 無聲縮減驗證樣本。
        #   回傳空但不快取 → 下次呼叫重試; 只有真拿到資料才會寫 _CACHE。
        return []
    return _CACHE[key]


def _bars_after(klines, t_str, window_h=MAX_HOLD_H):
    """信號時間 t_str 後 window_h 小時內的所有K棒(正確對齊, 預設7天)。
    回傳 依時間排列的K棒。"""
    if not klines: return []
    # 2026-09-28 時區釘住: 原 naive .timestamp() 依賴機器當下時區(DST切換/遷移會位移)
    t_ms=mt.epoch_ms(t_str)
    if t_ms is None: return []
    end_ms=t_ms+window_h*3600*1000
    # BUG-04 fix: 使用嚴格大於，排除信號本身那根尚未走完的 K 棒，避免時序污染
    return [k for k in klines if t_ms < k["ts_ms"] <= end_ms]


def _fmt(x):
    if x is None: return "--"
    a=abs(x)
    if a>=1000: return f"{x:.0f}"
    if a>=100: return f"{x:.1f}"
    if a>=10: return f"{x:.2f}"
    return f"{x:.4f}"


def _parse_cutoff(s=None):
    """解析歷史保護截止線(支援 'YYYY-MM-DD HH:MM' 與 'YYYY-MM-DD')。"""
    s=s or SETTLE_PROFILE_CUTOFF
    for fmt in ("%Y-%m-%d %H:%M","%Y-%m-%d"):
        try: return datetime.strptime(s,fmt)
        except Exception: pass
    return datetime(2026,9,27)


def resolve_profile(ts_str, profile=None, resettle=False):
    """決定單筆訊號的結算口徑。
    - 呼叫端明確給 profile → 直接採用(測試/手動A/B用, 不受截止線保護)
    - resettle=True → 全量以 SETTLE_PROFILE 重算(--resettle 語義)
    - 否則: 訊號 ts 早於 SETTLE_PROFILE_CUTOFF → 一律 legacy(歷史已結算不重算覆寫);
            之後的訊號才套用 SETTLE_PROFILE(預設 strategy)"""
    p=(profile or SETTLE_PROFILE or 'strategy').strip().lower()
    if p not in ('strategy','legacy'): p='strategy'
    if profile: return p
    if resettle: return SETTLE_PROFILE if SETTLE_PROFILE in ('strategy','legacy') else 'strategy'
    try: t=datetime.strptime(ts_str,"%Y-%m-%d %H:%M")
    except Exception: return p
    return 'legacy' if t < _parse_cutoff() else p


def _fill_settle_fields(res, gross_pct, cost_frac, exit_reason):
    """統一輸出欄位(加欄不刪欄): gross_ret_pct/net_ret_pct/cost_pct/exit_reason/exit_detail。
    net = gross − cost(%, 小數費率×100); 做空資金費為收入故 cost 可低於固定成本。
    exit_detail=出場明細(含 tp1/tp2/runner 各腿), 與 exit_reason 同值(別名, 供規格欄位名)。"""
    if gross_pct is None:
        res['gross_ret_pct']=None; res['net_ret_pct']=None
    else:
        res['gross_ret_pct']=gross_pct
        res['net_ret_pct']=gross_pct-cost_frac*100.0
    res['cost_pct']=cost_frac*100.0
    res['exit_reason']=exit_reason
    res['exit_detail']=exit_reason
    return res


def _stat_set(closed, key='net_ret_pct'):
    """對已結算結果集計算單一口徑(gross/net)統計: 勝率/期望值/PF。
    勝率定義: 報酬>0 佔已結算比(與上層『達標數/已結算』口徑不同, 兩者並陳)。"""
    rets=[]
    for r in closed:
        v=r.get(key)
        if v is None: v=r.get('ret_pct')
        if v is not None: rets.append(v)
    if not rets:
        return {"n":len(closed),"wins":0,"losses":0,"wr":None,"expectancy":None,"pf":None,"avg_win":None,"avg_loss":None}
    wins=[x for x in rets if x>0]; losers=[x for x in rets if x<0]
    gw=sum(wins); gl=abs(sum(losers))
    pf=(gw/gl) if gl>1e-9 else (float('inf') if gw>0 else 0.0)
    return {"n":len(rets),"wins":len(wins),"losses":len(losers),
            "wr":len(wins)/len(rets)*100.0,
            "expectancy":sum(rets)/len(rets),"pf":pf,
            "avg_win":(gw/len(wins)) if wins else 0.0,
            "avg_loss":(sum(losers)/len(losers)) if losers else 0.0}


def _base_res(row):
    """結果 dict 底稿(原 validate_signal 開頭抽出, 共用)。"""
    sym=row['symbol']; direction=row.get('direction','long')
    return {"symbol":sym,"direction":direction,"ts":row.get('ts'),"touched":False,"result":"未觸發","ret_pct":None}


def _entry_hit_index(bars, direction, entry_low, entry_high):
    """進場觸發偵測(原 validate_signal 內嵌邏輯逐字抽出, strategy/legacy 共用, 語義不變)。
    2026-08-20 粒度研究: 進場加「收盤確認」防 1h 假針(觸及即離)。"""
    """進場觸發偵測(原 _validate_legacy_core 內嵌邏輯逐字抽出, strategy/legacy 共用, 語義不變)。
    2026-10-09 修復(deep-audit H3): 進場視為「掛在區間中點的限價單」, 必須價格實際觸及/穿過
    中點方算成交。舊碼只要 bar 碰到進場區「上緣」(low<=entry_high)即觸發, 卻在中點成交 →
    價格從未到訪中點也計成交(免費中點紅利), 虛增進場率與勝率。改為: 做多需 low<=中點, 做空需 high>=中點。"""
    entry_ref = (entry_low + entry_high) / 2.0 if entry_high > entry_low else entry_low
    if direction == 'long':
        # 做多限價買在 entry_ref: 價格必須下探至中點(或其下)才算成交
        for i, k in enumerate(bars):
            if k['l'] <= entry_ref:
                return i
    else:
        # 做空限價賣在 entry_ref: 價格必須上攻至中點(或其上)才算成交
        for i, k in enumerate(bars):
            if k['h'] >= entry_ref:
                return i
    return None


def _validate_legacy_core(bars, hit_i, entry, direction, stop, target, res):
    """legacy 口徑結算(原 validate_signal 主體逐字搬移, 行為完全不變):
    無限期追蹤至觸 TP/SL 最長7天; 1.5R 保本棘輪; 不扣成本。"""
    if direction=='long':
        if hit_i is not None:
            # 2026-10-06 修復: 當根進場棒 intrabar 止損檢查 (避免進場根破損被免死放行)
            k_hit = bars[hit_i]
            if stop and k_hit['l'] <= stop:
                res['result'] = "止損"
                res['touched'] = True
                exit_px = min(stop, k_hit['o']) if k_hit['o'] < stop else stop
                # 金融不變量守門: 止損退場報酬率嚴格 <= 0.0，杜絕開盤跳空穿透停損造成假獲利
                base_entry = max(entry, exit_px) if entry < exit_px else entry
                res['ret_pct'] = min(0.0, (exit_px / base_entry - 1) * 100)
                return res

            # 2026-10-11 修復(P1-8, 深度審計 / 反作弊鐵律 #1): 進場當根除止損外亦須檢查是否已觸及 target。
            #   舊碼 settle_bars = bars[hit_i+1:] 完全不看進場根的 target → 進場根直接衝過 TP 後回落
            #   會被次根起的結算迴圈記成虧損/到期，系統性低估勝率。同根同時觸損/觸盈已於上方採先觸損。
            if target and k_hit['h'] >= target:
                res['result'] = "達標"; res['touched'] = True
                res['ret_pct'] = (target / entry - 1) * 100; return res

            settle_bars = bars[hit_i+1:]
            if not settle_bars:
                # 恰好在最後一根進場且 7 天窗口未滿 → 部位仍持有中(已觸發), 不可假性結算
                if len(bars) < MAX_HOLD_H:
                    res['result']="持有中"; res['touched']=True; return res
                last=bars[hit_i]['c']
                res['result']="到期"; res['touched']=True
                res['ret_pct']=(last/entry-1)*100; return res
            # 引入動態保本棘輪 (Breakeven Ratchet at 1.5R)
            cur_stop = stop
            r_val = abs(entry - stop) if (stop and entry > stop) else None
            high_watermark = entry

            for k in settle_bars:
                # 2026-09-29 修復(debug-deep7): 棘輪抬損移到「當根止損判定」之後(有害序)。
                # 2026-10-09 deep-audit H2: 止損改包含式 l<=cur_stop, 與 target(h>=target)
                #   及 wfo_validate/limit_fill_engine 口徑一致(觸及即止損, 杜絕等號免疫)。
                if cur_stop and target:
                    if k['l'] <= cur_stop and k['h'] >= target:
                        # 同根K棒同時觸及止損與止盈 → 保守採「先觸損」口徑, 並區分保本/真止損
                        is_be = (cur_stop > entry)
                        res['result'] = "保本" if is_be else "止損"
                        res['touched'] = True
                        exit_px = min(cur_stop, k['o']) if k['o'] < cur_stop else cur_stop
                        ret = (exit_px / entry - 1) * 100
                        res['ret_pct'] = ret if is_be else min(0.0, ret)
                        return res
                if cur_stop and k['l'] <= cur_stop:
                    # 2026-09-18 修復: 保本棘輪抬過成本後觸價是「保本」(≈+0.15% 摩擦)而非「達標」,
                    # 原寫法把搔癢單記入達標會虛增勝率 → 獨立記「保本」, 統計上不計入 wins
                    is_be = (cur_stop > entry)
                    res['result'] = "保本" if is_be else "止損"
                    res['touched'] = True
                    exit_px = min(cur_stop, k['o']) if k['o'] < cur_stop else cur_stop
                    ret = (exit_px / entry - 1) * 100
                    res['ret_pct'] = ret if is_be else min(0.0, ret)
                    return res
                # 止損判定通過後才更新水位/抬棘輪(抬損自次根起生效)
                high_watermark = max(high_watermark, k['h'])
                if r_val and (high_watermark - entry) >= 1.5 * r_val:
                    be_level = entry * 1.0015
                    cur_stop = max(cur_stop or 0, be_level)
                if target and k['h'] >= target:
                    res['result'] = "達標"; res['touched'] = True
                    res['ret_pct'] = (target / entry - 1) * 100; return res
            # 7 天窗口數據未滿: 已觸發且未觸 TP/SL → 部位仍持有中, 不可用不足數據假性「到期」結算
            # (2026-09-18 修復: 原標「資料不足」讓「持有中」從 validate_signal 絕跡,
            #  週報的持有中浮盈分支成死代碼; 明確回歸「持有中」語義)
            if len(bars) < MAX_HOLD_H:
                res['result']="持有中"; res['touched']=True; return res
            # 7天結束都未觸到 TP/SL → 用最後收盤價結算 (時間到期)
            last = bars[-1]['c']
            res['result'] = "到期"; res['touched'] = True
            res['ret_pct'] = (last / entry - 1) * 100; return res
        else:
            res['result'] = "未觸發"; return res
    else:  # short
        if hit_i is not None:
            # 2026-10-06 修復: 當根進場棒 intrabar 止損檢查 (避免進場根破損被免死放行)
            k_hit = bars[hit_i]
            if stop and k_hit['h'] >= stop:
                res['result'] = "止損"
                res['touched'] = True
                exit_px = max(stop, k_hit['o']) if k_hit['o'] > stop else stop
                # 金融不變量守門: 空單止損退場報酬率嚴格 <= 0.0，杜絕開盤跳空穿透造成假獲利
                base_entry = min(entry, exit_px) if entry > exit_px else entry
                res['ret_pct'] = min(0.0, (1 - exit_px / base_entry) * 100)
                return res

            # 2026-10-11 修復(P1-8, 深度審計 / 反作弊鐵律 #1): 空單進場當根亦須檢查 target(下方目標)。
            #   舊碼 settle_bars = bars[hit_i+1:] 不看進場根 → 進場根直接跌穿 TP 後回升會被記成虧損。
            #   同根同時觸損/觸盈已於上方採先觸損(adverse selection)。
            if target and k_hit['l'] <= target:
                res['result'] = "達標"; res['touched'] = True
                res['ret_pct'] = (1 - target / entry) * 100; return res

            settle_bars = bars[hit_i + 1:]
            if not settle_bars:
                # 恰好在最後一根進場且 7 天窗口未滿 → 部位仍持有中(已觸發), 不可假性結算
                if len(bars) < MAX_HOLD_H:
                    res['result']="持有中"; res['touched']=True; return res
                last = bars[hit_i]['c']
                res['result'] = "到期"; res['touched'] = True
                res['ret_pct'] = (1 - last / entry) * 100; return res

            # 做空動態保本棘輪 (Breakeven Ratchet at 1.5R)
            cur_stop = stop
            r_val = abs(stop - entry) if (stop and stop > entry) else None
            low_watermark = entry

            for k in settle_bars:
                # 2026-10-09 修復(deep-audit H1): 棘輪壓損移到「當根止損判定」之後, 與 long 分支
                #   (228-258) 一致採有害序。舊序: 先用當根低點壓水位→壓止損→再用壓後止損判當根高點
                #   → 同根「低點觸1.5R + 高點破原始止損」被洗成保本, 掩蓋真實 -R 止損。
                # 2026-10-09 deep-audit H2: 止損改包含式 h>=cur_stop, 與 target(l<=target) 對齊。
                if cur_stop and target:
                    if k['h'] >= cur_stop and k['l'] <= target:
                        # 同根K棒同時觸及止損與止盈 → 保守採「先觸損」口徑, 並區分保本/真止損
                        is_be = (cur_stop < entry)
                        res['result'] = "保本" if is_be else "止損"
                        res['touched'] = True
                        exit_px = max(cur_stop, k['o']) if k['o'] > cur_stop else cur_stop
                        ret = (1 - exit_px / entry) * 100
                        res['ret_pct'] = ret if is_be else min(0.0, ret)
                        return res
                if cur_stop and k['h'] >= cur_stop:
                    # 2026-09-18 修復: 保本棘輪壓過成本後觸價是「保本」(≈-0.15% 摩擦)而非「達標」
                    is_be = (cur_stop < entry)
                    res['result'] = "保本" if is_be else "止損"
                    res['touched'] = True
                    exit_px = max(cur_stop, k['o']) if k['o'] > cur_stop else cur_stop
                    ret = (1 - exit_px / entry) * 100
                    res['ret_pct'] = ret if is_be else min(0.0, ret)
                    return res
                # 止損判定通過後才更新水位/壓棘輪(自次根起生效)
                low_watermark = min(low_watermark, k['l'])
                if r_val and (entry - low_watermark) >= 1.5 * r_val:
                    be_level = entry * 0.9985
                    cur_stop = min(cur_stop or float('inf'), be_level)
                if target and k['l'] <= target:
                    res['result'] = "達標"; res['touched'] = True
                    res['ret_pct'] = (1 - target / entry) * 100; return res
            # 7 天窗口數據未滿: 已觸發且未觸 TP/SL → 部位仍持有中, 不可用不足數據假性「到期」結算
            if len(bars) < MAX_HOLD_H:
                res['result']="持有中"; res['touched']=True; return res
            last = bars[-1]['c']
            res['result'] = "到期"; res['touched'] = True
            res['ret_pct'] = (1 - last / entry) * 100; return res
        else:
            res['result'] = "未觸發"; return res
    return res


def _closed_4h_before(bars4, until_ms):
    """取 until_ms 前已「完整收盤」的 4h K棒(開盤ts+4h ≤ until_ms), 防前視。"""
    _ms=4*3600*1000
    return [k for k in (bars4 or []) if k['ts_ms']+_ms <= until_ms]


def _strategy_tp2(price, direction, t1, bars4, sig_ms, entry):
    """strategy 口徑 TP2 目標: 優先直接 import crypto_futures 呼叫 tiered_targets()
    (crypto_futures.py:433-472, 純標準庫可安全 import; live 端即以 4h 高低呼叫, 見 crypto_futures.py:2563)。
    用「訊號時間前已收盤」的4h高低(無前視); 資料<20根或呼叫失敗 → None(僅 TP1+Runner)。"""
    try:
        closed=_closed_4h_before(bars4, sig_ms)
        h=[k['h'] for k in closed[-60:]]; l=[k['l'] for k in closed[-60:]]
        _tp1,tp2,_tp3,_note=cf.tiered_targets(price or entry, direction, t1, h, l, None)
        return tp2
    except Exception:
        return None


def _chandelier_trail_at(bars4, t_open_ms, direction, tp1):
    """TP1 後 Chandelier 追蹤位(對齊 crypto_futures.py:1229-1266 _trail_after_tp:
    n=22, mult=2.5, 以 4h K棒計; 鎖利保護: 追蹤位不得比 TP1 更不利, 見 :1256-1261)。
    t_open_ms: 1h K棒開盤時刻 — 只用該時刻前已完整收盤的 4h 棒(無前視)。回傳 float 或 None。"""
    try:
        import trailing_stop as _ts
        closed=_closed_4h_before(bars4, t_open_ms)
        if len(closed) < _STRAT_TRAIL_N+14+2: return None   # ATR(14)+n 樣本不足 → 追蹤未就緒
        hh=[k['h'] for k in closed[-80:]]; ll=[k['l'] for k in closed[-80:]]; cc=[k['c'] for k in closed[-80:]]
        _stops, ce, _atr=_ts.chandelier(hh, ll, cc, n=_STRAT_TRAIL_N, mult=_STRAT_TRAIL_MULT, direction=direction)
        if ce is None: return None
        if tp1:
            if direction=='long' and ce>tp1: ce=tp1     # 做多追蹤位不高於TP1(鎖利保護)
            elif direction=='short' and ce<tp1: ce=tp1
        return ce
    except Exception:
        return None


def _raise_stop(cur, new, is_long):
    """棘輪式抬升(多)/壓低(空)止損; None 安全。"""
    if new is None: return cur
    if cur is None: return new
    return max(cur,new) if is_long else min(cur,new)


def _wpct(w):
    """倉位權重 → 百分比整數字串(1.0→100, 0.5→50, 0.2→20)。"""
    return f"{w*100:.0f}"


def _validate_strategy(ctx):
    """strategy 口徑結算(2026-09-27 統一): 量測「實際策略」而非舊驗證口徑。
      - 16h 時間止損(對齊 crypto_futures.py:2367 _TIME_STOP_BARS=4 → 4根4h; 1h粒度下=進場根後第16根收盤)
      - 三階止盈: TP1 平50% → TP2 平30% → Runner 20% 用 Chandelier(n=22, mult=2.5) 追蹤至反向觸及/時間止損
        (TP1/TP2 對齊 crypto_futures.tiered_targets:433-472; 追蹤對齊 _trail_after_tp:1229-1266)
      - TP1 後 SL 移保本(tiered_targets 註記) + 1.5R 保本棘輪(與 legacy 同配方, 見本檔 legacy 棘輪)
      - 先觸損口徑(同根K棒同時觸損/盈 → 先算損, 與 legacy 一致); 跳空穿越以開盤價成交(限價/停損單真實語義)
      - 扣成本: 進場 maker 0.02% + 出場 maker 0.02% + 滑點 0.08% + 資金費 0.01%/8h × 持倉時數/8 × 方向符號
        (資金費以全倉位×全持倉時數近似 — 部分止盈後名目遞減不細算, 保守偏成本高估)
    輸出欄位(加欄不刪欄): gross_ret_pct/net_ret_pct/cost_pct/exit_reason/exit_detail(含 tp1_tp2_runner 明細)。"""
    res=ctx['base']
    is_long = ctx['direction']=='long'
    entry=ctx['entry']; stop=ctx['stop']; tp1=ctx['target']; tp2=ctx['tp2']
    bars=ctx['bars_ext']; hit_i=ctx['hit_i']
    settle=bars[hit_i+1:]
    entry_ms=ctx['entry_ms']; data_edge_ms=ctx['data_edge_ms']
    # 時間止損截線: 進場根收盤後再 16h(最後一根需結算的1h棒收盤時刻)
    need_ms=entry_ms + (_STRAT_TIME_STOP_H+1)*3600*1000
    r_val=ctx['r_val']
    be=entry*1.0015 if is_long else entry*0.9985      # 保本位=成本+0.15%摩擦(對齊 legacy 棘輪)
    sign=1.0 if is_long else -1.0                     # 資金費方向符號(多付空收)
    def dret(px):
        return ((px/entry-1.0) if is_long else (1.0-px/entry))*100.0

    tp1_done=[False]; tp2_done=[False]; runner_done=[False]
    def _remaining():
        w=1.0
        if tp1_done[0]: w-=0.5
        if tp2_done[0]: w-=0.3
        if runner_done[0]: w-=(0.5 if tp2 is None else 0.2)
        return w

    def _finish(legs, terminal, last_exit_ms):
        gross=sum(w*dret(px) for w,px,_t in legs)
        hold_h=max(0.0,(last_exit_ms-entry_ms)/3600000.0)
        cost=_COST_ENTRY_MAKER+_COST_EXIT_MAKER+_COST_SLIP + _STRAT_FUNDING_8H*(hold_h/8.0)*sign
        net=gross-cost*100.0
        if any(('tp1' in t or 'tp2' in t) for _w,_p,t in legs):
            res['result']='達標'    # 任一階止盈成交即達標(TP1/TP2)
        elif terminal=='止損': res['result']='止損'
        elif terminal=='保本': res['result']='保本'
        else: res['result']='時間止損'
        res['touched']=True
        res['ret_pct']=net
        res['gross_ret_pct']=gross; res['net_ret_pct']=net
        res['cost_pct']=cost*100.0
        res['exit_reason']="+".join(t for _w,_p,t in legs)
        res['exit_detail']=res['exit_reason']   # 別名欄位(規格名): tp1/tp2/runner 各腿明細
        return res

    def _holding():
        res['result']='持有中'; res['touched']=True
        res['exit_reason']='持有中'; res['exit_detail']='持有中'; res['cost_pct']=0.0
        res['gross_ret_pct']=None; res['net_ret_pct']=None   # 未實現出場 → 無已實現報酬(與其他早退路徑一致)
        return res

    # 2026-10-06 修復: 當根進場棒 intrabar 止損檢查 (避免進場根破損被免死放行)
    # 金融不變量守門: 開盤若已跳空穿透停損 (如做多 entry < stop 或做空 entry > stop)，
    # 出場價取跳空開盤價與 stop 的劣價，且單根掃損之毛報酬率嚴格 <= 0.0，杜絕穿透停損算成假獲利。
    k_hit = bars[hit_i]
    if stop is not None and (k_hit['l'] < stop if is_long else k_hit['h'] > stop):
        if is_long:
            exit_px = min(stop, k_hit['o']) if k_hit['o'] < stop else stop
            effective_entry = max(entry, exit_px) if entry < exit_px else entry
        else:
            exit_px = max(stop, k_hit['o']) if k_hit['o'] > stop else stop
            effective_entry = min(entry, exit_px) if entry > exit_px else entry
        entry = effective_entry
        legs = [(1.0, exit_px, '止損(全倉,當根掃損)')]
        return _finish(legs, '止損', k_hit['ts_ms'] + 3600000.0)

    if not settle:
        # 恰在資料末端進場: 未屆時間止損截線 → 持有中; 否則以進場根收盤近似結算
        if data_edge_ms < need_ms:
            return _holding()
        legs=[(1.0, bars[hit_i]['c'], '時間止損(全倉,資料末端)')]
        return _finish(legs,'時間止損', bars[hit_i]['ts_ms']+3600000.0)

    legs=[]; cur_stop=stop; wm=entry; tp1_j=None; last_exit_ms=None
    # 2026-10-11 修復(P1-8, 深度審計 / 反作弊鐵律 #1): 進場當根除止損(上方已檢查)外，亦須檢查 TP1 是否已觸及。
    #   舊碼結算自 bars[hit_i+1:] 起算 → 進場根直接衝過 TP1 後回落會被次根起迴圈記成虧損，系統性低估勝率。
    #   同根同時觸損/觸盈一律先觸損(上方當根止損守衛)，故抵達此處代表進場根未掃損。
    if tp1 and (k_hit['h'] >= tp1 if is_long else k_hit['l'] <= tp1):
        gapped = (k_hit['o'] >= tp1) if is_long else (k_hit['o'] <= tp1)
        px = k_hit['o'] if gapped else tp1
        legs.append((0.5, px, 'tp1(50%)'))
        tp1_done[0]=True; tp1_j=-1          # 進場根即為 TP1 根 → 追蹤自次根(settle[0])起生效
        last_exit_ms=k_hit['ts_ms']+3600000.0
        cur_stop=_raise_stop(cur_stop, be, is_long)   # tiered_targets 註記: TP1後SL移保本
    for j,k in enumerate(settle):
        # 2026-09-29 修復(debug-deep7): 舊序「[1] 先更新水位→抬棘輪→[2] 再用抬後停損判當根」
        #   是系統性偏樂觀的同根序列假設(同根觸1.5R又破原始停損被美化成保本), 且與下方
        #   「止損優先」的保守口徑自相矛盾 → 改為止損判定在前, 棘輪抬損自次根起生效(與 legacy 同步)。
        # [1] 先觸損口徑: 止損優先(與 legacy 同根K棒先觸損一致); 跳空穿越以開盤成交
        if cur_stop is not None and (k['l']<cur_stop if is_long else k['h']>cur_stop):
            gapped = (k['o']<cur_stop) if is_long else (k['o']>cur_stop)
            px = k['o'] if gapped else cur_stop
            terminal=('保本' if ((cur_stop>entry) if is_long else (cur_stop<entry)) else '止損')
            w=_remaining()
            tag=f"{terminal}({('全倉' if w>0.999 else '剩'+_wpct(w)+'%')})"
            legs.append((w, px, tag)); last_exit_ms=k['ts_ms']+3600000.0
            return _finish(legs, terminal, last_exit_ms)
        # [2] watermark 更新 + 1.5R 保本棘輪(通過當根止損判定後才生效)
        wm = max(wm,k['h']) if is_long else min(wm,k['l'])
        if r_val:
            prog=(wm-entry) if is_long else (entry-wm)
            if prog >= 1.5*r_val:
                cur_stop=_raise_stop(cur_stop, be, is_long)
        # [3] TP1(50%): 觸及成交; 跳空越過以開盤成交(優於TP1); 成交後 SL 移保本(次根起生效)
        if (not tp1_done[0]) and tp1 and (k['h']>=tp1 if is_long else k['l']<=tp1):
            gapped=(k['o']>=tp1) if is_long else (k['o']<=tp1)
            px=k['o'] if gapped else tp1
            legs.append((0.5, px, 'tp1(50%)')); last_exit_ms=k['ts_ms']+3600000.0
            tp1_done[0]=True; tp1_j=j
            cur_stop=_raise_stop(cur_stop, be, is_long)   # tiered_targets 註記: TP1後SL移保本
        # [4] Runner Chandelier 觸蹤(TP1成交「次根」起算; 對齊 _trail_after_tp n=22/mult=2.5)
        #     tp2 缺 → TP2 併入 Runner(剩50% 一併追蹤); tp2 在 → 僅 20% runner 出場, TP2 腿續持有
        if tp1_done[0] and (not runner_done[0]) and tp1_j is not None and j>tp1_j:
            trail=_chandelier_trail_at(ctx['bars4'], k['ts_ms'], ctx['direction'], tp1)
            if trail is not None and (k['l']<=trail if is_long else k['h']>=trail):
                gapped=(k['o']<=trail) if is_long else (k['o']>=trail)
                px=k['o'] if gapped else trail
                w=(0.5 if tp2 is None else 0.2)
                tag=f"runner_trail({('剩50%,tp2未達' if tp2 is None else '20%')})"
                legs.append((w, px, tag)); last_exit_ms=k['ts_ms']+3600000.0
                runner_done[0]=True
                if _remaining()<=1e-9:
                    return _finish(legs,'trail',last_exit_ms)
        # [5] TP2(30%): 僅 TP1 後有效
        if tp1_done[0] and (not tp2_done[0]) and tp2 and (k['h']>=tp2 if is_long else k['l']<=tp2):
            gapped=(k['o']>=tp2) if is_long else (k['o']<=tp2)
            px=k['o'] if gapped else tp2
            legs.append((0.3, px, 'tp2(30%)')); last_exit_ms=k['ts_ms']+3600000.0
            tp2_done[0]=True
        # [6] 時間止損: 進場根後第16根1h收盤仍未出 → 剩餘倉位以收盤強制平(對齊 _TIME_STOP_BARS=4×4h)
        if j >= _STRAT_TIME_STOP_H-1:
            w=_remaining()
            if w>1e-9:
                legs.append((w, k['c'], f"時間止損({('全倉' if w>0.999 else '剩'+_wpct(w)+'%')})"))
                last_exit_ms=k['ts_ms']+3600000.0
            return _finish(legs,'時間止損', last_exit_ms)
    # 資料走完仍未終局
    if data_edge_ms < need_ms:
        # 進場後未屆時間止損截線且無更多K棒 → 部位實際仍在執行中, 不可假性結算
        return _holding()
    # 資料缺口(罕見): 以最後可得收盤強制平倉, 標時間止損(資料缺口)
    w=_remaining()
    if w>1e-9:
        legs.append((w, settle[-1]['c'], f"時間止損(資料缺口,{('全倉' if w>0.999 else '剩'+_wpct(w)+'%')})"))
        last_exit_ms=settle[-1]['ts_ms']+3600000.0
    return _finish(legs,'時間止損', last_exit_ms)


def validate_signal(row, profile=None, resettle=False):
    """驗證單筆信號(結算口徑由 resolve_profile 決定, 預設 strategy=實際策略口徑)。回傳 dict
    輸出加欄不刪欄: 原有 symbol/direction/ts/touched/result/ret_pct 之外, 另附
    gross_ret_pct/net_ret_pct/exit_reason/exit_detail/cost_pct/profile。
    eth_long(ETH/BTC比率反轉)走專用分支: 用「觸發後N天ETH報酬」驗證(時間驅動, 非價格觸發), 兩口徑共用。"""
    sym=row['symbol']
    direction=row.get('direction','long')
    entry_low=row.get('entry_low'); entry_high=row.get('entry_high')
    stop=row.get('stop'); target=row.get('target', row.get('target1'))
    res=_base_res(row)
    p=resolve_profile(row.get('ts'), profile, resettle)
    res['profile']=p
    # ── eth_long 專用: ETH/BTC 比率反轉, 觸發後持 N 天看 ETH 報酬 ──
    if direction=='eth_long':
        try:
            bars=_fetch_ts_klines('ETHUSDT', "4h")
            if not bars:
                res['result']="資料不足"; _fill_settle_fields(res,None,0.0,"資料不足"); return res
            t_ms=mt.epoch_ms(row['ts'])
            if t_ms is None:
                res['result']="資料不足"; _fill_settle_fields(res,None,0.0,"資料不足"); return res
            # BUG-03 fix: 訊號時間 t_ms 後，第一根已收盤K棒的次根開盤(或第一根開盤)進場，避免用未來收盤
            after=[k for k in bars if k['ts_ms']>t_ms]
            if len(after)<ETHBTC_HOLD_DAYS*6:
                res['result']="資料不足"; _fill_settle_fields(res,None,0.0,"資料不足"); return res  # 未走完整個持有期
            entry=after[0]['o']  # 信號後第一根開盤價=買價 (無前視)
            exit_c=after[ETHBTC_HOLD_DAYS*6-1]['c']  # 持有N天後收盤
            res['touched']=True
            res['result']="達標" if exit_c>entry else "止損"  # 用方向歸類(實為盈虧)
            res['ret_pct']=(exit_c/entry-1)*100
        except Exception:
            res['result']="資料不足"
        _fill_settle_fields(res, res.get('ret_pct'), 0.0, res['result'])
        return res
    if not entry_low or not entry_high:
        # 2026-09-18 修復: entry 缺失/退化是「資料不足」而非「未觸發」,
        # 否則缺進場的髒信號被計入 untouched_rate, 美化進場區可用性門檻。
        res['result']="資料不足"; _fill_settle_fields(res,None,0.0,"資料不足"); return res
    # DB symbol 已是 Binance 格式(BTCUSDT); 非 USDT 尾 則反查 Yahoo→Binance
    bsym=sym if sym.endswith('USDT') else cf._code2sym().get(sym)
    if not bsym:
        res['result']="資料不足"; _fill_settle_fields(res,None,0.0,"資料不足"); return res
    klines=_fetch_ts_klines(bsym, SETTLE_INTERVAL)
    if not klines:
        res['result']="資料不足"; _fill_settle_fields(res,None,0.0,"資料不足"); return res
    # 2026-08-20 量化規範驗證定案: 不再用 24h 硬窗口!!
    # 改為「無限期追蹤至觸到 TP/SL, 最長 7 天(MAX_HOLD_H)」
    # 這樣一筆單在信號後 3~6 天才碰到 TP/SL 都能正確結案(而非誤判持有中)
    # 2026-08-20 粒度研究定案: 結算改用 1h (4h 有 intrabar 50:50 歧義)
    bars=_bars_after(klines, row['ts'], MAX_HOLD_H)
    if len(bars)<MIN_BARS:
        res['result']="資料不足"; _fill_settle_fields(res,None,0.0,"資料不足"); return res  # 未滿24根1h(=24h)不足以評斷(信號太新或超出抓取範圍)
    # 基準進場限價: 區間中點成交 (若開盤跳空進入區間則以更優之開盤價成交)
    entry_ref = (entry_low + entry_high) / 2.0 if entry_high > entry_low else entry_low

    # [瞬態]2026-09-17 退化參數防禦: 進場區無寬度 或 stop/target 與方向矛盾 → 不結算。
    # 歷史髒資料: 低價幣(DOGE/ADA/TRX 等)曾被 round(x,2) 坍縮成 entry==stop==target，
    # 若照常結算會產生假「達標/止損 0.00%」。此類訊號直接標為資料不足並排除於統計。
    if entry_high <= entry_low:
        res['result']="資料不足"; _fill_settle_fields(res,None,0.0,"資料不足"); return res
    if direction=='long':
        if stop and not (stop < entry_ref):
            res['result']="資料不足"; _fill_settle_fields(res,None,0.0,"資料不足"); return res
        if target and not (target > entry_ref):
            res['result']="資料不足"; _fill_settle_fields(res,None,0.0,"資料不足"); return res
    else:  # short
        if stop and not (stop > entry_ref):
            res['result']="資料不足"; _fill_settle_fields(res,None,0.0,"資料不足"); return res
        if target and not (target < entry_ref):
            res['result']="資料不足"; _fill_settle_fields(res,None,0.0,"資料不足"); return res

    hit_i=_entry_hit_index(bars, direction, entry_low, entry_high)
    if hit_i is None:
        res['result']="未觸發"; _fill_settle_fields(res,None,0.0,"未觸發"); return res

    # 實際成交價: 觸及中點限價成交；若當根開盤跳空穿越中點則以更優之開盤價成交
    entry = entry_ref
    if direction == 'long':
        if bars[hit_i]['o'] <= entry_ref:
            entry = min(entry, bars[hit_i]['o'])
    else:
        if bars[hit_i]['o'] >= entry_ref:
            entry = max(entry, bars[hit_i]['o'])

    if p=='strategy':
        # ── strategy 口徑: 進場偵測窗口與 legacy 相同(7天); 結算需進場後+16h → 另抓延長窗口 ──
        bars_ext=_bars_after(klines, row['ts'], MAX_HOLD_H+_STRAT_TIME_STOP_H+12)
        bars4=_fetch_ts_klines(bsym, "4h")
        try: sig_ms=mt.epoch_ms(row['ts']) or 0
        except Exception: sig_ms=0
        tp2=_strategy_tp2(row.get('price'), direction, target, bars4, sig_ms, entry)
        is_long=(direction=='long')
        if is_long:
            r_val=(entry-stop) if (stop and entry>stop) else None
        else:
            r_val=(stop-entry) if (stop and stop>entry) else None
        ctx={'base':res,'direction':direction,'entry':entry,'stop':stop,'target':target,
             'tp2':tp2,'bars_ext':bars_ext,'hit_i':hit_i,
             'entry_ms':bars[hit_i]['ts_ms'],
             'data_edge_ms':klines[-1]['ts_ms']+3600*1000,   # 最新1h棒收盤時刻=資料邊緣
             'bars4':bars4,'r_val':r_val}
        return _validate_strategy(ctx)
    # ── legacy 口徑(原行為逐字保留) ──
    _validate_legacy_core(bars, hit_i, entry, direction, stop, target, res)
    _fill_settle_fields(res, res.get('ret_pct'), 0.0, res['result'])
    return res


def quick_stats(min_hours=24):
    """快速前向驗證統計(供儀表板/主流程呼叫, 輕量版)。
    回傳 dict: {n, closed, wins, losses, expectancy, pf, wr, note}
    - 用修正後的正確對齊(ts) + 樣本獨立去重
    - 樣本<10 誠實標註「不足」"""
    try:
        con=get_db_connection(DB); con.row_factory=sqlite3.Row
        # [瞬態]2026-08-18 修補: 只統計 gen_ver='fix-v2'(訊號產生修復後)信號, 排除 bug 時期低品質雜訊
        rows=[dict(r) for r in con.execute("SELECT * FROM crypto_sig WHERE gen_ver='fix-v2' ORDER BY ts").fetchall()]
        con.close()
        # WARN-07 fix: 使用 abs(min_hours) 保證 cutoff 為過去時間點
        # 2026-09-29 修復(debug-deep7): 年齡門檻改用 London 釘住時鐘(deep4 層) — 訊號 ts
        #   寫入端是 mt.now_str(), 對照端用機器本地 now() 的話, 遷移機器/改時區後 24/72h
        #   門檻整批偏移(如台北機器 +8h)。
        cutoff=mt.now_naive()-timedelta(hours=abs(min_hours))
        sigs=[]
        for r in rows:
            try:
                if datetime.strptime(r['ts'],"%Y-%m-%d %H:%M")<=cutoff: sigs.append(r)
            except Exception: pass
        if not sigs:
            return {"n":0,"closed":0,"wins":0,"losses":0,"expectancy":None,"pf":None,"wr":None,
                    "gross":None,"net":None,"profile":SETTLE_PROFILE,"note":"尚無可驗證信號"}
        # 樣本獨立去重
        _seen=set(); dedup=[]
        for s in sorted(sigs, key=lambda x: x['ts'], reverse=True):
            k=(s['symbol'], s.get('direction'), round(s.get('entry_low') or 0,4), round(s.get('entry_high') or 0,4), s['ts'][:10])
            if s.get('direction')=='eth_long':
                dedup.append(s); continue
            if k not in _seen: _seen.add(k); dedup.append(s)
        results=[validate_signal(s) for s in dedup]
        # 2026-08-20: 含「到期」(7天未觸TP/SL以市價結算) + 「保本」(棘輪抬過成本後觸價, ≈0) — 都是已結算部位, 計入已平倉
        # 2026-09-27: strategy 口徑新增「時間止損」(16h強制平倉) — 也是已實現出場, 計入已平倉(legacy 口徑不產生此類)
        closed=[r for r in results if r['result'] in ('達標','止損','到期','保本','時間止損')]
        wins=[r for r in closed if r['result']=='達標']
        losses=[r for r in closed if r['result'] in ('止損','時間止損')]  # 時間止損屬停損型出場, 併入虧損側(legacy 口徑=純止損, 統計不變)
        expired=[r for r in closed if r['result']=='到期']  # BUG-01 fix: 原本未定義導致 L250 NameError
        tstops=[r for r in closed if r['result']=='時間止損']  # 2026-09-27: 時間止損獨立計數
        # 「到期」視為未達標(沒打到TP就是沒賺到目標), 計入虧損側但只算其實際報酬
        closed_for_exp=[r for r in closed if r['result']!='到期']
        if not closed:
            return {"n":len(dedup),"closed":0,"wins":0,"losses":0,"expectancy":None,"pf":None,"wr":None,"untouched_rate":None,
                    "gross":None,"net":None,"profile":SETTLE_PROFILE,"note":"已平倉樣本=0, 無從評估"}
        exp=sum(r['ret_pct'] for r in closed)/len(closed)
        # 2026-09-29 修復(debug-deep7): PF 改 return-based(已結算樣本按報酬正負分邊, 與
        #   _stat_set 的 net 口徑一致)。原標籤制「正負號混合求和後取 abs」— 正報酬的時間
        #   止損與真止損互相抵銷 → gl 低估、PF 灌水; 對照 main() 又把「到期」整組退出
        #   分母 → 同一輸出兩種失真。按正負分邊對所有已結算樣本自洽。
        gw=sum(r['ret_pct'] for r in closed if r['ret_pct']>0)
        gl=-sum(r['ret_pct'] for r in closed if r['ret_pct']<0)
        pf=gw/gl if gl>1e-9 else float('inf')
        wr=len(wins)/len(closed)*100
        # [瞬態]2026-08-25 落地3/4: 期望值分解 + 連虧耐受/最大回撤(心理成本, 依海龜/道格拉斯教訓)
        # WARN-08 fix: 改用複利淨值曲線計算最大回撤
        _rets_sorted=[r for r in sorted(closed, key=lambda x:(x.get('symbol') or '', x.get('ts') or ''))]
        _max_dd=0.0; _peak=1.0; _cur=1.0; _last_sym=None
        for _r0 in _rets_sorted:
            if _last_sym is None: _last_sym=_r0.get('symbol')
            if _r0.get('symbol')!=_last_sym: _cur=1.0;_peak=1.0; _last_sym=_r0.get('symbol')
            _cur*=(1 + _r0['ret_pct']/100)
            _peak=max(_peak,_cur); _max_dd=max(_max_dd, (_peak-_cur)/_peak*100)
        _losing_streak=0; _max_losing_streak=0; _cur_sym=None
        for _r0 in _rets_sorted:
            if _cur_sym is None: _cur_sym=_r0.get('symbol')
            if _r0.get('symbol')!=_cur_sym: _losing_streak=0; _cur_sym=_r0.get('symbol')
            if _r0['ret_pct']<0: _losing_streak+=1; _max_losing_streak=max(_max_losing_streak,_losing_streak)
            else: _losing_streak=0
        _avg_win=sum(r['ret_pct'] for r in wins)/max(1,len(wins))
        _avg_loss=sum(r['ret_pct'] for r in (losses+expired))/max(1,len(losses+expired))
        # 期望值 E = 勝率×平均盈 − (1−勝率)×平均虧 (Penfold: 盈虧比×勝率才是期望)
        # 2026-09-28 修復: 原條件 `if _avg_loss` 在全勝樣本(平均虧=0)時誤報 None — 公式在 0 虛損依然有效
        _exp_decomp=(wr/100)*_avg_win - ((1-wr/100))*abs(_avg_loss)
        nontrig=len([r for r in results if r['result']=='未觸發'])
        tot_sig=len(dedup)
        untouched_rate=nontrig/tot_sig if tot_sig else None
        # 2026-09-27: gross/net 兩套口徑 + 結算 profile 分布(strategy/legacy 混合期誠實標註)
        _gross=_stat_set(closed,'gross_ret_pct')
        _net=_stat_set(closed,'net_ret_pct')
        _pc={}
        for _r in results: _pc[_r.get('profile') or 'n/a']=_pc.get(_r.get('profile') or 'n/a',0)+1
        _prof=("mixed("+",".join(f"{k}={v}" for k,v in sorted(_pc.items()))+")") if len(_pc)>1 else (next(iter(_pc)) if _pc else SETTLE_PROFILE)
        note=f"樣本{len(closed)}筆" + ("(不足<100, 不可信)" if len(closed)<100 else "(可開始參考)") + f" | 口徑:{_prof}"
        return {"n":len(dedup),"closed":len(closed),"wins":len(wins),"losses":len(losses),
                "expectancy":exp,"pf":pf,"wr":wr,"untouched_rate":untouched_rate,"note":note,
                "avg_win":_avg_win,"avg_loss":_avg_loss,"exp_decomp":_exp_decomp,
                "max_drawdown_pp":round(_max_dd,2),"max_losing_streak":_max_losing_streak,
                "time_stops":len(tstops),"gross":_gross,"net":_net,"profile":_prof}
    except Exception as e:
        return {"n":0,"closed":0,"wins":0,"losses":0,"expectancy":None,"pf":None,"wr":None,
                "gross":None,"net":None,"profile":SETTLE_PROFILE,"note":f"統計失敗:{e}"}


def main():
    args=sys.argv[1:]
    min_hours=72  # 2026-08-20: 因改為最長7天結算, 預設放寬到信號產生≥72h前(避免誤標資料不足)
    if '--hours' in args: min_hours=int(args[args.index('--hours')+1])
    resettle='--resettle' in args   # 2026-09-27: 全量以 SETTLE_PROFILE 重算(忽略歷史保護截止線), 預設不開
    con=get_db_connection(DB)
    con.row_factory=sqlite3.Row
    rows=con.execute("SELECT * FROM crypto_sig ORDER BY ts").fetchall()
    con.close()
    # 2026-09-29 修復(debug-deep7): 同 quick_stats — 年齡門檻對 London 釘住 ts, 用 mt.now_naive()
    cutoff=mt.now_naive()-timedelta(hours=abs(min_hours))
    sigs=[]
    for r in rows:
        try:
            t=datetime.strptime(r['ts'],"%Y-%m-%d %H:%M")
            if t<=cutoff: sigs.append(dict(r))
        except Exception:
            pass
    # [WARN] 2026-08-17: 樣本獨立去重 — 同幣+同方向+同進場區(進場高低價)僅保留最近一筆,
    #    避免同一訊號被多次掃描重複寫入DB而灌水統計(pipeline多次跑/冷卻未完全生效)。
    _seen=set(); dedup=[]
    for s in sorted(sigs, key=lambda x: x['ts'], reverse=True):
        k=(s['symbol'], s.get('direction'), round(s.get('entry_low') or 0,4), round(s.get('entry_high') or 0,4), s['ts'][:10])
        if s.get('direction')=='eth_long':
            dedup.append(s); continue
        if k not in _seen:
            _seen.add(k); dedup.append(s)
    if dedup:
        print(f"  (去重: {len(sigs)} → {len(dedup)} 筆獨立信號; 去掉{len(sigs)-len(dedup)}筆重複灌水)")
    sigs=dedup
    if not sigs:
        print(f"  (無符合條件的信號供驗證, 請等信號產生 {min_hours} 小時後再驗) ")
        return
    _hdr=f"{'═'*64}\n  [統計] 加密前向驗證（結算口徑: {SETTLE_PROFILE}; 歷史(<{SETTLE_PROFILE_CUTOFF})沿用legacy" + ("; --resettle 全量重算中" if resettle else "") + "）"
    print(f"{_hdr}\n{'═'*64}")
    print(f"  樣本: {len(sigs)} 筆 | 報告時間: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"{'─'*64}")
    results=[validate_signal(s, resettle=resettle) for s in sigs]
    touched=[r for r in results if r['touched']]
    wins=[r for r in touched if r['result']=='達標']
    losses=[r for r in touched if r['result']=='止損']
    expired=[r for r in touched if r['result']=='到期']
    breakeven=[r for r in touched if r['result']=='保本']  # 2026-09-18: 棘輪保本單獨立項, 不計入勝率
    tstops=[r for r in touched if r['result']=='時間止損']  # 2026-09-27: strategy 口徑 16h 時間止損
    holds=[r for r in touched if r['result']=='持有中']
    untrig=[r for r in results if r['result']=='未觸發']
    uniq=[r for r in results if r['result']=='資料不足']
    for r in results:
        d=r.get('direction') or 'long'
        if r.get('profile')=='strategy' and r.get('gross_ret_pct') is not None:
            print(f"  {r['symbol']:<10} {d:<6} 觸發={str(r['touched']):<5} 結果={r['result']:<5} 毛/淨={r['gross_ret_pct']:+.2f}/{r['net_ret_pct']:+.2f}%  出場={r.get('exit_reason') or '-'}")
        else:
            print(f"  {r['symbol']:<10} {d:<6} 觸發={str(r['touched']):<5} 結果={r['result']:<5} 回報={_fmt(r['ret_pct'])}%")
    print(f"{'─'*64}")
    print(f"  未觸發率: {len(untrig)}/{len(results)} = {len(untrig)/max(1,len(results))*100:.0f}%  (目標<70%)")
    if results:
        print(f"  觸發率: {len(touched)}/{len(results)} = {len(touched)/max(1,len(results))*100:.0f}%")
    # 2026-08-20: 已平倉=達標+止損+到期+保本(都是已結算), 持有中剔除; 2026-09-27 併入時間止損
    closed=wins+losses+expired+breakeven+tstops   # 已結算(達標+止損+到期+保本+時間止損)
    print(f"  已結算樣本: {len(closed)} 筆 (達標{len(wins)}/止損{len(losses)}/到期{len(expired)}/保本{len(breakeven)}/時間止損{len(tstops)}) | 持有中{len(holds)} | 未觸發{len(untrig)} | 資料不足{len(uniq)}")
    if closed:
        cl_ret=[r['ret_pct'] for r in closed]
        exp=sum(cl_ret)/len(closed)
        # 2026-09-29 修復(debug-deep7): PF 改 return-based — 原標籤制把「到期」(市價結算,
        #   常為負)整組退出 PF 分母 → 系統性虛高; 口徑與 quick_stats/_stat_set 統一。
        gross_win=sum(r['ret_pct'] for r in closed if r['ret_pct']>0)
        gross_loss=-sum(r['ret_pct'] for r in closed if r['ret_pct']<0)
        pf=(gross_win/gross_loss) if gross_loss>1e-9 else float('inf')
        wr=len(wins)/len(closed)*100
        print(f"  [上升] Expectancy(已結算): {exp:+.3f}%/筆 | ProfitFactor {pf:.2f} | 勝率{wr:.0f}%")
        _costs=[r['cost_pct'] for r in closed if r.get('cost_pct') is not None]
        _has_strategy=any(r.get('profile')=='strategy' for r in closed)
        _cost_note=(f"平均成本{(-sum(_costs)/len(_costs)) if _costs else 0:+.3f}%/筆(已扣成本, 淨口徑)" if (_costs and _has_strategy) else "未扣成本(legacy口徑)")
        print(f"     平均盈{sum(r['ret_pct'] for r in wins)/max(1,len(wins)):+.2f}% / 平均虧{sum(r['ret_pct'] for r in (losses+expired))/max(1,len(losses+expired)):+.2f}% | {_cost_note}")
        # 2026-09-27: 毛料(未扣成本)與淨料(已扣成本)並陳 — strategy 口徑下 ret_pct=淨
        _gs=_stat_set(closed,'gross_ret_pct'); _ns=_stat_set(closed,'net_ret_pct')
        if _has_strategy and _ns.get('expectancy') is not None and _gs.get('expectancy') is not None:
            print(f"     淨口徑(已扣成本): 期望{_ns['expectancy']:+.3f}%/筆 PF{_fmt(_ns['pf'])} 勝率{_ns['wr']:.0f}% | 毛口徑(未扣成本): 期望{_gs['expectancy']:+.3f}%/筆 PF{_fmt(_gs['pf'])} 勝率{_gs['wr']:.0f}%")
        # [瞬態]2026-08-25 落地3/4: 期望值分解(盈虧比×勝率) + 連虧/最大回撤(心理成本)
        _avg_win=sum(r['ret_pct'] for r in wins)/max(1,len(wins))
        _avg_loss=sum(r['ret_pct'] for r in (losses+expired))/max(1,len(losses+expired))
        _exp_decomp=(wr/100)*_avg_win - ((1-wr/100))*abs(_avg_loss)
        print(f"     → 期望值E=勝率×平均盈−(1−勝率)×平均虧 ≈ {_exp_decomp:+.3f}%/筆 (勝率{wr:.0f}% × 盈{_avg_win:+.2f}% − {100-wr:.0f}% × 虧{abs(_avg_loss):.2f}%)")
        _sorted_c=[r for r in sorted(closed, key=lambda x:(x.get('symbol') or '', x.get('ts') or ''))]
        # [瞬態]2026-08-25 連虧/回撤僅在『同幣種』內計算(不同幣種同時段報酬不能相加成帳戶曲線)
        _md=0.0;_pk=0.0;_cur=0.0; _last_sym=None
        _ls=0;_mls=0
        for _r0 in _sorted_c:
            if _last_sym is None: _last_sym=_r0.get('symbol')
            if _r0.get('symbol')!=_last_sym:
                _cur=0.0;_pk=0.0;_ls=0; _last_sym=_r0.get('symbol')
            _cur+=_r0['ret_pct']; _pk=max(_pk,_cur); _md=max(_md,_pk-_cur)
            if _r0['ret_pct']<0: _ls+=1; _mls=max(_mls,_ls)
            else: _ls=0
        print(f"      心理成本(同幣種內): 最長連虧{_mls}筆 | 最大回撤{_md:.2f}pp | 單筆風險{getattr(cf,'_RISK_PCT',0.0075)*100:.2f}% → 峰值回撤約{_mls*getattr(cf,'_RISK_PCT',0.0075)*100:.2f}%帳戶(未計複利,且未計同時多倉聚集)")
        if pf>1.3 and exp>0:
            print(f"     [OK] 有正期望(>0)與合理盈虧比")
        elif exp>0:
            print(f"     [WARN] 正期望但PF偏低(>{1.3}較佳), 樣本不足或成本敏感")
        else:
            print(f"     [空] 負期望(已結算), 持有中若計入可能改善——需累積樣本")
    else:
        print(f"  (尚無已結算交易, 全部持有中/未觸發/資料不足 → 無法評估真實品質)")
    print(f"{'═'*64}\n  [WARN] 樣本越多越可靠; 勝率僅輔助, 主看Expectancy/PF/已平倉數")

if __name__=="__main__":
    main()
