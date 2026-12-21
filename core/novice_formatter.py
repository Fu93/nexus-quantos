# -*- coding: utf-8 -*-
"""
core/novice_formatter.py
小白人話速讀卡與雙視角轉換器 (Novice Plain-Language View Formatter)
================================================================================
專為一般大眾散戶設計，將微型機構級的複雜量化模型 (SMC, CVaR, KAMA, Barra, 離散撮合)
無損提煉轉譯為 10 秒鐘即可讀懂的「人話實戰指南」：
1. 【核心實戰結論】 (買不買？怎麼買？)
2. 【主力籌碼真假】 (揭穿外資真買假護盤、散戶融資接刀)
3. 【建議買進區間】 (限價掛單防線，不追起飛火箭)
4. 【救命停損防線】 (跌破無腦砍，防守距離百分比)
5. 【獲利出場三步法】 (1R先賣40% -> 移至成本保本 -> 剩餘波段奔跑)
6. 【關鍵作廢警報】 (爆量下殺或提前噴發即刻撤單)
"""
from typing import Dict, Any, Optional
import re

EMOJI_REGEX = re.compile(
    r'[\U00010000-\U0010ffff]|[\u2600-\u27bf]|[\u2300-\u23ff]|[\u2b50-\u2b55]|[\ufe00-\ufe0f]|[\u200d]'
)

def strip_emoji(val: str) -> str:
    """清除字串中的所有 Emoji 與特殊裝飾符號"""
    if not isinstance(val, str):
        return val
    cleaned = EMOJI_REGEX.sub('', val)
    cleaned = cleaned.replace('\u2605', '').replace('●', '·').replace('\u2794', '->')
    cleaned = re.sub(r'[ \t]+', ' ', cleaned).strip()
    return cleaned

class NoviceViewFormatter:
    """小白/大眾視角格式化器 (100% 零 Emoji 純淨終端輸出)"""

    @staticmethod
    def extract_novice_data(card) -> Dict[str, Any]:
        """從 DecisionCard (或字典) 萃取並轉譯為小白人話資料結構"""
        def _get(obj, attr, default=None):
            if isinstance(obj, dict):
                return obj.get(attr, default)
            return getattr(obj, attr, default)

        symbol = strip_emoji(str(_get(card, "symbol", "")))
        price = float(_get(card, "price", 0.0) or 0.0)
        action = strip_emoji(str(_get(card, "action", "觀望")))
        verdict = strip_emoji(str(_get(card, "verdict", "")))
        entry_range = _get(card, "entry_range")
        stop_loss = _get(card, "stop_loss")
        if stop_loss is not None:
            stop_loss = float(stop_loss)
        take_profit = _get(card, "take_profit")
        if take_profit is not None:
            take_profit = float(take_profit)
        staged_entry = _get(card, "staged_entry", {}) or {}
        staged_exit = _get(card, "staged_exit", {}) or {}
        dimensions = _get(card, "dimensions", []) or []
        raw_data = _get(card, "raw_data", {}) or {}

        # 1. 一句話結論轉譯
        is_reject_chase = False
        rejected_tier1 = staged_entry.get("rejected_tier1")
        if rejected_tier1:
            is_reject_chase = True

        reg_risk = raw_data.get("regulatory_risk") or {}
        is_disposition = reg_risk.get("status") == "DISPOSITION"
        is_warning = reg_risk.get("status") == "WARNING"

        if is_disposition:
            headline = "[警報] 主管機關處置管制中！全額預收款券，系統強制禁止開新倉！"
            badge = "處置管制·禁止開倉"
            badge_color = "red"
        elif is_warning:
            headline = "[注意] 列入注意股票！波動風險過大，切勿重倉追價！"
            badge = "注意股票·減半防禦"
            badge_color = "yellow"
        elif is_reject_chase:
            headline = "[提示] 禁止市價追高！現價肉少刺多，請耐心掛單等拉回！"
            badge = "禁止追高·等回踩"
            badge_color = "yellow"
        elif "觀望" in action:
            headline = "[觀望] 短線結構不明或動能不足，建議空手觀望。"
            badge = "觀望防守"
            badge_color = "gray"
        elif "買進" in action:
            headline = "[偏多] 多方共振結構！可於支撐區分批低接佈局！"
            badge = "逢低買進"
            badge_color = "green"
        elif "防守" in action or "回撤" in action or "回踩" in action:
            headline = "[整理] 偏多整理格局！請等待拉回到防守區企穩再介入。"
            badge = "等回踩確認"
            badge_color = "yellow"
        else:
            headline = "[觀望] 短線結構不明或動能不足，建議空手觀望。"
            badge = "觀望防守"
            badge_color = "gray"

        # 2. 主力底牌真假破譯 (外資、散戶、融資、假掛單)
        micro_desc = ""
        chip_desc = ""
        for dim in dimensions:
            dname = dim.get("name", "")
            ddesc = dim.get("desc", "")
            if "微觀" in dname or "訂單流" in dname:
                micro_desc = ddesc
            elif "籌碼" in dname or "主力" in dname:
                chip_desc = ddesc

        chips_truth = "法人與散戶進出相對均衡，無異常對倒或單邊踩踏。"
        if "散戶接刀" in micro_desc or "Retail Absorption" in micro_desc or "散戶逆勢承接" in micro_desc:
            chips_truth = "[風險] 散戶逆勢承接陷阱！外資主力正大舉倒貨，下影線全為散戶融資硬接，切勿搶反彈！"
        elif "冰山吸籌" in micro_desc or "Iceberg" in micro_desc or "冰山吸籌" in chip_desc or "冰山" in chip_desc:
            chips_truth = "[偏多] 主力冰山暗中吃貨！下檔有機構買盤暗中掛單承接，支撐紮實。"
        elif "土洋合力" in chip_desc or "合力大作多" in chip_desc:
            chips_truth = "[偏多] 外資與投信土洋合力作多！大戶籌碼集中度高，偏多順風。"
        elif "投信積極認養" in chip_desc or "投信波段" in chip_desc:
            chips_truth = "[偏多] 投信主力積極認養波段！籌碼鎖碼穩定。"
        elif "隔日沖鎖單" in chip_desc and "0張" not in chip_desc:
            m_scalp = re.search(r'隔日沖鎖單.*?:(.*?)(?:\n|$)', chip_desc)
            s_detail = m_scalp.group(1).strip() if m_scalp else "有短線隔日沖"
            chips_truth = f"[注意] 隔日沖埋伏：{strip_emoji(s_detail)}，明日早盤易有獲利倒貨賣壓，切勿追早盤！"

        # 3. 建議買進方式
        e_low = entry_range[0] if (entry_range and len(entry_range) >= 2) else None
        e_high = entry_range[1] if (entry_range and len(entry_range) >= 2) else None
        entry_mid = round((e_low + e_high) / 2.0, 2) if (e_low is not None and e_high is not None) else price
        entry_str = f"${e_low:.2f} ~ ${e_high:.2f} 元" if (e_low is not None and e_high is not None) else f"${price:.2f} 元附近"

        if "散戶逆勢承接" in chips_truth or "Retail Absorption" in chips_truth:
            entry_advice = "偵測到散戶逆勢承接或主力出貨陷阱，嚴禁盲目進場，建議空手觀望！"
        elif e_low is not None and price < e_low:
            entry_advice = f"現價 ${price:.2f} 元已跌破買區下緣 (${e_low:.2f} 元)，短線支撐失守，暫緩進場空手觀望！"
        elif "觀望" in action and "買進" not in action:
            entry_advice = f"現價 ${price:.2f} 元格局偏弱，嚴禁盲目摸底，建議空手觀望！"
        elif e_low is not None and e_high is not None:
            entry_advice = f"限價掛單於 {entry_str} 區間內等拉回承接，切勿市價追高！"
        else:
            entry_advice = f"現價 ${price:.2f} 元附近逢低觀察，勿衝動急敲。"

        # 4. 救命停損點
        if stop_loss and stop_loss > 0:
            sl_plan_pct = ((entry_mid - stop_loss) / entry_mid * 100.0) if entry_mid > 0 else 0.0
            sl_chase_pct = ((price - stop_loss) / price * 100.0) if price > 0 else 0.0
            sl_str = f"${stop_loss:.2f} 元"
            if price > entry_mid * 1.01:
                sl_advice = f"跌破 ${stop_loss:.2f} 元無腦全部砍掉 (依計畫進場均價防守距離約 {sl_plan_pct:.1f}%，現價 ${price:.2f} 元追高防守風險 {sl_chase_pct:.1f}%)，嚴禁凹單攤平！"
            else:
                sl_advice = f"跌破 ${stop_loss:.2f} 元無腦全部砍掉 (防守距離約 {sl_chase_pct:.1f}%)，嚴禁凹單攤平！"
        else:
            sl_str = "未設置"
            sl_advice = "嚴格遵守個人風險底線 (建議不超過買進價 -3%~-5%)。"

        # 5. 傻瓜三步獲利出場劇本
        tier1_1r = staged_exit.get("tier1_1r") or {}
        tier2_runner = staged_exit.get("tier2_runner") or {}
        t1_px = tier1_1r.get("target_price") or round(entry_mid * 1.035, 2)
        t1_gain = tier1_1r.get("gain_pct") or (((t1_px - entry_mid) / entry_mid * 100.0) if entry_mid > 0 else 3.5)
        t2_px = tier2_runner.get("target_price") or take_profit or round(entry_mid * 1.10, 2)

        if (e_high is not None and price > e_high) or price > t1_px:
            exit_step1 = f"耐心等待回踩建倉後，漲到 ${t1_px:.2f} 元 (+{t1_gain:.1f}%) 時，先賣出 40% 部位鎖利落袋！"
        else:
            exit_step1 = f"漲到 ${t1_px:.2f} 元 (+{t1_gain:.1f}%) 時，先賣出 40% 部位鎖利落袋！"
        exit_step2 = f"賣出 40% 後，立刻把剩餘部位的停損移至「個人實際買進成本價 (計畫基準 ${entry_mid:.2f} 元)」，從此這筆單 100% 零風險保本！"
        exit_step3 = f"剩下的 60% 部位安心抱到波段目標 ${t2_px:.2f} 元，讓獲利奔跑！"

        # 6. 關鍵作廢警報
        warning_rules = []
        if is_disposition:
            warning_rules.append("處置股票期間嚴禁下單！")
        if is_reject_chase or (e_high is not None and price > e_high):
            if e_high is not None:
                warning_rules.append(f"現價已偏離買區上限 (${e_high:.2f} 元)，若未拉回直接追高，計畫作廢！")
            else:
                warning_rules.append("若明日開盤未拉回直接追高，計畫作廢！")
        warning_rules.append("盤中若遭遇異常爆量下殺超過平常 1.5 倍，判定主力倒貨，掛單立即取消撤單！")
        warning_rules.append(f"盤中實質跌破防守線 ${stop_loss:.2f} 元，嚴禁逆勢摸底接刀！" if stop_loss else "跌破成本防線即刻出場！")

        # 7. 價值定位洞察
        val_dim = None
        for dim in dimensions:
            if "估值" in dim.get("name", ""):
                val_dim = dim
                break
        fair_val = None
        if val_dim and isinstance(val_dim.get("details"), dict):
            fair_val = val_dim["details"].get("fair")
        if not fair_val:
            fair_val = getattr(card, "fair_value", None) or price
        margin_pct = round(((fair_val - price) / price) * 100.0, 1) if price > 0 else 0.0
        val_insight = f"財務內在價值約 ${fair_val:.2f} 元 (依機構模型與情境矩陣綜合評估，安全邊際約 {margin_pct:+.1f}%)"

        return {
            "symbol": strip_emoji(symbol),
            "price": price,
            "headline": strip_emoji(headline),
            "badge": strip_emoji(badge),
            "badge_color": badge_color,
            "chips_truth": strip_emoji(chips_truth),
            "entry_range_str": entry_str,
            "entry_advice": strip_emoji(entry_advice),
            "stop_loss_str": sl_str,
            "stop_loss_advice": strip_emoji(sl_advice),
            "exit_step1": strip_emoji(exit_step1),
            "exit_step2": strip_emoji(exit_step2),
            "exit_step3": strip_emoji(exit_step3),
            "target1_px": t1_px,
            "target2_px": t2_px,
            "warning_rules": [strip_emoji(w) for w in warning_rules],
            "val_insight": strip_emoji(val_insight)
        }

    @classmethod
    def format_cli_novice_card(cls, card) -> str:
        """產出終端機純文字白話速讀卡 (100% 無 Emoji)"""
        data = cls.extract_novice_data(card)
        lines = [
            "=" * 68,
            f"  【{data['symbol']}】 大眾簡明速讀卡 (散戶防割與實戰執行指引)",
            "=" * 68,
            f"【核心實戰結論】: {data['headline']}",
            f"【合理價值定位】: {data['val_insight']}",
            f"【主力籌碼真假】: {data['chips_truth']}",
            f"【建議買進方式】: {data['entry_advice']}",
            f"【救命停損防線】: {data['stop_loss_advice']}",
            "-" * 68,
            "【獲利出場三步法】(克服抱上抱下的人性心魔):",
            f"   (1) 【首要目標鎖利】: {data['exit_step1']}",
            f"   (2) 【移動保本防守】: {data['exit_step2']}",
            f"   (3) 【波段趨勢奔馳】: {data['exit_step3']}",
            "-" * 68,
            "【關鍵作廢警報】(出現以下情況，計畫立即作廢撤單):",
        ]
        for w in data["warning_rules"][:3]:
            lines.append(f"   • {w}")
        lines.append("=" * 68)
        return "\n".join(lines)

