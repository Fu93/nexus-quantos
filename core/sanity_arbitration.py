# -*- coding: utf-8 -*-
"""
core/sanity_arbitration.py
全域決策卡防呆仲裁網關 (Sanity Arbitration Gateway)

功能：
在 DecisionCard 生成後、交付展示或下單系統前，進行最後一道安全檢驗：
1. 價格邏輯自洽：防止做多目標價 <= 現價卻無回踩標註之荒謬邏輯。
2. 籌碼語意自洽：若偵測到隔日沖鎖單，嚴禁全域文字出現「無顯著隔日沖」之自我矛盾。
3. 風控體系對齊：上位體系若處於 DEFENSIVE_HEDGE 或觸發信號作廢 (SURGE_VOID / BROKEN)，強制壓制盲目追價指令。
"""

from typing import Any, Optional


class SanityArbitrationGateway:
    @classmethod
    def arbitrate(cls, card: Any) -> Any:
        """
        對 DecisionCard 進行仲裁與修復
        """
        if card is None:
            return None

        price = getattr(card, 'price', 0.0) or 0.0
        tp = getattr(card, 'take_profit', None)
        entry_range = getattr(card, 'entry_range', None)
        raw_data = getattr(card, 'raw_data', {}) or {}
        lifecycle = raw_data.get('lifecycle', {}) or {}

        # ── 1. 生命週期作廢狀態仲裁 (SURGE_VOID / BROKEN / EXPIRED) ──
        life_state = lifecycle.get('state', '')
        # 2026-09-30 新增(debug-deep11): 舊碼只認 lifecycle 三種作廢狀態與 action 內含「作廢」,
        #   但生產引擎實測從不填 raw_data['lifecycle'] (DecisionCard 31 欄位中該鍵恆不存在),
        #   且「觀望/破位/失效/VOID/EXPIRED」這些實際會出現在 action 的作廢語意完全沒被攔。
        #   漏判結果 = 已作廢/已否決的卡仍帶完整進場區、止損、目標、階梯掛單送達散戶。
        #   關鍵字集合與 core/funnel_screener.py:536 的 Fail-Closed 保持同一口徑。
        _VOID_KEYWORDS = ("作廢", "EXPIRED", "BROKEN", "破位", "失效", "VOID", "觀望")
        _action_text = str(getattr(card, 'action', '') or '')
        keyword_void = any(w in _action_text for w in _VOID_KEYWORDS)
        # OFI/VPIN 訂單流毒性硬否決 (funnel_screener.py:547 同義, 此處補為可執行遮蔽)
        tox = getattr(card, 'order_flow_toxicity', None) or raw_data.get('order_flow_toxicity')
        tox_void = bool(isinstance(tox, dict) and tox.get('is_flow_veto_triggered'))
        # 監理排雷: 處置股 / 注意股不得開立新倉
        reg_void = False
        try:
            from core.regulatory_guardrail import check_regulatory_risk
            _code = str(getattr(card, 'symbol', '') or '').split()[0]
            _reg = check_regulatory_risk(_code) if _code else None
            if isinstance(_reg, dict):
                reg_void = bool(_reg.get('is_disqualified')) or (
                    str(_reg.get('status', '')).upper() == 'DISPOSITION')
        except Exception:
            reg_void = False

        is_void = (
            life_state in ('EXPIRED_TARGET_HIT', 'EXPIRED_STRUCTURE_BROKEN', 'EXPIRED_TIME_DECAY')
            or 'BROKEN' in str(life_state)
            or keyword_void
            or tox_void
            or reg_void
        )

        if is_void:
            if tox_void:
                reason = str((tox or {}).get('veto_reason') or '訂單流毒性熔斷')
            elif reg_void:
                reason = '監理排雷 (處置/注意股)'
            else:
                reason = lifecycle.get('cancellation_reason', '') or lifecycle.get('directive', '')
            directive = lifecycle.get('directive', '')
            raw_data['plan_status'] = 'VOID_CANCELLED'
            
            # 若原始 verdict 或 action 仍為買進，強制加入作廢標記
            if hasattr(card, 'verdict') and "作廢" not in card.verdict:
                card.verdict = f"[信號作廢] {card.verdict} (原因: {reason or directive})"
            if hasattr(card, 'action') and "作廢" not in card.action:
                card.action = f"計畫作廢 (觀望) ｜ {card.action}"

            # 執行物理點位遮蔽 (Fail-Closed 絕對安全防護，杜絕可執行點位外洩)
            card.entry_range = None
            card.stop_loss = None
            card.take_profit = None
            card.staged_entry = None
            card.rr_ratio = None
            card.rr_limit = None
            card.rr_market = None
            card.position_advice = "【禁止開倉下單】信號已失效，交易點位已安全遮蔽"
            raw_data['execution_masked'] = True
            raw_data['masked_notice'] = "│ 【執行指示】 信號已作廢/結構破位 — 交易點位已安全遮蔽 (禁止開倉下單) │"

        # ── 2. 價格邏輯與階梯出場自洽性仲裁 ──
        staged_exit = raw_data.get('staged_exit', {})
        if staged_exit and isinstance(staged_exit, dict) and staged_exit.get('enabled'):
            t1 = staged_exit.get('tier1_1r', {})
            t1_price = t1.get('target_price', 0.0)
            
            # 若目標價小於或等於現價，且為回踩計畫
            e_high = entry_range[1] if (entry_range and len(entry_range) >= 2) else 0.0
            if price > e_high and t1_price > 0 and t1_price <= price:
                rule_text = t1.get('rule', '')
                if "非現價賣點" not in rule_text and "切勿於現價追入" not in rule_text:
                    t1['rule'] = f"(回踩計畫專用) {rule_text} [注意：現價 ${price:.2f} 高於此目標，須確實拉回成交後方生效，切勿以現價直接套用此目標！]"

        # ── 3. 籌碼語意矛盾過濾 (防止「隔日沖鎖單」與「無顯著隔日沖」共存) ──
        has_scalper_evidence = False
        # 檢查 micro_prof 或 raw_data 中的籌碼證據
        # 2026-09-29 修復(debug-deep8): 舊碼用子字串 "0張" 判「鎖單量為0」— "100張"/"20張"
        #   /"1,500張" 全都含 "0張" → 有鎖單證據被誤判無 → 語意矛盾修正被跳過。改正則取量。
        import re as _re
        dimensions = getattr(card, 'dimensions', []) or []
        for dim in dimensions:
            desc = dim.get('desc', '')
            if "隔日沖鎖單" in desc or "隔日沖累計鎖單" in desc or "波段混合短打" in desc:
                _m = _re.search(r'([\d,]+)\s*張', desc)
                _qty = int(_m.group(1).replace(',', '')) if _m else None
                if "波段混合短打" in desc or "隔日沖累計鎖單" in desc or (_qty is not None and _qty > 0):
                    has_scalper_evidence = True
                    break

        if has_scalper_evidence:
            # 遍歷所有維度 desc，將可能矛盾的「無顯著隔日沖短打游資」或「早盤籌碼安定度極高」進行安全性修正
            for dim in dimensions:
                desc = dim.get('desc', '')
                if "無顯著隔日沖短打游資" in desc:
                    desc = desc.replace(
                        "無顯著隔日沖短打游資，買盤多屬波段或在地實質大戶，早盤籌碼安定度極高。",
                        "雖具備波段大戶底質，但伴隨特定隔日沖短打游資，早盤注意開盤換手震盪。"
                    ).replace(
                        "無顯著隔日沖短打游資",
                        "有特定隔日沖短打游資"
                    )
                    dim['desc'] = desc

        # ── 4. 上位避險體系 (DEFENSIVE_HEDGE) 衝突仲裁 ──
        taifex = raw_data.get('taifex_macro', {}) or {}
        is_defensive = (taifex.get('system_regime') == 'DEFENSIVE_HEDGE') or ('防禦避險' in str(taifex.get('regime_desc', '')))
        
        # 若上位極度避險且個股有短線過熱/反方警告，確保建議不鼓吹追高
        if is_defensive:
            if hasattr(card, 'action'):
                if any(k in card.action for k in ['市價追高', '積極追價', '開盤先遣']):
                    card.action = card.action.replace('市價追高', '暫緩追高').replace('積極追價', '拉回防守').replace('開盤先遣', '等待拉回')

        return card
