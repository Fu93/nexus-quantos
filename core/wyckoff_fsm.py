# -*- coding: utf-8 -*-
"""
core/wyckoff_fsm.py
威科夫操盤法 (Wyckoff Method) Phase A ~ Phase E 有限狀態機與拍賣結構引擎
================================================================================
純 Python 標準庫實作，零外部 C/C++ 重型依賴。

理論背景：
威科夫方法本質是大型機構資金（Smart Money / Composite Operator）在二級市場進行
「吸籌 (Accumulation)」與「派發 (Distribution)」的完整拍賣生命週期有限狀態機。

五大核心階段 (Phases)：
1. Phase A (Stopping Action 止跌/止漲高潮):
   - 吸籌：PS (初始支撐) -> SC (賣力高潮，天量長下影) -> AR (自然反彈確立TR_High) -> ST (二次測試縮量確立TR_Low)
   - 派發：PSY (初始供應) -> BC (買力高潮) -> AR (自然暴跌確立TR_Low) -> ST (二次測試確立TR_High)
2. Phase B (Building the Cause 消耗浮額震盪):
   - 在 [TR_Low, TR_High] 區間內橫盤震盪 K >= 12 根 K 棒，整體成交量相較 Phase A 明顯萎縮。
3. Phase C (Testing / The Trap 終極洗盤陷阱):
   - 吸籌：Spring (彈簧效應 / 破底翻) 或 Shakeout (震倉)，摜破 TR_Low 後迅速被大陽線拉回。
   - 派發：UTAD (Upthrust After Distribution 假突破真出貨 / 破頂翻)，突破 TR_High 後迅速跌回。
4. Phase D (Sign of Strength / Weakness 區間內脫離與最後回測):
   - 吸籌：SOS (強勢信號，大實體放量突破 TR_High) -> LPS (最後支撐點，縮量回踩不破)。
   - 派發：SOW (弱勢跌破) -> LPSY (最後供應點，縮量反彈遇阻)。
5. Phase E (Markup / Markdown 主升/主跌趨勢展開):
   - 脫離區間進入單邊趨勢，回檔皆為極淺縮量。
"""

import math
from typing import List, Dict, Any, Optional, Tuple
from dataclasses import dataclass, field, asdict


@dataclass
class WyckoffStructureReport:
    """威科夫市場結構與階段判定報告"""
    regime: str                          # 'ACCUMULATION' | 'DISTRIBUTION' | 'NEUTRAL'
    current_phase: str                  # 'PHASE_A' | 'PHASE_B' | 'PHASE_C_SPRING' | 'PHASE_C_UTAD' | 'PHASE_D_SOS' | 'PHASE_D_SOW' | 'PHASE_E_MARKUP' | 'PHASE_E_MARKDOWN' | 'NEUTRAL'
    phase_name: str                     # 中文描述
    trading_range: Dict[str, float]     # {'tr_high': float, 'tr_low': float, 'width_pct': float}
    events: List[Dict[str, Any]]        # 依序偵測到之威科夫標記事件清單
    spring_detected: bool               # 是否偵測到 Phase C Spring 破底翻
    sos_detected: bool                  # 是否偵測到 Phase D SOS 強勢信號
    utad_detected: bool                 # 是否偵測到 Phase C UTAD 破頂翻
    confidence_score: float             # 結構確立置信度 (0.0 ~ 100.0)
    action_signal: str                  # 'SPRING_BUY' | 'LPS_CONFIRM' | 'SOS_BREAKOUT' | 'UTAD_EXIT' | 'NEUTRAL'
    invalidation_price: Optional[float] = None # 結構失效停損位
    target_price: Optional[float] = None       # 形態測距或目標價
    diagnostics: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class WyckoffFSM:
    """威科夫拍賣生命週期有限狀態機引擎"""

    @staticmethod
    def analyze(
        dates: List[str],
        o: List[float],
        h: List[float],
        l: List[float],
        c: List[float],
        v: List[float],
        lookback: int = 60
    ) -> WyckoffStructureReport:
        """
        全量分析 K 線序列，識別威科夫拍賣階段與標記事件。
        
        參數:
            dates, o, h, l, c, v: OHLCV 序列 (等長)
            lookback: 分析回顧期 (預設 60 根 K 棒)
        """
        n = len(c)
        if n < 25 or len(o) != n or len(h) != n or len(l) != n or len(v) != n:
            return WyckoffStructureReport(
                regime='NEUTRAL',
                current_phase='NEUTRAL',
                phase_name='數據量不足 (需至少25根K線)',
                trading_range={'tr_high': 0.0, 'tr_low': 0.0, 'width_pct': 0.0},
                events=[],
                spring_detected=False,
                sos_detected=False,
                utad_detected=False,
                confidence_score=30.0,
                action_signal='NEUTRAL',
                diagnostics=['Insufficient bars for Wyckoff analysis']
            )

        start_idx = max(0, n - lookback)
        curr_price = c[-1]

        # 1. 基礎量能移動均線
        vol_ma20 = []
        for i in range(n):
            w = v[max(0, i - 19): i + 1]
            vol_ma20.append(sum(w) / len(w) if w else v[i])

        # 2. 檢測是否具備前置波段
        # 前置下跌檢定 (供吸籌判定)
        high_prior = max(h[start_idx: start_idx + max(5, (n - start_idx) // 2)])
        prior_drop_pct = (high_prior - min(l[start_idx:])) / (high_prior + 1e-9) * 100.0

        # 前置上漲檢定 (供派發判定)
        low_prior = min(l[start_idx: start_idx + max(5, (n - start_idx) // 2)])
        prior_rally_pct = (max(h[start_idx:]) - low_prior) / (low_prior + 1e-9) * 100.0

        # 3. 尋找可能的 SC (Selling Climax) 或 BC (Buying Climax)
        # SC: 成交量 >= 1.8x MA20，長下影線 (lower wick >= 30% bar range)，且處於波段低檔
        events = []
        sc_candidates = []
        bc_candidates = []

        for i in range(start_idx, n - 3):
            bar_range = max(1e-4, h[i] - l[i])
            lower_wick = min(o[i], c[i]) - l[i]
            upper_wick = h[i] - max(o[i], c[i])
            vol_ratio = v[i] / (vol_ma20[i] + 1e-9)

            # SC 判別
            if vol_ratio >= 1.8 and (lower_wick / bar_range) >= 0.30:
                sc_candidates.append(i)

            # BC 判別
            if vol_ratio >= 1.8 and (upper_wick / bar_range) >= 0.30:
                bc_candidates.append(i)

        # 優先判定吸籌 Accumulation 結構
        is_accum_candidate = prior_drop_pct >= 10.0 and len(sc_candidates) > 0
        is_dist_candidate = prior_rally_pct >= 12.0 and len(bc_candidates) > 0

        # 預設箱體
        recent_low = min(l[start_idx:])
        recent_high = max(h[start_idx:])
        tr_low = recent_low
        tr_high = recent_high

        # --------------------------------------------------------------------
        # 4. 吸籌結構深度分析 (Accumulation Pipeline)
        # --------------------------------------------------------------------
        if is_accum_candidate or (not is_dist_candidate and prior_drop_pct >= 8.0):
            sc_idx = sc_candidates[0] if sc_candidates else start_idx
            # 記錄 SC
            events.append({
                'name': 'SC',
                'idx': sc_idx,
                'price': l[sc_idx],
                'volume': v[sc_idx],
                'date': dates[sc_idx],
                'desc': '賣力高潮 (Selling Climax: 爆量長下影低吸)'
            })
            tr_low = l[sc_idx]

            # 尋找 AR (Automatic Rally: SC 之後的反彈波段頂)
            ar_idx = sc_idx
            ar_high = l[sc_idx]
            for i in range(sc_idx + 1, min(n - 1, sc_idx + 15)):
                if h[i] > ar_high:
                    ar_high = h[i]
                    ar_idx = i

            rebound_pct = (ar_high - tr_low) / (tr_low + 1e-9) * 100.0
            if rebound_pct >= 4.0:
                tr_high = ar_high
                events.append({
                    'name': 'AR',
                    'idx': ar_idx,
                    'price': ar_high,
                    'volume': v[ar_idx],
                    'date': dates[ar_idx],
                    'desc': f'自然反彈 (Automatic Rally: 反彈 {rebound_pct:.1f}% 確立區間上緣)'
                })

            # 尋找 ST (Secondary Test: 回測 SC 低點附近但量能萎縮)
            st_found = False
            st_idx = ar_idx
            for i in range(ar_idx + 1, min(n, ar_idx + 20)):
                dist_to_sc = (l[i] - tr_low) / (tr_low + 1e-9)
                if abs(dist_to_sc) <= 0.035 and v[i] <= 0.85 * v[sc_idx]:
                    events.append({
                        'name': 'ST',
                        'idx': i,
                        'price': l[i],
                        'volume': v[i],
                        'date': dates[i],
                        'desc': '二次測試 (Secondary Test: 縮量回測支撐不破)'
                    })
                    st_found = True
                    st_idx = i
                    break

            # 檢查 Phase C: Spring (破底翻 / 彈簧效應)
            # 條件：在 ST 之後，某根 K 棒跌破 tr_low，但 1~3 根內收復
            spring_detected = False
            spring_idx = None
            for i in range(max(st_idx + 1, sc_idx + 3), n):
                if l[i] < tr_low * 0.998:  # 實質跌破或打穿下緣
                    # 檢查後續 3 根內收復
                    for k in range(i, min(n, i + 4)):
                        if c[k] > tr_low:
                            spring_detected = True
                            spring_idx = i
                            events.append({
                                'name': 'SPRING',
                                'idx': i,
                                'price': l[i],
                                'volume': v[i],
                                'date': dates[i],
                                'desc': f'彈簧效應 (Spring 破底翻: 摜破 {tr_low:.2f} 於第 {k-i+1} 根強勢收復)'
                            })
                            break
                if spring_detected:
                    break

            # 檢查 Phase D: SOS (Sign of Strength 強勢放量突破 TR_High)
            sos_detected = False
            lps_detected = False
            for i in range(sc_idx + 5, n):
                if c[i] > tr_high and v[i] >= 1.5 * vol_ma20[i]:
                    sos_detected = True
                    events.append({
                        'name': 'SOS',
                        'idx': i,
                        'price': c[i],
                        'volume': v[i],
                        'date': dates[i],
                        'desc': f'強勢信號 (Sign of Strength: 放量長陽衝破區間上緣 {tr_high:.2f})'
                    })
                    # 檢查是否有 LPS (Last Point of Support 縮量回測)
                    for j in range(i + 1, n):
                        if l[j] >= tr_high * 0.985 and v[j] < vol_ma20[j] * 0.9:
                            lps_detected = True
                            events.append({
                                'name': 'LPS',
                                'idx': j,
                                'price': l[j],
                                'volume': v[j],
                                'date': dates[j],
                                'desc': f'最後支撐點 (Last Point of Support: 縮量回踩突破位 {tr_high:.2f} 不破)'
                            })
                            break
                    break

            # 綜合判定吸籌所處階段
            width_pct = (tr_high - tr_low) / (tr_low + 1e-9) * 100.0
            tr_dict = {'tr_high': round(tr_high, 2), 'tr_low': round(tr_low, 2), 'width_pct': round(width_pct, 2)}

            if sos_detected and curr_price > tr_high:
                # 脫離箱體進入 Phase E (Markup)
                conf = 88.0 if lps_detected else 82.0
                return WyckoffStructureReport(
                    regime='ACCUMULATION',
                    current_phase='PHASE_E_MARKUP',
                    phase_name='Phase E: 主升脫離 (Markup 主升趨勢展開)',
                    trading_range=tr_dict,
                    events=events,
                    spring_detected=spring_detected,
                    sos_detected=True,
                    utad_detected=False,
                    confidence_score=conf,
                    action_signal='LPS_CONFIRM' if lps_detected else 'SOS_BREAKOUT',
                    invalidation_price=round(tr_high * 0.98, 2),
                    target_price=round(tr_high + (tr_high - tr_low), 2),
                    diagnostics=['Wyckoff Accumulation markup in progress']
                )

            if sos_detected:
                return WyckoffStructureReport(
                    regime='ACCUMULATION',
                    current_phase='PHASE_D_SOS',
                    phase_name='Phase D: 區間突破 (Sign of Strength 放量啟動)',
                    trading_range=tr_dict,
                    events=events,
                    spring_detected=spring_detected,
                    sos_detected=True,
                    utad_detected=False,
                    confidence_score=80.0,
                    action_signal='SOS_BREAKOUT',
                    invalidation_price=round(tr_low, 2),
                    target_price=round(tr_high + (tr_high - tr_low), 2),
                    diagnostics=['Wyckoff Accumulation Phase D SOS confirmed']
                )

            if spring_detected:
                # 取得最近一次 Spring 事件
                spring_ev = [e for e in events if e['name'] == 'SPRING'][-1]
                spring_age = n - 1 - spring_ev['idx']
                # KeyBar 機構級半衰期與失效守衛 (規格書第 10 節精神):
                # 1. 若距離 Spring 已超過 8 根 K 棒且尚未走出區間 -> 降為 Phase B 震盪，避免發出殭屍買訊
                # 2. 若當前收盤再度跌破 Spring 最低點 -> 破位失效
                spring_low = spring_ev['price']
                if curr_price < spring_low:
                    # 結構已遭摜破
                    return WyckoffStructureReport(
                        regime='ACCUMULATION',
                        current_phase='PHASE_B',
                        phase_name='Phase B: 吸籌破位重構 (Spring 跌破失效)',
                        trading_range=tr_dict,
                        events=events,
                        spring_detected=False,
                        sos_detected=False,
                        utad_detected=False,
                        confidence_score=40.0,
                        action_signal='NEUTRAL',
                        invalidation_price=round(spring_low * 0.985, 2),
                        target_price=round(tr_high, 2),
                        diagnostics=[f'Wyckoff Spring invalidated: curr_price {curr_price:.2f} < spring_low {spring_low:.2f}']
                    )

                if spring_age > 8:
                    # 超過 8 根 K 棒已無彈簧時效爆發力，歸入 Phase B 震盪吸收
                    return WyckoffStructureReport(
                        regime='ACCUMULATION',
                        current_phase='PHASE_B',
                        phase_name='Phase B: 橫盤籌碼沉澱 (Spring 動能已吸收過期)',
                        trading_range=tr_dict,
                        events=events,
                        spring_detected=True,
                        sos_detected=False,
                        utad_detected=False,
                        confidence_score=65.0,
                        action_signal='NEUTRAL',
                        invalidation_price=round(spring_low * 0.985, 2),
                        target_price=round(tr_high, 2),
                        diagnostics=[f'Wyckoff Phase C Spring decayed: age={spring_age} bars > 8']
                    )

                # 在有效時限內 (FRESH 1~8 根)，保持 Phase C 活躍訊號
                return WyckoffStructureReport(
                    regime='ACCUMULATION',
                    current_phase='PHASE_C_SPRING',
                    phase_name=f'Phase C: 彈簧洗盤 (Spring 破底翻終極誘空, 第 {spring_age} 棒)',
                    trading_range=tr_dict,
                    events=events,
                    spring_detected=True,
                    sos_detected=False,
                    utad_detected=False,
                    confidence_score=85.0,
                    action_signal='SPRING_BUY',
                    invalidation_price=round(spring_low * 0.985, 2),
                    target_price=round(tr_high, 2),
                    diagnostics=['Wyckoff Phase C Spring trigger active']
                )

            if st_found and (n - sc_idx) >= 10:
                return WyckoffStructureReport(
                    regime='ACCUMULATION',
                    current_phase='PHASE_B',
                    phase_name='Phase B: 籌碼洗淨 (Building Cause 區間震盪消化浮額)',
                    trading_range=tr_dict,
                    events=events,
                    spring_detected=False,
                    sos_detected=False,
                    utad_detected=False,
                    confidence_score=68.0,
                    action_signal='NEUTRAL',
                    invalidation_price=round(tr_low * 0.98, 2),
                    target_price=round(tr_high, 2),
                    diagnostics=['Wyckoff Accumulation Phase B range-bound']
                )

            return WyckoffStructureReport(
                regime='ACCUMULATION',
                current_phase='PHASE_A',
                phase_name='Phase A: 止跌初步 (Stopping Action 賣力初竭)',
                trading_range=tr_dict,
                events=events,
                spring_detected=False,
                sos_detected=False,
                utad_detected=False,
                confidence_score=60.0,
                action_signal='NEUTRAL',
                invalidation_price=round(tr_low * 0.97, 2),
                target_price=round(tr_high, 2),
                diagnostics=['Wyckoff Phase A stopping action detected']
            )

        # --------------------------------------------------------------------
        # 5. 派發結構檢定 (Distribution Pipeline)
        # --------------------------------------------------------------------
        if is_dist_candidate:
            bc_idx = bc_candidates[0] if bc_candidates else start_idx
            events.append({
                'name': 'BC',
                'idx': bc_idx,
                'price': h[bc_idx],
                'volume': v[bc_idx],
                'date': dates[bc_idx],
                'desc': '買力高潮 (Buying Climax: 爆量長上影天花板)'
            })
            tr_high = h[bc_idx]

            # 檢測 UTAD (Upthrust After Distribution 破頂翻)
            utad_detected = False
            for i in range(bc_idx + 3, n):
                if h[i] > tr_high * 1.002:
                    for k in range(i, min(n, i + 4)):
                        if c[k] < tr_high:
                            utad_detected = True
                            events.append({
                                'name': 'UTAD',
                                'idx': i,
                                'price': h[i],
                                'volume': v[i],
                                'date': dates[i],
                                'desc': f'派發假突破 (UTAD 破頂翻: 假突破 {tr_high:.2f} 誘多後迅即跳水)'
                            })
                            break
                if utad_detected:
                    break

            width_pct = (tr_high - tr_low) / (tr_low + 1e-9) * 100.0
            tr_dict = {'tr_high': round(tr_high, 2), 'tr_low': round(tr_low, 2), 'width_pct': round(width_pct, 2)}

            if utad_detected:
                utad_ev = [e for e in events if e['name'] == 'UTAD'][-1]
                utad_age = n - 1 - utad_ev['idx']
                if utad_age > 8:
                    # UTAD 發生過久，時效半衰
                    return WyckoffStructureReport(
                        regime='DISTRIBUTION',
                        current_phase='PHASE_B',
                        phase_name='Phase B: 派發高位橫盤 (UTAD 破頂翻時效已過)',
                        trading_range=tr_dict,
                        events=events,
                        spring_detected=False,
                        sos_detected=False,
                        utad_detected=True,
                        confidence_score=60.0,
                        action_signal='NEUTRAL',
                        invalidation_price=round(tr_high * 1.02, 2),
                        target_price=round(tr_low, 2),
                        diagnostics=[f'Wyckoff UTAD decayed: age={utad_age} bars > 8']
                    )

                return WyckoffStructureReport(
                    regime='DISTRIBUTION',
                    current_phase='PHASE_C_UTAD',
                    phase_name=f'Phase C: 派發假突破 (UTAD 破頂翻誘多陷阱, 第 {utad_age} 棒)',
                    trading_range=tr_dict,
                    events=events,
                    spring_detected=False,
                    sos_detected=False,
                    utad_detected=True,
                    confidence_score=82.0,
                    action_signal='UTAD_EXIT',
                    invalidation_price=round(tr_high * 1.02, 2),
                    target_price=round(tr_low, 2),
                    diagnostics=['Wyckoff Distribution Phase C UTAD active']
                )

        # --------------------------------------------------------------------
        # 6. 中性無序結構 (Neutral / Undefined Range)
        # --------------------------------------------------------------------
        width_pct = (recent_high - recent_low) / (recent_low + 1e-9) * 100.0
        return WyckoffStructureReport(
            regime='NEUTRAL',
            current_phase='NEUTRAL',
            phase_name='無序或整理 (結構特徵未達機構吸籌/派發閥值)',
            trading_range={'tr_high': round(recent_high, 2), 'tr_low': round(recent_low, 2), 'width_pct': round(width_pct, 2)},
            events=[],
            spring_detected=False,
            sos_detected=False,
            utad_detected=False,
            confidence_score=50.0,
            action_signal='NEUTRAL',
            diagnostics=['No distinct Wyckoff cycle detected']
        )
