# -*- coding: utf-8 -*-
"""
core/anchored_vwap_engine.py
事件錨定 VWAP 引擎 (Anchored VWAP Decision Engine) - Tier 2 精密版
==================================================================
打破傳統固定 20日/60日 移動平均線的滯後缺陷，精確從關鍵市場結構轉折點起算：
1. 法人波段買進起點 (Institutional Inflow Epoch Anchor)
2. 法說會/重大營運指引落地日 (Corporate Conference Anchor)
3. 20日創波段新高放量突破日 (Breakout Anchor)

精算出機構主力在該事件點後的真實持有成本與盈虧防守底線。
Tier 2 升級:
- 成交量加權標準差通道 (Volume-Weighted Standard Deviation Bands: +-1σ, +-2σ)
- 現價動態 Z-Score 分位判讀 (機構吸籌帶 vs 主力棄守區)
"""

import os
import math
from typing import Dict, List, Any, Optional, Tuple
from core.db_helper import get_db_connection

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "institutional.db")

def calc_anchored_vwap_with_bands(start_idx: int,
                                  highs: List[float],
                                  lows: List[float],
                                  closes: List[float],
                                  volumes: List[float]) -> Tuple[float, float, Dict[str, float]]:
    """
    計算自 start_idx 起算至最後一根 K 棒的成交量加權平均價 (AVWAP)
    以及成交量加權標準差 (VWSD: sigma) 與 +-1σ, +-2σ 通道
    """
    n = len(closes)
    if start_idx < 0 or start_idx >= n:
        start_idx = max(0, n - 20)

    cum_pv = 0.0
    cum_vol = 0.0

    for i in range(start_idx, n):
        tp = (highs[i] + lows[i] + closes[i]) / 3.0
        v = volumes[i]
        cum_pv += tp * v
        cum_vol += v

    avwap = (cum_pv / cum_vol) if cum_vol > 0 else (closes[-1] if closes else 0.0)

    # 計算成交量加權標準差 sigma
    cum_sq_diff = 0.0
    for i in range(start_idx, n):
        tp = (highs[i] + lows[i] + closes[i]) / 3.0
        v = volumes[i]
        cum_sq_diff += v * ((tp - avwap) ** 2)

    var = (cum_sq_diff / cum_vol) if cum_vol > 0 else 0.0
    sigma = math.sqrt(var) if var > 0 else (avwap * 0.02)

    bands = {
        'sigma': round(sigma, 2),
        'upper_1s': round(avwap + sigma, 2),
        'lower_1s': round(avwap - sigma, 2),
        'upper_2s': round(avwap + 2.0 * sigma, 2),
        'lower_2s': round(avwap - 2.0 * sigma, 2),
    }

    return avwap, sigma, bands

def calc_anchored_vwap_series(start_idx: int,
                              dates: List[str],
                              highs: List[float],
                              lows: List[float],
                              closes: List[float],
                              volumes: List[float]) -> List[Dict[str, Any]]:
    """
    計算自 start_idx 起算至最後一根 K 棒的每日遞推成交量加權平均價 (AVWAP)
    以及每日動態成交量加權標準差 (VWSD: sigma) 與 +-1σ, +-2σ 通道序列。
    回傳格式符合 TradingView Lightweight Charts 時序格式：
    [
        {"time": "2024-01-15", "vwap": 580.5, "upper_1s": 592.1, "lower_1s": 568.9, "upper_2s": 603.7, "lower_2s": 557.3, "sigma": 11.6},
        ...
    ]
    """
    n = len(closes)
    if start_idx < 0 or start_idx >= n:
        start_idx = max(0, n - 20)

    cum_pv = 0.0
    cum_vol = 0.0
    # Welford weighted running variance accumulator to prevent catastrophic cancellation
    # For four-digit stocks (e.g. 2330 @ 1000+, 3008 @ 3000+), E[X^2] - (E[X])^2 suffers severe precision loss.
    m_weighted = 0.0
    s_weighted = 0.0
    series = []

    for i in range(start_idx, n):
        tp = (highs[i] + lows[i] + closes[i]) / 3.0
        v = max(0.0, float(volumes[i]))
        cum_pv += tp * v
        cum_vol += v

        if cum_vol > 0:
            vwap = cum_pv / cum_vol
            # Online weighted variance update (West / Welford algorithm):
            if v > 0:
                old_m = m_weighted
                old_w = cum_vol - v
                m_weighted = old_m + (v / cum_vol) * (tp - old_m)
                s_weighted = s_weighted + v * (tp - old_m) * (tp - m_weighted)
            variance = max(0.0, s_weighted / cum_vol)
            sigma = math.sqrt(variance)
        else:
            vwap = closes[i]
            sigma = vwap * 0.02

        dt_str = str(dates[i])[:10] if i < len(dates) else f"T{i}"
        series.append({
            "time": dt_str,
            "vwap": round(vwap, 2),
            "upper_1s": round(vwap + sigma, 2),
            "lower_1s": round(vwap - sigma, 2),
            "upper_2s": round(vwap + 2.0 * sigma, 2),
            "lower_2s": round(vwap - 2.0 * sigma, 2),
            "sigma": round(sigma, 2)
        })
    return series

def calc_custom_anchor_vwap(dates: List[str],
                            highs: List[float],
                            lows: List[float],
                            closes: List[float],
                            volumes: List[float],
                            anchor_date: str) -> Dict[str, Any]:
    """
    自任意指定日期動態生根計算 AVWAP 軌道與價值區量能剖面。
    若 anchor_date 非開市日，自動吸附至最近之次一交易日。
    """
    if not dates or not closes:
        return {'status': 'EMPTY_DATA'}

    target_idx = None
    clean_target = str(anchor_date)[:10]
    for idx, d in enumerate(dates):
        if str(d)[:10] >= clean_target:
            target_idx = idx
            break

    if target_idx is None:
        target_idx = max(0, len(dates) - 20)

    actual_anchor_date = str(dates[target_idx])[:10]
    avwap, sigma, bands = calc_anchored_vwap_with_bands(target_idx, highs, lows, closes, volumes)
    vp = calc_anchored_volume_profile(target_idx, highs, lows, closes, volumes)
    series = calc_anchored_vwap_series(target_idx, dates, highs, lows, closes, volumes)

    curr_price = closes[-1]
    dev = (curr_price - avwap) / avwap * 100.0 if avwap > 0 else 0.0
    z_score = (curr_price - avwap) / sigma if sigma > 0 else 0.0

    return {
        'status': 'OK',
        'anchor_date': actual_anchor_date,
        'anchor_index': target_idx,
        'bars_ago': len(dates) - 1 - target_idx,
        'avwap': round(avwap, 2),
        'sigma': round(sigma, 2),
        'bands': bands,
        'vp': vp,
        'z_score': round(z_score, 2),
        'deviation_pct': round(dev, 1),
        'series': series
    }

def calc_anchored_vwap_for_index(start_idx: int,
                                 highs: List[float],
                                 lows: List[float],
                                 closes: List[float],
                                 volumes: List[float]) -> float:
    """計算自 start_idx 起算至最後一根 K 棒的成交量加權平均價 (AVWAP)"""
    avwap, _, _ = calc_anchored_vwap_with_bands(start_idx, highs, lows, closes, volumes)
    return avwap

def detect_institutional_inflow_epoch(symbol: str,
                                      dates: List[str],
                                      db_path: str = DB_PATH) -> Optional[Tuple[str, int]]:
    """
    偵測法人由賣轉買的關鍵轉折日 (Inflow Epoch)
    查詢 institutional.db 中三大法人買賣超連續淨買入的起始日
    """
    clean_id = symbol.upper().replace(".TWO", "").replace(".TW", "").strip()
    if not os.path.exists(db_path) or not dates:
        return None

    try:
        # 2026-09-29 self-healing: 同 institutional_cost_engine — 缺索引時每檔 0.1s 全表掃描
        from core.db_helper import ensure_index
        ensure_index(db_path, "idx_inst_code_date", "institutional_daily", "code, trade_date DESC")
        conn = get_db_connection(db_path)
        cur = conn.cursor()
        cur.execute("""
            SELECT trade_date, foreign_net, trust_net, total_net
            FROM institutional_daily
            WHERE code = ?
            ORDER BY trade_date ASC
        """, (clean_id,))
        rows = cur.fetchall()
        conn.close()

        if not rows:
            return None

        inflow_date = None
        for i in range(len(rows) - 1, 0, -1):
            curr_date, f_net, t_net, tot = rows[i]
            prev_date, pf_net, pt_net, ptot = rows[i-1]
            inst_buy = (f_net or 0) + (t_net or 0)
            p_inst_buy = (pf_net or 0) + (pt_net or 0)

            if inst_buy > 0 and p_inst_buy <= 0:
                inflow_date = curr_date
                break

        if inflow_date and inflow_date in dates:
            return inflow_date, dates.index(inflow_date)
    except Exception:
        pass
    return None

def detect_corporate_event_anchor(symbol: str,
                                  dates: List[str],
                                  db_path: str = DB_PATH) -> Optional[Tuple[str, int]]:
    """
    偵測最近一次法說會或重大營運指引公告日作為成本錨點
    """
    clean_id = symbol.upper().replace(".TWO", "").replace(".TW", "").strip()
    if not os.path.exists(db_path) or not dates:
        return None

    try:
        conn = get_db_connection(db_path)
        cur = conn.cursor()
        cur.execute("""
            SELECT name FROM sqlite_master WHERE type='table' AND name='corporate_event_calendar'
        """)
        if not cur.fetchone():
            conn.close()
            return None

        cur.execute("""
            SELECT event_date
            FROM corporate_event_calendar
            WHERE symbol = ? AND event_date <= ?
            ORDER BY event_date DESC LIMIT 1
        """, (clean_id, dates[-1]))
        row = cur.fetchone()
        conn.close()

        if row and row[0] in dates:
            return row[0], dates.index(row[0])
    except Exception:
        pass
    return None

def detect_breakout_anchor(dates: List[str],
                           highs: List[float],
                           closes: List[float],
                           volumes: List[float]) -> Optional[Tuple[str, int]]:
    """
    偵測最近一次 20 日放量突破新高的關鍵 K 棒作為錨點
    """
    n = len(closes)
    if n < 25:
        return None

    for i in range(n - 1, 20, -1):
        prior_20_max = max(highs[i-20:i])
        vol_avg_20 = (sum(volumes[i-20:i]) / 20.0) if sum(volumes[i-20:i]) > 0 else 1.0
        if closes[i] > prior_20_max and volumes[i] >= 1.2 * vol_avg_20:
            return dates[i], i
    return None

def calc_anchored_volume_profile(start_idx: int,
                                 highs: List[float],
                                 lows: List[float],
                                 closes: List[float],
                                 volumes: List[float],
                                 num_bins: int = 20) -> Dict[str, Any]:
    """
    計算自錨點起算之籌碼價值區量能剖面 (Anchored Volume Profile - AVP)
    產出：
    1. POC (Point of Control): 籌碼最密集核心線 (機構最大成交密集價)
    2. VAH (Value Area High): 70% 價值區上界
    3. VAL (Value Area Low): 70% 價值區下界
    4. LVN (Low Volume Node): 流動性真空節點判定
    """
    sub_h = highs[start_idx:]
    sub_l = lows[start_idx:]
    sub_c = closes[start_idx:]
    sub_v = volumes[start_idx:]

    p_min = min(sub_l)
    p_max = max(sub_h)
    if p_max <= p_min:
        p_max = p_min + 1.0

    bin_w = (p_max - p_min) / float(num_bins)
    bin_v = [0.0] * num_bins
    bin_mid = [p_min + (i + 0.5) * bin_w for i in range(num_bins)]

    total_vol = 0.0
    for h_val, l_val, c_val, v_val in zip(sub_h, sub_l, sub_c, sub_v):
        if v_val <= 0:
            continue
        total_vol += v_val

        b_start = max(0, min(num_bins - 1, int((l_val - p_min) / bin_w)))
        b_end = max(0, min(num_bins - 1, int((h_val - p_min) / bin_w)))
        n_overlap = max(1, b_end - b_start + 1)
        share_v = v_val / float(n_overlap)
        for b in range(b_start, b_end + 1):
            bin_v[b] += share_v

    if total_vol <= 0:
        curr = closes[-1]
        return {
            'poc': round(curr, 2),
            'vah': round(curr * 1.05, 2),
            'val': round(curr * 0.95, 2),
            'is_lvn': False,
            'node_type': 'NORMAL'
        }

    poc_idx = max(range(num_bins), key=lambda i: bin_v[i])
    poc_price = bin_mid[poc_idx]
    poc_vol = bin_v[poc_idx]

    target_va_vol = total_vol * 0.7
    accum_vol = poc_vol
    low_idx = poc_idx
    high_idx = poc_idx

    while accum_vol < target_va_vol and (low_idx > 0 or high_idx < num_bins - 1):
        up_v = bin_v[high_idx + 1] if high_idx + 1 < num_bins else -1.0
        down_v = bin_v[low_idx - 1] if low_idx - 1 >= 0 else -1.0

        if up_v >= down_v and up_v >= 0:
            high_idx += 1
            accum_vol += up_v
        elif down_v >= 0:
            low_idx -= 1
            accum_vol += down_v
        else:
            break

    val_price = max(p_min, bin_mid[low_idx] - bin_w / 2.0)
    vah_price = min(p_max, bin_mid[high_idx] + bin_w / 2.0)

    curr_price = closes[-1]
    curr_bin = max(0, min(num_bins - 1, int((curr_price - p_min) / bin_w)))
    curr_bin_v = bin_v[curr_bin]

    is_lvn = curr_bin_v < 0.35 * poc_vol

    if curr_price > vah_price:
        node_type = 'VA_EXPANSION_BULL'
        node_desc = '[EXPANSION]【脫離價值區向上擴展】現價高於 VAH，多頭擺脫核心籌碼區強勢推進'
    elif curr_price < val_price:
        node_type = 'VA_BREAKDOWN_BEAR'
        node_desc = '[BREAKDOWN]【跌破價值區下界】現價低於 VAL，多數籌碼處於套牢浮額狀態'
    elif abs(curr_price - poc_price) / poc_price <= 0.015:
        node_type = 'POC_CORE_SUPPORT'
        node_desc = '[POC-SUPPORT]【緊貼 POC 核心控盤線】正處於機構最厚實成本陣地，支撐摩擦力最強'
    elif is_lvn:
        node_type = 'LVN_VACUUM'
        node_desc = '[LVN-VACUUM]【處於流動性真空節點 (LVN)】成交稀疏，價格波動迅速無摩擦阻力'
    else:
        node_type = 'VALUE_AREA_INTERIOR'
        node_desc = '[VALUE-AREA]【處於價值區內常態震盪】籌碼分佈均衡，在 VAL 與 VAH 間洗盤換手'

    return {
        'poc': round(poc_price, 2),
        'vah': round(vah_price, 2),
        'val': round(val_price, 2),
        'poc_volume': round(poc_vol, 1),
        'is_lvn': is_lvn,
        'node_type': node_type,
        'node_desc': node_desc
    }

def calc_anchored_vwap_profile(symbol: str,
                               dates: List[str],
                               highs: List[float],
                               lows: List[float],
                               closes: List[float],
                               volumes: List[float],
                               db_path: str = DB_PATH) -> Dict[str, Any]:
    """
    計算全套事件錨定 VWAP 矩陣 (含標準差通道與 Z-Score 與 Volume Profile 價值區)
    """
    n = len(closes)
    if n < 5:
        return {'status': 'INSUFFICIENT_DATA', 'anchors': []}

    curr_price = closes[-1]
    anchors = []

    # ── 錨點 1: 法人轉折建倉日 ──
    inst_res = detect_institutional_inflow_epoch(symbol, dates, db_path)
    if inst_res:
        i_date, i_idx = inst_res
        avwap, sigma, bands = calc_anchored_vwap_with_bands(i_idx, highs, lows, closes, volumes)
        vp = calc_anchored_volume_profile(i_idx, highs, lows, closes, volumes)
        dev = (curr_price - avwap) / avwap * 100.0 if avwap > 0 else 0.0
        z_score = (curr_price - avwap) / sigma if sigma > 0 else 0.0
        bars_ago = n - 1 - i_idx
        status = 'PROFIT_LOCKED' if curr_price >= avwap else 'UNDERWATER'
        anchors.append({
            'type': 'INST_INFLOW',
            'name': '法人轉折建倉錨點',
            'anchor_date': i_date,
            'bars_ago': bars_ago,
            'avwap': round(avwap, 2),
            'sigma': round(sigma, 2),
            'bands': bands,
            'vp': vp,
            'z_score': round(z_score, 2),
            'deviation_pct': round(dev, 1),
            'status': status,
            'series': calc_anchored_vwap_series(i_idx, dates, highs, lows, closes, volumes),
            'desc': (f"法人翻多日起算成本 ${avwap:.2f} (偏離 {dev:+.1f}%, Z: {z_score:+.2f}"
                     f"σ, POC: ${vp['poc']:.2f}, 價值區: [${vp['val']}~${vp['vah']}])")
        })

    # ── 錨點 2: 法說指引落地日 ──
    corp_res = detect_corporate_event_anchor(symbol, dates, db_path)
    if corp_res:
        c_date, c_idx = corp_res
        avwap, sigma, bands = calc_anchored_vwap_with_bands(c_idx, highs, lows, closes, volumes)
        vp = calc_anchored_volume_profile(c_idx, highs, lows, closes, volumes)
        dev = (curr_price - avwap) / avwap * 100.0 if avwap > 0 else 0.0
        z_score = (curr_price - avwap) / sigma if sigma > 0 else 0.0
        bars_ago = n - 1 - c_idx
        status = 'PROFIT_LOCKED' if curr_price >= avwap else 'UNDERWATER'
        anchors.append({
            'type': 'CORP_EVENT',
            'name': '法說指引錨點',
            'anchor_date': c_date,
            'bars_ago': bars_ago,
            'avwap': round(avwap, 2),
            'sigma': round(sigma, 2),
            'bands': bands,
            'vp': vp,
            'z_score': round(z_score, 2),
            'deviation_pct': round(dev, 1),
            'status': status,
            'series': calc_anchored_vwap_series(c_idx, dates, highs, lows, closes, volumes),
            'desc': (f"法說會後市場重估成本 ${avwap:.2f} (偏離 {dev:+.1f}%, Z: {z_score:+.2f}"
                     f"σ, POC: ${vp['poc']:.2f}, 價值區: [${vp['val']}~${vp['vah']}])")
        })

    # ── 錨點 3: 放量突破日 ──
    bo_res = detect_breakout_anchor(dates, highs, closes, volumes)
    if bo_res:
        b_date, b_idx = bo_res
        avwap, sigma, bands = calc_anchored_vwap_with_bands(b_idx, highs, lows, closes, volumes)
        vp = calc_anchored_volume_profile(b_idx, highs, lows, closes, volumes)
        dev = (curr_price - avwap) / avwap * 100.0 if avwap > 0 else 0.0
        z_score = (curr_price - avwap) / sigma if sigma > 0 else 0.0
        bars_ago = n - 1 - b_idx
        status = 'PROFIT_LOCKED' if curr_price >= avwap else 'UNDERWATER'
        anchors.append({
            'type': 'BREAKOUT',
            'name': '放量突破起攻錨點',
            'anchor_date': b_date,
            'bars_ago': bars_ago,
            'avwap': round(avwap, 2),
            'sigma': round(sigma, 2),
            'bands': bands,
            'vp': vp,
            'z_score': round(z_score, 2),
            'deviation_pct': round(dev, 1),
            'status': status,
            'series': calc_anchored_vwap_series(b_idx, dates, highs, lows, closes, volumes),
            'desc': (f"放量突破起漲成本 ${avwap:.2f} (偏離 {dev:+.1f}%, Z: {z_score:+.2f}"
                     f"σ, POC: ${vp['poc']:.2f}, 價值區: [${vp['val']}~${vp['vah']}])")
        })

    # ── 備援錨點: 60 日波段低點 ──
    if not anchors:
        lowest_idx = closes.index(min(closes[-60:] if n >= 60 else closes))
        avwap, sigma, bands = calc_anchored_vwap_with_bands(lowest_idx, highs, lows, closes, volumes)
        vp = calc_anchored_volume_profile(lowest_idx, highs, lows, closes, volumes)
        dev = (curr_price - avwap) / avwap * 100.0 if avwap > 0 else 0.0
        z_score = (curr_price - avwap) / sigma if sigma > 0 else 0.0
        bars_ago = n - 1 - lowest_idx
        anchors.append({
            'type': 'CYCLE_LOW',
            'name': '波段起漲循環錨點',
            'anchor_date': dates[lowest_idx] if lowest_idx < len(dates) else 'N/A',
            'bars_ago': bars_ago,
            'avwap': round(avwap, 2),
            'sigma': round(sigma, 2),
            'bands': bands,
            'vp': vp,
            'z_score': round(z_score, 2),
            'deviation_pct': round(dev, 1),
            'status': 'PROFIT_LOCKED' if curr_price >= avwap else 'UNDERWATER',
            'series': calc_anchored_vwap_series(lowest_idx, dates, highs, lows, closes, volumes),
            'desc': (f"波段低點起算主力成本 ${avwap:.2f} (偏離 {dev:+.1f}%, Z: {z_score:+.2f}"
                     f"σ, POC: ${vp['poc']:.2f}, 價值區: [${vp['val']}~${vp['vah']}])")
        })

    primary_anchor = anchors[0]
    p_cost = primary_anchor['avwap']
    p_dev = primary_anchor['deviation_pct']
    p_z = primary_anchor.get('z_score', 0.0)
    p_bands = primary_anchor.get('bands', {})
    p_vp = primary_anchor.get('vp', {})

    if p_dev >= 0:
        if p_z > 2.0:
            regime_label = '[OVERBOUGHT]【事件成本極端超買 (突破+2σ)】'
            detail_desc = (f"現價 (${curr_price:.2f}) 突破事件成本 +2σ 上軌 "
                           f"(${p_bands.get('upper_2s', p_cost):.2f})，動能極度亢奮，嚴防短線均值回歸拉回！")
        else:
            regime_label = '[ANCHOR-SUPPORT]【守於主力事件成本之上】'
            detail_desc = (f"現價 (${curr_price:.2f}) 站穩主力成本線 (${p_cost:.2f}) 之上 "
                           f"(Z: {p_z:+.2f}σ)，機構處於浮盈鎖碼期，此成本線構成強烈鐵底支撐。")
    elif p_z < -1.5:
        regime_label = '[BREAKDOWN-DEFENSE]【實質跌破主力事件防禦底線 (跌破-1.5σ)】'
        detail_desc = (f"現價 (${curr_price:.2f}) 實質跌破主力成本 -1σ 下軌 "
                       f"(${p_bands.get('lower_1s', p_cost):.2f}) (Z: {p_z:+.2f}σ)，"
                       f"判定主力放棄防守或多殺多停損出逃，嚴禁摸底接刀！")
    else:
        regime_label = '[PULLBACK-ZONE]【跌入機構回踩吸籌防守帶 (-1σ以內)】'
        detail_desc = (f"現價 (${curr_price:.2f}) 輕度跌破主力均價 (${p_cost:.2f})，"
                       f"但仍守於 -1σ 防守下軌 (${p_bands.get('lower_1s', p_cost):.2f}) 之上 "
                       f"(Z: {p_z:+.2f}σ)，屬機構常態洗盤吸籌區間。")

    return {
        'status': 'OK',
        'current_price': curr_price,
        'anchors': anchors,
        'primary_anchor': primary_anchor,
        'primary_cost': p_cost,
        'primary_deviation': p_dev,
        'primary_z_score': p_z,
        'primary_bands': p_bands,
        'primary_vp': p_vp,
        'regime_label': regime_label,
        'detail_desc': detail_desc
    }

# Restored 2026-09-27 via transcript/pyc, bytecode-verified
