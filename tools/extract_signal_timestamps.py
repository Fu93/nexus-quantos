#!/usr/bin/env python3
"""
extract_signal_timestamps.py — 提取候選訊號歷史觸發時間戳(訊號獨立性重疊矩陣基礎資料)

目的: 為「訊號組合層」盤點各候選訊號的歷史觸發時點, 供計算「兩兩觸發時間重疊率」。
     >70% 判定為同一市場結構不同表述 → 需去重。

訊號 (skills/twstock-technical/scripts 現有實現):
  1. ma_offset         — MA60 均線扣抵方向反轉(上彎↔下彎)觸發時點
  2. harmonic          — 六種和諧形態 D 點完成時點(dir: bullish/bearish)
  3. entryzone_v4      — 價格落入進場區的時點(進場機會)
  4. candlestick_reversal — K線看漲反轉(限 trend_end 下跌末段)觸發
  5. patterns.detect_continuation — 四大整理型態突破(done/breakout)時點
  6. crypto_futures broke_reversal / sweep_rebound_long — 破位做空/假跌破反彈做多

資料: data/hist_cache/{BTCUSDT,ETHUSDT,SOLUSDT}_4h.json (6幣3.5年4h K線)
輸出: research/signal_timestamps.csv
  欄位: signal_name, ticker, trigger_timestamp, direction, regime_note
"""
import sys, os, json, csv
from datetime import datetime, timezone

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
HIST = os.path.join(REPO_ROOT, 'data', 'hist_cache')
OUT = os.path.join(REPO_ROOT, 'research', 'signal_timestamps.csv')
import ma_offset as mo
import harmonic as hm
import patterns as pt
import candlestick_reversal as cr
from core.db_helper import get_db_connection

# 需要 current regime 的模組 — 延遲 import(可能很重)
CF = None
def _load_cf():
    global CF
    if CF is None:
        import crypto_futures as cf
        CF = cf
    return CF

TICKERS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT']


def load_bars(sym):
    d = json.load(open(os.path.join(HIST, f'{sym}_4h.json')))
    o = [x['o'] for x in d]; h = [x['h'] for x in d]
    l = [x['l'] for x in d]; c = [x['c'] for x in d]
    v = [x['v'] for x in d]
    ts = [datetime.fromtimestamp(x['ts_ms'] / 1000, tz=timezone.utc) for x in d]
    return o, h, l, c, v, ts


def ts_iso(ts):
    return ts.strftime('%Y-%m-%d %H:%M:%S')


# ──────────────────────────────────────────────────────────
# 1) 均線扣抵 MA-offset: MA_n 方向反轉時點
#    用 ma_direction_known 判斷 t→t+1 的 MA 上彎/下彎。
#    方向反轉(前一根下彎→此根上彎=看多; 反之看空)即為「扣抵轉折」觸發。
# ──────────────────────────────────────────────────────────
def extract_ma_offset(o, h, l, c, v, ts, period=60):
    out = []
    prices = c
    n = len(prices)
    prev = None
    for t in range(period, n - 1):
        m = mo.ma_direction_known(prices, period, t)
        if not m:
            prev = None
            continue
        cur = m['dirn']  # 上彎/下彎/走平
        if cur == '走平':
            prev = cur
            continue
        if prev is not None and prev != '走平' and cur != prev:
            # 方向反轉
            direction = 'bullish' if cur == '上彎' else 'bearish'
            out.append(('ma_offset', ts[t + 1], direction, f'MA{period} 扣抵轉向({prev}→{cur})'))
        prev = cur
    return out


# ──────────────────────────────────────────────────────────
# 2) 和諧形態: detect_harmonic D 點完成時點
#    detect_harmonic 在滑動窗口(span=200)對尾端 zigzag 找 5 點形態。
#    我們滑動窗口, 記錄 D 點 index 對應的 bar 時間。只取「最後一根=D」(形態恰在此時完成)避免重複。
# ──────────────────────────────────────────────────────────
def extract_harmonic(o, h, l, c, v, ts, span=200):
    out = []
    highs = h; lows = l; closes = c
    n = len(closes)
    min_len = 260  # span + 緩衝
    step = 8       # 4h: 每 32h 取樣一次窗口
    for end in range(min_len, n, step):
        sh = highs[end - span:end]; sl = lows[end - span:end]; sc = closes[end - span:end]
        try:
            res = hm.detect_harmonic(sh, sl, sc)
        except Exception:
            continue
        for r in res:
            # D 是窗口內的 index; 全域 index = end - span + D
            gd = end - span + r['D']
            # 2026-09-29 修復(debug-deep8): 時間戳記「偵測根」— D 點是 zigzag 第5樞紐,
            #   需其後 window 根(4h×5=20h)才被確認, 整個形態要到滑窗 end 才可能被偵測。
            #   舊碼記 ts[D](提前 ≥20h 的樞紐前視), 與其他 extractor 的「偵測根記時」
            #   約定不一致 → 涉 harmonic 的重疊率不可信。改記掃描窗最後一根收盤時刻。
            if 0 <= gd < n:
                out.append(('harmonic', ts[min(end - 1, n - 1)], r['direction'],
                            f"{r['pattern']} D點完成"))
    # 去重(同 ts + pattern + dir): 密集滑窗可能重複偵測
    seen = set(); dedup = []
    for sname, t, d, note in out:
        key = (t.strftime('%Y%m%d%H'), d, note)
        if key in seen:
            continue
        seen.add(key)
        dedup.append((sname, t, d, note))
    return dedup


def extract_harmonic_alt(o, h, l, c, v, ts):
    """alternative: 用 detect_incomplete 補不完整(D未完成), 但任務要求「D點完成」, 故用 detect_harmonic。
    -> 此函式保留供參考, 不輸出。"""
    return []


# ──────────────────────────────────────────────────────────
# 3) 進場區 entryzone_v4: 價格落入進場區時點
#    對每根 bar 計算進場區, 若「當下收盤價落在 [entry_low, entry_high] 內」→ 進場機會。
#    regime 依 crypto_futures.CURRENT_REGIME(預設/無法判斷則留空)。
# ──────────────────────────────────────────────────────────
def extract_entryzone(o, h, l, c, v, ts, min_len=130, step=2):
    import entryzone_v4 as ez
    out = []
    n = len(c)
    cf = _load_cf()
    try:
        regime = getattr(cf, 'CURRENT_REGIME', None)
    except Exception:
        regime = None
    for i in range(min_len, n, step):
        try:
            z = ez.entry_zone_v4(o[i - 130:i], h[i - 130:i], l[i - 130:i],
                                 c[i - 130:i], v[i - 130:i], use_120=True,
                                 regime=regime)
        except Exception:
            z = None
        if not z:
            continue
        price = z['price']; el = z['entry_low']; eh = z['entry_high']
        if el is None or eh is None or price is None:
            continue
        # 現價落在進場區內(含貼近) → 進場機會觸發
        if el <= price <= eh * 1.001:
            nte = '進場區內'
        elif price < el:
            nte = '進場區下方(折價)'
        else:
            continue
        out.append(('entryzone_v4', ts[i], 'neutral', f'{nte} zone[{el:.0f}~{eh:.0f}] rr={z.get("rr")}'))
    return out


# ──────────────────────────────────────────────────────────
# 4) K線反轉(限 trend_end 下跌末段)
# ──────────────────────────────────────────────────────────
def extract_candle_reversal(o, h, l, c, v, ts, min_len=60, step=2):
    out = []
    n = len(c)
    lookback = 44  # _trend_filter 需 lookback+5 根
    ctx = lookback + 10  # 傳足量前文供 trend filter
    for i in range(min_len, n, step):
        seg_o = o[i - ctx:i + 1]; seg_h = h[i - ctx:i + 1]
        seg_l = l[i - ctx:i + 1]; seg_c = c[i - ctx:i + 1]
        r = cr.detect_reversal(seg_o, seg_h, seg_l, seg_c, lookback=lookback)
        if r and r.get('position') == 'trend_end':
            # 下跌末段看漲反轉 → 觸發
            out.append(('candlestick_reversal', ts[i], 'bullish',
                        f"{r['signal']} trend_end {r['pattern']} strength={r['strength']}"))
    return out


# ──────────────────────────────────────────────────────────
# 5) 四大整理型態突破 detect_continuation(done)
#    記錄「突破已確認」的時點。detect_continuation 只看尾端窗口。
#    滑動窗口, 若回傳結尾有 done=True 的形態 → 該窗口最後一根=突破完成。
# ──────────────────────────────────────────────────────────
def extract_continuation(o, h, l, c, v, ts, lookback=48, min_len=100, step=1):
    out = []
    n = len(c)
    # detect_continuation 消耗內部 lookback 尾段; 滑窗時每次多推一根
    # 為求「突破完成的那一根」, 對每根 i 往前 lookback 根呼叫, 檢查尾端是否 done
    for i in range(min_len, n, step):
        sh = h[i - lookback:i + 1]; sl = l[i - lookback:i + 1]
        sc = c[i - lookback:i + 1]; so = o[i - lookback:i + 1]
        sv = v[i - lookback:i + 1]
        params = {'tf': '4h', 'atr_mult': 0.75, 'vol_mult': 1.2}
        try:
            res = pt.detect_continuation(sh, sl, sc, sv, window=5,
                                         lookback=lookback, params=params)
        except Exception:
            res = []
        if not res:
            continue
        # 檢查任一形態 「done」 或 breakout 出現在最後
        for x in res:
            done = x.get('done')
            if done:
                # 方向: 依 型態/note/dir 判(上漲→bullish, 下跌→bearish, 對稱/原方向→neutral)
                blob = (str(x.get('type', '')) + ' ' + str(x.get('dir', ''))
                        + ' ' + str(x.get('note', '')))
                if ('上漲' in blob) or ('升' in blob) or ('up' in blob.lower()):
                    direction = 'bullish'
                elif ('下跌' in blob) or ('降' in blob) or ('down' in blob.lower()):
                    direction = 'bearish'
                else:
                    direction = 'neutral'  # 對稱三角形等: 沿原方向, 方向不明
                out.append(('continuation_breakout', ts[i], direction,
                            f"{x.get('type')} 突破 {x.get('dir')}"))
    # 去重(multiple bars 會重複偵測同形態)
    seen = set(); dedup = []
    for sname, t, d, note in out:
        key = (t.strftime('%Y%m%d%H'), note)
        if key not in seen:
            seen.add(key)
            dedup.append((sname, t, d, note))
    return dedup


# ──────────────────────────────────────────────────────────
# 6) crypto_futures broke_reversal / sweep_rebound_long
#    滑動窗口呼叫, 記錄觸發時點。
# ──────────────────────────────────────────────────────────
def extract_break_sweep(o, h, l, c, v, ts, min_len=120, step=4):
    out = []
    cf = _load_cf()
    n = len(c)
    regime = getattr(cf, 'CURRENT_REGIME', '盤整')
    # 需要 rsi — 從 crypto_futures 的 helper(若有) 或自己算
    for i in range(min_len, n, step):
        seg_o = o[i - 79:i + 1]; seg_h = h[i - 79:i + 1]
        seg_l = l[i - 79:i + 1]; seg_c = c[i - 79:i + 1]
        seg_v = v[i - 79:i + 1]
        price = c[i]
        try:
            # RSI 計算(用 tw_technical)
            import tw_technical as ta
            rsi = ta.rsi(seg_c)[-1] if hasattr(ta, 'rsi') else None
        except Exception:
            rsi = None
        try:
            br = cf.broke_reversal(seg_o, seg_h, seg_l, seg_c, seg_v,
                                   price=price, regime=regime, rsi=rsi)
        except Exception:
            br = None
        if br:
            out.append(('broke_reversal', ts[i], 'bearish',
                        f"破位回踩做空 rr={br.get('rr')}"))
        try:
            sr = cf.sweep_rebound_long(seg_o, seg_h, seg_l, seg_c, seg_v,
                                       price=price, regime=regime, rsi=rsi)
        except Exception:
            sr = None
        if sr:
            out.append(('sweep_rebound_long', ts[i], 'bullish',
                        f"假跌破反彈做多 rr={sr.get('rr')}"))
    # 2026-09-29 修復(debug-deep8): 滑窗(step=4)無去重 — 同一結構事件在相鄰窗口重複
    #   觸發, 觸發計數灌水、重疊率虛增。與 harmonic/continuation extractor 同款去重。
    seen = set(); dedup = []
    for sname, t, d, note in out:
        key = (t.strftime('%Y%m%d%H'), d, note.split(' rr=')[0])
        if key in seen:
            continue
        seen.add(key)
        dedup.append((sname, t, d, note))
    return dedup


def extract_break_events_db(syms, cutoff):
    """從 data/crypto_signals.db 的 crypto_break_events 撈 break/sweep 事件時點。
    break=破位(做空方向), sweep=假跌破(做多方向)。這是前向/盤中實際記錄的破位事件,
    與重算的 broke_reversal/sweep_rebound_long 互為補充。
    回傳 list[ (sname, ticker, dt(datetime), dir, note) ]"""
    db = os.path.join(REPO_ROOT, 'data', 'crypto_signals.db')
    tagged = []
    if not os.path.exists(db) or os.path.getsize(db) == 0:
        return tagged
    try:
        con = get_db_connection(db)
        for sym in syms:
            for ts_str, etype in con.execute(
                    'SELECT ts, etype FROM crypto_break_events WHERE symbol=?', (sym,)):
                try:
                    # 2026-09-29 修復(debug-deep8): crypto_break_events 的 ts 由 deep4 釘住層
                    #   (mt.now_str=Europe/London 牆鐘)寫入 — 舊碼硬標 UTC, BST 期間與
                    #   K線推導事件(真 UTC)混寫進同一 CSV 有 1h 系統偏移。改為 London 語義。
                    from core.market_time import epoch_ms as _ems
                    _ms = _ems(ts_str)
                    if _ms is None:
                        raise ValueError("unparseable ts")
                    dt = datetime.fromtimestamp(_ms / 1000.0, tz=timezone.utc)
                except Exception:
                    continue
                if dt < cutoff:
                    continue
                if etype == 'break':
                    tagged.append(('broke_reversal', sym, dt, 'bearish', '盤中破位事件(DB break)'))
                elif etype == 'sweep':
                    tagged.append(('sweep_rebound_long', sym, dt, 'bullish', '盤中假跌破事件(DB sweep)'))
        con.close()
    except Exception as e:
        print(f'  break_events_db: FAILED {e}', file=sys.stderr)
    return tagged


def main():
    all_rows = []
    cutoff = datetime(2023, 8, 1, tzinfo=timezone.utc)
    # DB 盤中 break/sweep 事件(補充重算)
    db_rows = extract_break_events_db(TICKERS, cutoff)
    print(f'DB break/sweep events: {len(db_rows)}', file=sys.stderr)
    for sname, bk, t, d, note in db_rows:
        all_rows.append([sname, bk, ts_iso(t), d, note])
    for sym in TICKERS:
        o, h, l, c, v, ts = load_bars(sym)
        print(f'\n=== {sym} ({len(ts)} bars {ts_iso(ts[0])} ~ {ts_iso(ts[-1])}) ===', file=sys.stderr)
        extractors = [
            ('ma_offset', extract_ma_offset),
            ('harmonic', extract_harmonic),
            ('entryzone_v4', extract_entryzone),
            ('candlestick_reversal', extract_candle_reversal),
            ('continuation_breakout', extract_continuation),
            ('break_sweep', extract_break_sweep),
        ]
        for name, fn in extractors:
            try:
                rows = fn(o, h, l, c, v, ts)
                # 只取最近 3 年(2023-08 起)
                rows = [r for r in rows if r[1] >= cutoff]
                print(f'  {name}: {len(rows)} triggers', file=sys.stderr)
                for sname, t, d, note in rows:
                    all_rows.append([sname, sym, ts_iso(t), d, note])
            except Exception as e:
                print(f'  {name}: FAILED {e}', file=sys.stderr)

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['signal_name', 'ticker', 'trigger_timestamp', 'direction', 'regime_note'])
        for row in all_rows:
            w.writerow(row)
    print(f'\nWROTE {OUT}: {len(all_rows)} total trigger rows', file=sys.stderr)


if __name__ == '__main__':
    main()
