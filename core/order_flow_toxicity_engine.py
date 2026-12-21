# -*- coding: utf-8 -*-
"""
core/order_flow_toxicity_engine.py
動態訂單流不平衡 (OFI) 與成交量同步知情交易毒性 (VPIN) 引擎
================================================================================
純 Python 標準庫實作，零外部依賴。

理論背景：
1. 多檔動態訂單流不平衡 (Multi-Level Order Flow Imbalance, OFI):
   Cont, Kukanov & Stoikov (Journal of Financial Econometrics 2014)
   靜態掛單簿常受假大單欺騙，OFI 追蹤每一檔掛單量在價格變化下的連續增量：
   - Bid 端：若 P_b 升高 → +q_b；若 P_b 不變 → Δq_b；若 P_b 下跌 → -q_prev
   - Ask 端：若 P_a 下跌 → -q_a；若 P_a 不變 → -Δq_a；若 P_a 升高 → +q_prev
   多檔加權：OFI = Σ (1/k) * (ΔBid_k + ΔAsk_k), k=1..5
2. 成交量同步知情交易毒性 (Volume-Synchronized Probability of Toxicity, VPIN):
   Easley, López de Prado, & O'Hara (Review of Financial Studies 2012)
   - 在成交量時鐘（Volume Time）下採樣，將連續交易劃分為固定容量的 Volume Buckets (V)。
   - Bulk Volume Classification (BVC):
     V_buy = V * Φ(ΔP / σ_ΔP), V_sell = V - V_buy
     其中 Φ(z) = 0.5 * (1 + erf(z / sqrt(2))) 為標準正態累積分布函式。
   - VPIN = [Σ_{τ=1}^N |V_buy(τ) - V_sell(τ)|] / (N * V)
   - VPIN > 0.35 預警知情大單（Informed Traders）正進行單向無情掠奪，做市商將撤單導致流動性閃崩。
"""

import math
from typing import Dict, Any, Optional, List, Tuple
from dataclasses import dataclass, field, asdict


def _norm_cdf(z: float) -> float:
    """純 Python 標準正態累積分布函式 Φ(z)"""
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


@dataclass
class OFIAnalysisResult:
    """多檔 OFI 分析結果"""
    level1_ofi: float                 # 第一檔 OFI 增量
    multi_level_ofi: float            # 5檔距離加權 OFI
    rolling_ofi_sum: float            # 滾動累計 OFI
    ofi_zscore: float                 # OFI 標準化 Z-Score
    order_flow_state: str             # 'AGGRESSIVE_BUY' | 'AGGRESSIVE_SELL' | 'NEUTRAL'
    bid_flow_component: float         # 買方驅動分量
    ask_flow_component: float         # 賣方驅動分量
    narrative: str                    # 人類可讀訂單流分析


@dataclass
class VPINAnalysisResult:
    """VPIN 知情交易毒性結果"""
    vpin: float                       # 當前 VPIN 指數 (0.0 ~ 1.0)
    toxicity_level: str               # 'LOW_NOISE' | 'MODERATE' | 'HIGH_TOXICITY'
    is_toxicity_hazard: bool          # 是否觸發知情交易毒性熔斷警報 (VPIN > 0.35)
    bucket_volume: float              # 單桶成交量容量 (V)
    num_buckets: int                  # 採樣桶數 (N)
    buy_volume_total: float           # 視窗內買方主導量
    sell_volume_total: float          # 視窗內賣方主導量
    adverse_selection_risk: str       # 做市商逆向選擇風險評估
    narrative: str                    # 人類可讀毒性診斷
    buy_ratio: float = 0.5            # 視窗內買盤佔比
    sell_ratio: float = 0.5           # 視窗內賣盤佔比
    flow_direction: str = 'BALANCED'  # 'BUY_DOMINANT' | 'SELL_DOMINANT' | 'BALANCED'
    is_toxic_sell_hazard: bool = False # 做多逆向選擇致命拋盤 (VPIN >= 0.40 且 SELL_DOMINANT)
    is_toxic_buy_momentum: bool = False # 知情大單積極吃貨 (VPIN >= 0.40 且 BUY_DOMINANT)


@dataclass
class MicrostructureToxicityCard:
    """微觀訂單流與毒性綜合診斷卡"""
    symbol: str
    ofi: OFIAnalysisResult
    vpin: VPINAnalysisResult
    is_flow_veto_triggered: bool      # 是否觸發訂單流微觀一票否決
    veto_reason: str                  # 否決原因
    verdict: str                      # 一句話微觀結構總結

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "ofi": asdict(self.ofi),
            "vpin": asdict(self.vpin),
            "is_flow_veto_triggered": self.is_flow_veto_triggered,
            "veto_reason": self.veto_reason,
            "verdict": self.verdict
        }


class OrderFlowToxicityEngine:
    """動態訂單流不平衡與知情交易毒性引擎"""

    VPIN_HIGH_THRESHOLD = 0.35        # VPIN 高毒性門檻
    VPIN_LOW_THRESHOLD = 0.20         # VPIN 低毒性正常門檻
    OFI_EXTREME_SELL_Z = -1.80        # OFI 極端賣壓 Z 門檻
    OFI_EXTREME_BUY_Z = 1.80          # OFI 極端買壓 Z 門檻

    @classmethod
    def compute_level_ofi(
        cls,
        bids_curr: List[Tuple[float, int]],
        asks_curr: List[Tuple[float, int]],
        bids_prev: List[Tuple[float, int]],
        asks_prev: List[Tuple[float, int]],
        depth_levels: int = 5,
        historical_ofi_series: Optional[List[float]] = None
    ) -> OFIAnalysisResult:
        """
        計算連續兩個快照間的多檔動態 OFI (Order Flow Imbalance)。

        參數:
            bids_curr: 當前買單簿 [(price, lots), ...] 降序
            asks_curr: 當前賣單簿 [(price, lots), ...] 升序
            bids_prev: 上一期買單簿
            asks_prev: 上一期賣單簿
            depth_levels: 計算檔數 (默認 5)
            historical_ofi_series: 歷史 OFI 數列 (用於計算 Z-Score)
        """
        if not bids_curr or not asks_curr or not bids_prev or not asks_prev:
            return OFIAnalysisResult(
                level1_ofi=0.0,
                multi_level_ofi=0.0,
                rolling_ofi_sum=0.0,
                ofi_zscore=0.0,
                order_flow_state='NEUTRAL',
                bid_flow_component=0.0,
                ask_flow_component=0.0,
                narrative='缺乏連續盤口快照，維持中性'
            )

        n_levels = min(depth_levels, len(bids_curr), len(asks_curr), len(bids_prev), len(asks_prev))
        weighted_ofi = 0.0
        bid_flow_total = 0.0
        ask_flow_total = 0.0
        level1_ofi = 0.0

        for k in range(n_levels):
            weight = 1.0 / (k + 1.0)
            p_b_curr, q_b_curr = bids_curr[k][0], float(bids_curr[k][1])
            p_b_prev, q_b_prev = bids_prev[k][0], float(bids_prev[k][1])
            p_a_curr, q_a_curr = asks_curr[k][0], float(asks_curr[k][1])
            p_a_prev, q_a_prev = asks_prev[k][0], float(asks_prev[k][1])

            # Bid OFI 計算 (Cont et al. 2014)
            if p_b_curr > p_b_prev:
                delta_b = q_b_curr
            elif p_b_curr == p_b_prev:
                delta_b = q_b_curr - q_b_prev
            else:
                delta_b = -q_b_prev

            # Ask OFI 計算
            if p_a_curr < p_a_prev:
                delta_a = -q_a_curr
            elif p_a_curr == p_a_prev:
                delta_a = -(q_a_curr - q_a_prev)
            else:
                delta_a = q_a_prev

            if k == 0:
                level1_ofi = delta_b + delta_a

            weighted_ofi += weight * (delta_b + delta_a)
            bid_flow_total += weight * delta_b
            ask_flow_total += weight * delta_a

        # 滾動累加與 Z-Score
        series = list(historical_ofi_series or [])
        series.append(weighted_ofi)
        recent_series = series[-60:] if len(series) >= 60 else series
        rolling_sum = sum(recent_series)

        if len(recent_series) >= 5:
            mean_ofi = sum(recent_series) / len(recent_series)
            var_ofi = sum((x - mean_ofi) ** 2 for x in recent_series) / (len(recent_series) - 1)
            std_ofi = math.sqrt(max(1e-6, var_ofi))
            ofi_zscore = (weighted_ofi - mean_ofi) / std_ofi
        else:
            ofi_zscore = 0.0

        if ofi_zscore >= cls.OFI_EXTREME_BUY_Z or weighted_ofi > 50.0:
            order_flow_state = 'AGGRESSIVE_BUY'
            narrative = f"【主動買流湧入】OFI Z-Score: {ofi_zscore:+.2f} (買方推升分量: {bid_flow_total:+.1f}張)，主力主動推升價格。"
        elif ofi_zscore <= cls.OFI_EXTREME_SELL_Z or weighted_ofi < -50.0:
            order_flow_state = 'AGGRESSIVE_SELL'
            narrative = f"【主動賣壓砸盤】OFI Z-Score: {ofi_zscore:+.2f} (賣方砸盤分量: {ask_flow_total:+.1f}張)，盤口湧現連續主動吃單拋售！"
        else:
            order_flow_state = 'NEUTRAL'
            narrative = f"【盤口訂單流均衡】OFI Z-Score: {ofi_zscore:+.2f}，無顯著單向極端衝擊。"

        return OFIAnalysisResult(
            level1_ofi=round(level1_ofi, 2),
            multi_level_ofi=round(weighted_ofi, 2),
            rolling_ofi_sum=round(rolling_sum, 2),
            ofi_zscore=round(ofi_zscore, 2),
            order_flow_state=order_flow_state,
            bid_flow_component=round(bid_flow_total, 2),
            ask_flow_component=round(ask_flow_total, 2),
            narrative=narrative
        )

    @classmethod
    def compute_vpin_from_bars(
        cls,
        closes: List[float],
        volumes: List[float],
        adv_20_volume: Optional[float] = None,
        num_buckets: int = 20
    ) -> VPINAnalysisResult:
        """
        利用分K或日K柱進行 Bulk Volume Classification (BVC) 計算 VPIN。

        參數:
            closes: 收盤價序列
            volumes: 成交量序列
            adv_20_volume: 20日均量 (用於動態定桶大小)
            num_buckets: 採樣桶數 (默認 20 桶)
        """
        n = min(len(closes), len(volumes))
        if n < 5:
            return VPINAnalysisResult(
                vpin=0.25,
                toxicity_level='MODERATE',
                is_toxicity_hazard=False,
                bucket_volume=1000.0,
                num_buckets=0,
                buy_volume_total=0.0,
                sell_volume_total=0.0,
                adverse_selection_risk='數據不足，無法評估',
                narrative='K線數據不足，無法計算 VPIN 毒性'
            )

        # 1. 決定單桶成交量 (Bucket Size V)
        total_vol = sum(volumes[-60:]) if n >= 60 else sum(volumes)
        avg_bar_vol = (sum(volumes[-20:]) / 20.0) if n >= 20 else (sum(volumes) / max(1, n))
        is_daily_scale = bool(adv_20_volume and adv_20_volume > 0 and (avg_bar_vol >= adv_20_volume * 0.25))

        if adv_20_volume and adv_20_volume > 0:
            if is_daily_scale:
                # 日K跨度時態：1 桶對齊 1 日均量，確保 20 桶採樣視窗涵蓋真實 20 日訂單流週期
                bucket_size = max(50.0, adv_20_volume * 1.0)
            else:
                # 日內高頻分K時態：標準 Easley 分桶 (ADV / num_buckets)
                bucket_size = max(50.0, adv_20_volume / max(1.0, float(num_buckets)))
        else:
            bucket_size = max(50.0, (total_vol / max(1, n)) * 1.5)

        # 2. 計算價格變化標準差 σ_ΔP
        price_diffs = [closes[i] - closes[i - 1] for i in range(1, n)]
        if not price_diffs:
            sigma_dp = 1.0
        else:
            mean_dp = sum(price_diffs) / len(price_diffs)
            var_dp = sum((d - mean_dp) ** 2 for d in price_diffs) / max(1, len(price_diffs) - 1)
            sigma_dp = math.sqrt(max(1e-6, var_dp))

        # 3. 按成交量時鐘聚合 Volume Buckets
        buckets_buy: List[float] = []
        buckets_sell: List[float] = []

        curr_bucket_vol = 0.0
        curr_buy_accum = 0.0
        curr_sell_accum = 0.0

        for i in range(1, n):
            c_curr = closes[i]
            c_prev = closes[i - 1]
            vol = volumes[i]
            if vol <= 0:
                continue

            # BVC 概率估計
            dp = c_curr - c_prev
            z = dp / sigma_dp if sigma_dp > 0 else 0.0
            p_buy = _norm_cdf(z)  # 主動買盤佔比
            p_buy = max(0.01, min(0.99, p_buy))

            remaining_vol = vol
            while remaining_vol > 0:
                needed = bucket_size - curr_bucket_vol
                fill = min(remaining_vol, needed)

                curr_buy_accum += fill * p_buy
                curr_sell_accum += fill * (1.0 - p_buy)
                curr_bucket_vol += fill
                remaining_vol -= fill

                if curr_bucket_vol >= bucket_size:
                    # 滿桶，存入列表
                    buckets_buy.append(curr_buy_accum)
                    buckets_sell.append(curr_sell_accum)
                    curr_bucket_vol = 0.0
                    curr_buy_accum = 0.0
                    curr_sell_accum = 0.0

        # 若最後一個未滿桶已超過半桶，也納入
        if curr_bucket_vol >= bucket_size * 0.5:
            buckets_buy.append(curr_buy_accum)
            buckets_sell.append(curr_sell_accum)

        if not buckets_buy:
            return VPINAnalysisResult(
                vpin=0.25,
                toxicity_level='MODERATE',
                is_toxicity_hazard=False,
                bucket_volume=round(bucket_size, 2),
                num_buckets=0,
                buy_volume_total=0.0,
                sell_volume_total=0.0,
                adverse_selection_risk='成交量不足以填滿單一量桶',
                narrative='成交量偏低，尚未填滿足夠量桶'
            )

        # 取最近 N 桶
        sample_buy = buckets_buy[-num_buckets:]
        sample_sell = buckets_sell[-num_buckets:]
        actual_k = len(sample_buy)

        # VPIN 計算：Σ |V_buy - V_sell| / (K * V)
        imbalance_sum = sum(abs(sample_buy[j] - sample_sell[j]) for j in range(actual_k))
        vpin = imbalance_sum / (actual_k * bucket_size)
        vpin = max(0.01, min(0.99, round(vpin, 4)))

        tot_b = sum(sample_buy)
        tot_s = sum(sample_sell)
        tot_vol_window = max(1e-6, tot_b + tot_s)
        buy_ratio = round(tot_b / tot_vol_window, 4)
        sell_ratio = round(tot_s / tot_vol_window, 4)

        if buy_ratio >= 0.58:
            flow_dir = 'BUY_DOMINANT'
        elif sell_ratio >= 0.58:
            flow_dir = 'SELL_DOMINANT'
        else:
            flow_dir = 'BALANCED'

        # 逆向選擇賣壓熔斷 vs 知情吃貨動能
        is_toxic_sell = bool(vpin >= cls.VPIN_HIGH_THRESHOLD and flow_dir == 'SELL_DOMINANT')
        is_toxic_buy = bool(vpin >= cls.VPIN_HIGH_THRESHOLD and flow_dir == 'BUY_DOMINANT')

        # 毒性評級與語義說明
        if is_toxic_sell:
            toxicity_level = 'HIGH_TOXICITY'
            is_hazard = True
            adverse_risk = '極端逆向選擇拋盤 (做市商/多頭面臨強烈知情賣壓)'
            narrative = (
                f"[警報] 【知情有害砸盤警報】VPIN 指數達 {vpin:.2f} 且賣盤佔比高達 {sell_ratio*100:.1f}%！"
                f"知情主力正進行強烈單向拋售，多頭接刀正面臨嚴重逆向選擇風險。"
            )
        elif is_toxic_buy:
            toxicity_level = 'HIGH_TOXICITY'
            is_hazard = True
            adverse_risk = '多頭知情大單推進 (買盤主導知情掃貨)'
            narrative = (
                f"[動能] 【知情大單掃貨推進】VPIN 指數達 {vpin:.2f} 且買盤佔比達 {buy_ratio*100:.1f}%！"
                f"主動性資金強力推升，空頭面臨逼空逆向選擇。"
            )
        elif vpin >= cls.VPIN_HIGH_THRESHOLD:
            toxicity_level = 'HIGH_TOXICITY'
            is_hazard = True
            adverse_risk = '高流動性巨量雙向換手 (微觀結構平衡)'
            narrative = (
                f"[警報] 【巨量雙向激烈換手】VPIN 指數達 {vpin:.2f} (>0.35)，多空雙向巨量對敲，"
                f"買賣佔比均衡 (買 {buy_ratio*100:.1f}% / 賣 {sell_ratio*100:.1f}%)，盤面即將選擇突破方向。"
            )
        elif vpin <= cls.VPIN_LOW_THRESHOLD:
            toxicity_level = 'LOW_NOISE'
            is_hazard = False
            adverse_risk = '低風險 (多為散戶雜訊交易，盤口流動性穩定)'
            narrative = f"[正常] 【常態健康流動性】VPIN 指數 {vpin:.2f} (<0.20)，主要由無知情雜訊交易推動，盤口安全。"
        else:
            toxicity_level = 'MODERATE'
            is_hazard = False
            adverse_risk = '常態適中'
            narrative = f"【常態微觀結構】VPIN 指數 {vpin:.2f}，知情交易比例處於常規區間。"

        return VPINAnalysisResult(
            vpin=vpin,
            toxicity_level=toxicity_level,
            is_toxicity_hazard=is_hazard,
            bucket_volume=round(bucket_size, 2),
            num_buckets=actual_k,
            buy_volume_total=round(tot_b, 2),
            sell_volume_total=round(tot_s, 2),
            adverse_selection_risk=adverse_risk,
            narrative=narrative,
            buy_ratio=buy_ratio,
            sell_ratio=sell_ratio,
            flow_direction=flow_dir,
            is_toxic_sell_hazard=is_toxic_sell,
            is_toxic_buy_momentum=is_toxic_buy
        )


    @classmethod
    def evaluate_microstructure_toxicity(
        cls,
        symbol: str,
        bids_curr: Optional[List[Tuple[float, int]]] = None,
        asks_curr: Optional[List[Tuple[float, int]]] = None,
        bids_prev: Optional[List[Tuple[float, int]]] = None,
        asks_prev: Optional[List[Tuple[float, int]]] = None,
        closes: Optional[List[float]] = None,
        volumes: Optional[List[float]] = None,
        adv_20_volume: Optional[float] = None
    ) -> MicrostructureToxicityCard:
        """綜合判定微觀訂單流不平衡與交易毒性，檢測是否觸發微觀一票否決。"""
        # 1. 計算 OFI
        if bids_curr and asks_curr and bids_prev and asks_prev:
            ofi_res = cls.compute_level_ofi(bids_curr, asks_curr, bids_prev, asks_prev)
        else:
            ofi_res = OFIAnalysisResult(
                level1_ofi=0.0,
                multi_level_ofi=0.0,
                rolling_ofi_sum=0.0,
                ofi_zscore=0.0,
                order_flow_state='NEUTRAL',
                bid_flow_component=0.0,
                ask_flow_component=0.0,
                narrative='缺乏連續即時五檔快照'
            )

        # 2. 計算 VPIN
        if closes and volumes and len(closes) >= 5:
            vpin_res = cls.compute_vpin_from_bars(closes, volumes, adv_20_volume=adv_20_volume)
        else:
            vpin_res = VPINAnalysisResult(
                vpin=0.22,
                toxicity_level='MODERATE',
                is_toxicity_hazard=False,
                bucket_volume=1000.0,
                num_buckets=0,
                buy_volume_total=0.0,
                sell_volume_total=0.0,
                adverse_selection_risk='常態適中',
                narrative='歷史K線數據不足，以常態中性評估'
            )

        # 3. 微觀一票否決硬熔斷閘門 (Microstructure Flow Hard Gate)
        # 條件 1: 知情賣壓熔斷 (is_toxic_sell_hazard 且非多頭對抗) 或 (VPIN 高毒性 且 OFI 單向砸盤)
        # 條件 2: OFI 極端惡化 (Z < -2.5)
        is_veto = False
        veto_reason = ""
        verdict = "微觀訂單流結構正常"

        if (vpin_res.is_toxic_sell_hazard and ofi_res.order_flow_state != 'AGGRESSIVE_BUY') or (vpin_res.is_toxicity_hazard and ofi_res.order_flow_state == 'AGGRESSIVE_SELL'):
            is_veto = True
            veto_reason = f"觸發【知情大單雪崩下殺熔斷】(VPIN={vpin_res.vpin:.2f} > 0.35 且 賣盤佔比高達 {vpin_res.sell_ratio*100:.1f}%)"
            verdict = f"[微觀熔斷] 盤口遭遇知情交易高毒性砸盤，禁止逆勢做多接刀"
        elif ofi_res.ofi_zscore <= -2.5:
            is_veto = True
            veto_reason = f"觸發【訂單流極端空頭失衡熔斷】(OFI Z={ofi_res.ofi_zscore:+.2f} < -2.5)"
            verdict = f"[微觀熔斷] 五檔動態訂單流極端失衡，空方主力連續穿價吃單"
        elif vpin_res.is_toxic_buy_momentum:
            verdict = f"[多頭推升] 知情大單掃貨推進 (VPIN={vpin_res.vpin:.2f} 且買盤佔比 {vpin_res.buy_ratio*100:.1f}%)"
        elif vpin_res.is_toxicity_hazard:
            verdict = f"[毒性預警] VPIN={vpin_res.vpin:.2f} 處於高位，盤面波動即將劇烈放大"
        elif ofi_res.order_flow_state == 'AGGRESSIVE_BUY':
            verdict = f"[多頭推進] 動態訂單流呈現主動性資金淨推升 (OFI Z={ofi_res.ofi_zscore:+.2f})"


        return MicrostructureToxicityCard(
            symbol=symbol,
            ofi=ofi_res,
            vpin=vpin_res,
            is_flow_veto_triggered=is_veto,
            veto_reason=veto_reason,
            verdict=verdict
        )
