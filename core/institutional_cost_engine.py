# -*- coding: utf-8 -*-
"""
core/institutional_cost_engine.py
Institutional Multi-Dimensional Cost Engineering (機構多維成本精算引擎)
======================================================================
實現自營部與避險基金等級的 4 大成本核心維度：
1. 換手率衰減真持倉成本 (Turnover-Decayed Floating VWAP)
   - 解決傳統固定窗口 MA/VWAP 的時間滯後與沉沒量無效問題
   - 依據 TDCC 總股本與每日成交量，以指數衰減模型精算「當前仍在倉活躍籌碼」的真實持股成本
2. 全市場獲利/套牢勝率矩陣 (Profit/Loss Distribution & Chip Winner Ratio)
   - 精確計算全市場獲利籌碼比 (Winner Ratio %) 與上方套牢浮額比 (Trapped Ratio %)
   - 判定「萬里無雲無套牢」vs「上方沉重套牢賣壓解套區」
3. 法人分層成本矩陣 (Segmented Institutional Cost Matrix)
   - 投信持倉成本與季底作帳/結帳雷達 (Window Dressing Radar)
   - 外資波段建倉成本與外資在倉浮盈虧
   - 融資信用戶持倉成本 (合流 margin_chip_engine)
4. 多機構成本共振與磁吸/排斥模型 (Cost Resonance Band & Titanium Support Zone)
   - 聚類所有成本線 (Decayed VWAP, 20d VWAP, AVWAP, POC, Margin Cost, Trust Cost)
   - 產出「鈦金級多機構共振鐵底區間」與現價磁吸/排斥引力係數
"""
import os
import math
import sqlite3
from datetime import datetime
from typing import Dict, List, Any, Optional, Tuple

from core.db_helper import get_db_connection, db_session

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "institutional.db")

def get_total_shares_from_tdcc(symbol: str, db_path: str = DB_PATH) -> Optional[int]:
    """
    自集保資料庫查詢官方核准登記之總發行張數 (千股)
    """
    clean_id = symbol.upper().replace(".TWO", "").replace(".TW", "").strip()
    if not os.path.exists(db_path):
        return None
    try:
        with db_session(db_path) as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT total_shares FROM tdcc_distribution
                WHERE stock_id = ? AND total_shares > 0
                ORDER BY date DESC LIMIT 1
            """, (clean_id,))
            row = cur.fetchone()
            if row and row[0] > 0:
                return int(row[0])
    except Exception:
        pass
    return None

def calc_turnover_decay_cost(highs: List[float],
                             lows: List[float],
                             closes: List[float],
                             volumes: List[float],
                             total_shares_lots: Optional[int] = None,
                             half_life_turnover: float = 0.60,
                             volume_in_lots: bool = False) -> Dict[str, Any]:
    """
    換手率指數衰減真實持倉成本模型 (Turnover-Decayed Floating VWAP)
    公式：
      W_t = V_t * 2^(-Turnover_{t->T} / HalfLife)
      Decayed VWAP = sum(P_t * W_t) / sum(W_t)
    """
    n = len(closes)
    if n < 5:
        curr = closes[-1] if closes else 0.0
        return {'decayed_vwap': curr, 'cumulative_turnover_pct': 0.0, 'deviation_pct': 0.0, 'turnover_cycles': 0.0}

    curr_price = closes[-1]
    # 2026-10-06 修復: 台股歷史日成交量統一為股數 (與 market_microstructure_engine debug-deep9 對齊)
    # 若呼叫端明確指定 volume_in_lots=True 則直通張數；否則一律除以 1000 轉為張數。
    if volume_in_lots:
        v_lots = [float(v) for v in volumes]
    else:
        v_lots = [float(v) / 1000.0 for v in volumes]

    if not total_shares_lots or total_shares_lots <= 0:
        vol_recent = v_lots[-60:]
        total_shares_lots = max(10000, int(sum(vol_recent) * 1.5))
    typical_prices = [(h + l + c) / 3.0 for h, l, c in zip(highs, lows, closes)]

    # 計算自各日 t 到今日 T 的累積換手率 (Cumulative Turnover)
    cum_to = [0.0] * n
    running_to = 0.0
    for i in range(n - 1, -1, -1):
        cum_to[i] = running_to
        running_to += (v_lots[i] / float(total_shares_lots))

    total_turnover_cycles = running_to
    cum_weighted_pv = 0.0
    cum_weights = 0.0

    for i in range(n):
        # 衰減權重：半衰期換手率 half_life_turnover (預設 0.60，即換手 60% 股本時舊籌碼權重減半)
        decay_factor = math.pow(2.0, -cum_to[i] / float(half_life_turnover))
        w = v_lots[i] * decay_factor
        cum_weighted_pv += typical_prices[i] * w
        cum_weights += w

    decayed_vwap = (cum_weighted_pv / cum_weights) if cum_weights > 0 else curr_price
    dev_pct = ((curr_price - decayed_vwap) / decayed_vwap) * 100.0 if decayed_vwap > 0 else 0.0

    return {
        'decayed_vwap': round(decayed_vwap, 2),
        'deviation_pct': round(dev_pct, 1),
        'total_shares_lots': total_shares_lots,
        'cumulative_turnover_pct': round(total_turnover_cycles * 100.0, 1),
        'turnover_cycles': round(total_turnover_cycles, 2)
    }

def calc_winner_trapped_ratio(highs: List[float],
                              lows: List[float],
                              closes: List[float],
                              volumes: List[float],
                              current_price: float,
                              lookback_bars: int = 120) -> Dict[str, Any]:
    """
    全市場籌碼獲利盤與套牢浮額分佈矩陣 (Profit/Loss Distribution & Winner Ratio)
    精算自波段循環以來，當前成交量中持倉成本低於現價（獲利）與高於現價（套牢）的精確比例
    """
    n = len(closes)
    start_idx = max(0, n - lookback_bars)
    
    sub_h = highs[start_idx:]
    sub_l = lows[start_idx:]
    sub_c = closes[start_idx:]
    # 2026-10-06 修復: 歷史成交量統一為股數，一律除以 1000 轉為張數 (去除 >50000 舊啟發式)
    sub_v = [v / 1000.0 for v in volumes[start_idx:]]

    total_vol = sum(sub_v)
    if total_vol <= 0:
        # 2026-10-20 (AUDIT): 無有效成交量時不得回報 50% 中性勝率，
        # 50/50 是「無資料」而非「多空均勢」。
        return {
            'winner_ratio_pct': None,
            'trapped_ratio_pct': None,
            'avg_unrealized_pnl_pct': None,
            'status': 'DATA_UNAVAILABLE',
            'status_label': '【無效成交量·無法估算獲利/套牢分布】',
            'desc': '滾動視窗內無有效成交量，不以 50% 中性值冒充籌碼分布。'
        }

    winner_vol = 0.0
    trapped_vol = 0.0
    weighted_p_sum = 0.0

    for h_val, l_val, c_val, v_val in zip(sub_h, sub_l, sub_c, sub_v):
        if v_val <= 0:
            continue
        tp = (h_val + l_val + c_val) / 3.0
        weighted_p_sum += tp * v_val
        
        if h_val <= current_price:
            winner_vol += v_val
        elif l_val >= current_price:
            trapped_vol += v_val
        else:
            span = max(0.01, h_val - l_val)
            w_part = max(0.0, min(1.0, (current_price - l_val) / span))
            winner_vol += v_val * w_part
            trapped_vol += v_val * (1.0 - w_part)

    winner_ratio = (winner_vol / total_vol) * 100.0
    trapped_ratio = 100.0 - winner_ratio
    avg_cost = weighted_p_sum / total_vol
    avg_pnl = ((current_price - avg_cost) / avg_cost) * 100.0 if avg_cost > 0 else 0.0

    if winner_ratio >= 85.0:
        status = "CLEAR_SKY_PROFIT"
        status_label = "【萬里無雲·全盤大獲利】"
        desc = f"獲利籌碼佔比高達 {winner_ratio:.1f}%，上方完全無解套浮額阻力，籌碼結構極度輕盈；平均持股浮盈 {avg_pnl:+.1f}%，僅需防範高檔獲利了結回吐。"
    elif winner_ratio >= 60.0:
        status = "BULL_DOMINANT"
        status_label = "[多方]【多方獲利佔優】"
        desc = f"獲利籌碼達 {winner_ratio:.1f}% (套牢盤僅 {trapped_ratio:.1f}%)，多數持有人處於盈利保護區，持股信心堅實。"
    elif winner_ratio >= 40.0:
        status = "CONGESTION_BALANCED"
        status_label = "[平衡]【多空籌碼均衡拉鋸】"
        desc = f"獲利籌碼 {winner_ratio:.1f}% vs 套牢浮額 {trapped_ratio:.1f}%，現價處於密集換手交界帶，等待突破確立方向。"
    elif winner_ratio >= 20.0:
        status = "TRAPPED_HEAVY"
        status_label = "[觀望]【浮額沉重·半數套牢】"
        desc = f"套牢浮額高達 {trapped_ratio:.1f}%！多數籌碼處於浮虧狀態，反彈至各密集壓力位易遭遇解套調節賣壓。"
    else:
        status = "DEEP_TRAPPED_EXHAUSTION"
        status_label = "【深幅套牢·泰山壓頂】"
        desc = f"獲利籌碼僅剩 {winner_ratio:.1f}% (套牢浮額高達 {trapped_ratio:.1f}%)，全市場陷入實質虧損套牢，平均浮虧 {avg_pnl:.1f}%，逢反彈皆有逢高解套賣壓。"

    return {
        'winner_ratio_pct': round(winner_ratio, 1),
        'trapped_ratio_pct': round(trapped_ratio, 1),
        'avg_holder_cost': round(avg_cost, 2),
        'avg_unrealized_pnl_pct': round(avg_pnl, 1),
        'status': status,
        'status_label': status_label,
        'desc': desc
    }

def calc_segmented_institutional_costs(symbol: str,
                                       dates: List[str],
                                       highs: List[float],
                                       lows: List[float],
                                       closes: List[float],
                                       volumes: List[float],
                                       current_price: float,
                                       db_path: str = DB_PATH) -> Dict[str, Any]:
    """
    法人分層成本矩陣 (Segmented Institutional Costs)
    推算：
    1. 投信建倉成本 (IT Cost VWAP) 與季底作帳/結帳雷達 (Window Dressing Radar)
    2. 外資建倉成本 (FIN Cost VWAP)
    3. 信用交易融資成本 (Margin Cost)
    """
    clean_id = symbol.upper().replace(".TWO", "").replace(".TW", "").strip()
    res = {
        'has_trust_cost': False,
        'trust_cost': 0.0,
        'trust_pnl_pct': 0.0,
        'trust_active_lots': 0.0,
        'trust_radar': "投信未顯著介入",
        'has_foreign_cost': False,
        'foreign_cost': 0.0,
        'foreign_pnl_pct': 0.0,
        'foreign_active_lots': 0.0,
        'has_dealer_prop_cost': False,
        'dealer_prop_cost': 0.0,
        'dealer_prop_pnl_pct': 0.0,
        'dealer_prop_active_lots': 0.0,
        'has_margin_cost': False,
        'margin_cost': 0.0,
        'margin_pnl_pct': 0.0
    }
    
    if not os.path.exists(db_path) or not dates:
        return res

    try:
        # 2026-09-29 self-healing: institutional_daily 145萬列缺 (code,trade_date) 索引時,
        #   本查詢每檔股票 0.1s 全表掃描 (EXPLAIN 實測 SCAN); 冪等確保一次後 <0.1ms
        from core.db_helper import ensure_index
        ensure_index(db_path, "idx_inst_code_date", "institutional_daily", "code, trade_date DESC")
        with db_session(db_path) as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT trade_date, foreign_net, trust_net, COALESCE(dealer_prop_net, 0)
                FROM institutional_daily
                WHERE code = ?
                ORDER BY trade_date ASC
            """, (clean_id,))
            inst_rows = {r[0]: (r[1] or 0, r[2] or 0, r[3] or 0) for r in cur.fetchall()}

        # ── 法人在倉庫存動態流 (Active Position Dynamic Cost Model) ──
        # 解決傳統算法在法人大舉賣超減碼時，舊成本死板加總的歷史漏洞
        it_pos = 0.0
        it_cost = 0.0
        fn_pos = 0.0
        fn_cost = 0.0
        dp_pos = 0.0
        dp_cost = 0.0

        for i, d_str in enumerate(dates):
            if d_str in inst_rows:
                fn_net, it_net, dp_net = inst_rows[d_str]
                tp = (highs[i] + lows[i] + closes[i]) / 3.0
                # 2026-10-06 修復: institutional_daily 資料表存儲之三大法人買賣超差額一律為股數
                # 舊碼 >50000 才 /1000 的啟發式會導致 1~50,000 股的法人交易被誤當成「張」，權重暴增 1000 倍。
                # 與 broker_chip L436-441 對齊，一律除以 1000.0 換算為張數。
                it_lots = it_net / 1000.0
                fn_lots = fn_net / 1000.0
                dp_lots = dp_net / 1000.0
                
                # 投信在庫存動態更新
                if it_lots > 0:
                    new_pos = it_pos + it_lots
                    it_cost = (it_pos * it_cost + it_lots * tp) / new_pos if new_pos > 0 else tp
                    it_pos = new_pos
                elif it_lots < 0:
                    it_pos = max(0.0, it_pos + it_lots)
                    if it_pos <= 0.0:
                        it_cost = tp

                # 外資在庫存動態更新
                if fn_lots > 0:
                    new_pos = fn_pos + fn_lots
                    fn_cost = (fn_pos * fn_cost + fn_lots * tp) / new_pos if new_pos > 0 else tp
                    fn_pos = new_pos
                elif fn_lots < 0:
                    fn_pos = max(0.0, fn_pos + fn_lots)
                    if fn_pos <= 0.0:
                        fn_cost = tp

                # 自營商自行買賣在庫存動態更新
                if dp_lots > 0:
                    new_pos = dp_pos + dp_lots
                    dp_cost = (dp_pos * dp_cost + dp_lots * tp) / new_pos if new_pos > 0 else tp
                    dp_pos = new_pos
                elif dp_lots < 0:
                    dp_pos = max(0.0, dp_pos + dp_lots)
                    if dp_pos <= 0.0:
                        dp_cost = tp

        # 投信動態持倉成本
        if it_pos >= 10.0:
            it_pnl = ((current_price - it_cost) / it_cost) * 100.0 if it_cost > 0 else 0.0
            res['has_trust_cost'] = True
            res['trust_cost'] = round(it_cost, 2)
            res['trust_pnl_pct'] = round(it_pnl, 1)
            res['trust_active_lots'] = round(it_pos, 1)
            
            now = datetime.now()
            is_quarter_end = now.month in (3, 6, 9, 12)
            if is_quarter_end and it_pnl >= 8.0:
                res['trust_radar'] = f"[突破]【投信季底作帳標的 (浮盈 {it_pnl:+.1f}%)】投信在倉 {it_pos:,.0f}張獲利豐厚，季底積極衝刺拉抬作帳！"
            elif is_quarter_end and it_pnl <= -8.0:
                res['trust_radar'] = f"[警告]【投信結帳砍倉警戒 (浮虧 {it_pnl:+.1f}%)】投信在倉 {it_pos:,.0f}張套牢，面臨季底內控強迫停損砍倉！"
            elif it_pnl >= 0:
                res['trust_radar'] = f"[風控防護]【投信處於獲利鎖碼區 (在倉 {it_pos:,.0f}張，浮盈 {it_pnl:+.1f}%)】"
            else:
                res['trust_radar'] = f"[警告]【投信輕度浮虧防守中 (在倉 {it_pos:,.0f}張，浮虧 {it_pnl:+.1f}%)】"

        # 外資動態持倉成本
        if fn_pos >= 50.0:
            fn_pnl = ((current_price - fn_cost) / fn_cost) * 100.0 if fn_cost > 0 else 0.0
            res['has_foreign_cost'] = True
            res['foreign_cost'] = round(fn_cost, 2)
            res['foreign_pnl_pct'] = round(fn_pnl, 1)
            res['foreign_active_lots'] = round(fn_pos, 1)

        # 自營商自行買賣動態成本
        if dp_pos >= 30.0:
            dp_pnl = ((current_price - dp_cost) / dp_cost) * 100.0 if dp_cost > 0 else 0.0
            res['has_dealer_prop_cost'] = True
            res['dealer_prop_cost'] = round(dp_cost, 2)
            res['dealer_prop_pnl_pct'] = round(dp_pnl, 1)
            res['dealer_prop_active_lots'] = round(dp_pos, 1)

    except Exception:
        pass

    return res

def calc_cost_resonance_band(cost_candidates: Dict[str, float],
                             current_price: float,
                             tolerance_pct: float = 0.025) -> Dict[str, Any]:
    """
    多週期成本共振與鈦金防守帶模型 (Multi-Cost Resonance Band & Titanium Floor)
    聚類所有成本線，找出重疊度最高之機構防線，精算磁吸與排斥度
    """
    valid_costs = {k: v for k, v in cost_candidates.items() if v and v > 0}
    if not valid_costs:
        return {
            'resonance_level': 'NONE',
            'label': '無顯著成本共振',
            'cluster_range': (current_price, current_price),
            'cluster_center': current_price,
            'density_count': 0,
            'magnet_pull_pct': 0.0,
            'desc': '無多機構成本共振。'
        }

    costs_list = sorted(valid_costs.items(), key=lambda x: x[1])
    
    best_cluster = []
    for i in range(len(costs_list)):
        curr_clust = [costs_list[i]]
        base_p = costs_list[i][1]
        for j in range(len(costs_list)):
            if i != j and abs(costs_list[j][1] - base_p) / base_p <= tolerance_pct:
                curr_clust.append(costs_list[j])
        if len(curr_clust) > len(best_cluster):
            best_cluster = curr_clust

    density_count = len(best_cluster)
    clust_prices = [p for _, p in best_cluster]
    min_c = min(clust_prices)
    max_c = max(clust_prices)
    center_c = sum(clust_prices) / float(len(clust_prices))

    magnet_pull_pct = ((current_price - center_c) / center_c) * 100.0
    clust_names = "、".join([name for name, _ in best_cluster])

    if density_count >= 4:
        resonance_level = "TITANIUM_RESONANCE"
        label = f"[核心價值]【鈦金級多機構共振鐵底 ({density_count}重共振)】"
        desc = f"包含 [{clust_names}] 密集匯聚於 [${min_c:.2f} ~ ${max_c:.2f}] (中軸 ${center_c:.2f})，多方防守共識極強，擊穿難度極高。"
    elif density_count >= 3:
        resonance_level = "STRONG_RESONANCE"
        label = f"[風控防護]【強固多重成本防守區 ({density_count}重共振)】"
        desc = f"包含 [{clust_names}] 匯聚於 [${min_c:.2f} ~ ${max_c:.2f}]，構成波段核心防護帶。"
    else:
        resonance_level = "NORMAL_SPREAD"
        label = f"[平衡]【常態成本離散分佈】"
        desc = f"主要成本分散於 [${min_c:.2f} ~ ${max_c:.2f}]，未見高度集中共振。"

    if abs(magnet_pull_pct) <= 2.5:
        magnet_desc = f"現價緊貼共振中軸 ({magnet_pull_pct:+.1f}%)，處於籌碼極致安全甜蜜區。"
    elif magnet_pull_pct > 10.0:
        magnet_desc = f"現價高於共振中軸 +{magnet_pull_pct:.1f}%，注意短線高檔獲利回吐均值回歸拉力。"
    elif magnet_pull_pct < -6.0:
        magnet_desc = f"現價低於共振中軸 {magnet_pull_pct:.1f}%，跌破機構防守帶，存在強烈向上均值修復磁吸動能。"
    else:
        magnet_desc = f"現價距共振帶 {magnet_pull_pct:+.1f}%，處於常態偏離區間。"

    return {
        'resonance_level': resonance_level,
        'label': label,
        'cluster_range': (round(min_c, 2), round(max_c, 2)),
        'cluster_center': round(center_c, 2),
        'density_count': density_count,
        'clustered_names': clust_names,
        'magnet_pull_pct': round(magnet_pull_pct, 1),
        'desc': f"{desc} {magnet_desc}"
    }

def analyze_institutional_cost_profile(symbol: str,
                                       dates: List[str],
                                       highs: List[float],
                                       lows: List[float],
                                       closes: List[float],
                                       volumes: List[float],
                                       avwap_cost: Optional[float] = None,
                                       poc_cost: Optional[float] = None,
                                       margin_cost: Optional[float] = None,
                                       db_path: str = DB_PATH) -> Dict[str, Any]:
    """
    全維度機構成本深度整合分析 (Institutional Cost Profile Master Function)
    """
    if not closes:
        return {
            'symbol': symbol,
            'current_price': 0.0,
            'curr_price': 0.0,
            'decay_cost': None,
            'winner_trapped': None,
            'winner_trapped_matrix': None,
            'segmented_costs': None,
            'titanium_defense': None,
            'gravity_state': None,
            'resonance_band': None,
            'cost_candidates': []
        }
    curr_price = closes[-1]
    total_shares = get_total_shares_from_tdcc(symbol, db_path)

    # 1. 換手率指數衰減真持倉成本
    decay_res = calc_turnover_decay_cost(highs, lows, closes, volumes, total_shares_lots=total_shares)

    # 2. 全市場獲利盤與套牢盤勝率矩陣
    winner_res = calc_winner_trapped_ratio(highs, lows, closes, volumes, curr_price)

    # 3. 法人分層成本 (投信/外資)
    seg_res = calc_segmented_institutional_costs(symbol, dates, highs, lows, closes, volumes, curr_price, db_path)
    if margin_cost and margin_cost > 0:
        seg_res['has_margin_cost'] = True
        seg_res['margin_cost'] = round(margin_cost, 2)
        seg_res['margin_pnl_pct'] = round(((curr_price - margin_cost) / margin_cost) * 100.0, 1)

    # 4. 多機構成本共振與鈦金防守帶
    cost_candidates = {
        '換手衰減成本': decay_res.get('decayed_vwap'),
        '20日短波均價': round(sum(closes[-20:]) / min(len(closes), 20), 2) if closes else 0.0,
    }
    if avwap_cost and avwap_cost > 0:
        cost_candidates['事件AVWAP'] = round(avwap_cost, 2)
    if poc_cost and poc_cost > 0:
        cost_candidates['POC核心控盤價'] = round(poc_cost, 2)
    if seg_res.get('has_margin_cost'):
        cost_candidates['融資成本'] = seg_res['margin_cost']
    if seg_res.get('has_trust_cost'):
        cost_candidates['投信成本'] = seg_res['trust_cost']
    if seg_res.get('has_foreign_cost'):
        cost_candidates['外資成本'] = seg_res['foreign_cost']

    resonance_res = calc_cost_resonance_band(cost_candidates, curr_price)

    return {
        'symbol': symbol,
        'current_price': curr_price,
        'decay_cost': decay_res,
        'winner_trapped': winner_res,
        'segmented_costs': seg_res,
        'resonance_band': resonance_res,
        'cost_candidates': cost_candidates
    }

