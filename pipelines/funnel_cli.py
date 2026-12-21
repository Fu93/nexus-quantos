#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
funnel_screener.py
台股全市場四階段漏斗式篩選系統 CLI (Institutional Funnel Screener CLI)

用法:
  python funnel_screener.py                 # 預設執行完整四階段漏斗篩選
  python funnel_screener.py --top 5         # 輸出最終決策名單前 5 名
  python funnel_screener.py --tier3 30      # Tier 3 收斂至前 30 檔進決賽圈
  python funnel_screener.py --watchdog      # 直接連動啟動盤中微觀即時監控
  python funnel_screener.py --export out.json # 匯出結構化決策結果
"""

import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os
import sys
import time
import json
import argparse
from typing import List

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass  # stdout reconfigure 非關鍵 (僅 Windows 終端編碼)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.funnel_screener import InstitutionalFunnelScreener, FunnelCandidate
from core.signals import DecisionCard
from core.novice_formatter import strip_emoji

def safe_print(*args, **kwargs):
    clean_args = []
    for a in args:
        if isinstance(a, str):
            clean_args.append(strip_emoji(a))
        else:
            clean_args.append(a)
    print(*clean_args, **kwargs)

def print_banner():
    safe_print("""
╔══════════════════════════════════════════════════════════════════════════════╗
║        [INSTITUTIONAL QUANTITATIVE FUNNEL SCREENER (台股漏斗選股)]           ║
║   1,900+ 全市場海選 -> 流動性體質過濾 -> 核心 Alpha 動能 -> 五大支柱微觀鑽探    ║
╚══════════════════════════════════════════════════════════════════════════════╝
""")

def print_decision_report(top_picks: List[FunnelCandidate]):
    if not top_picks:
        safe_print("\n[注意] 漏斗篩選完成，但無標的通過最終嚴苛微觀決策門檻 (建議觀望或大盤逆風防禦)。")
        return

    n_active = sum(1 for p in top_picks if getattr(p, 'track_type', 'ACTIVE') == "ACTIVE")
    n_defensive = sum(1 for p in top_picks if getattr(p, 'track_type', 'ACTIVE') == "DEFENSIVE")

    safe_print("\n" + "═" * 78)
    safe_print(f"  [TOP PICKS] 最終機構級雙軌平衡決策清單 ([優選] 主攻: {n_active} 檔 ｜ [防守][警告] 防禦: {n_defensive} 檔 ｜ 總計: {len(top_picks)} 標的)")
    safe_print("═" * 78)

    for rank, item in enumerate(top_picks, 1):
        card: DecisionCard = item.decision_card
        track = getattr(item, 'track_type', 'ACTIVE')
        if track == "ACTIVE":
            track_badge = "[ACTIVE 主攻核心]"
        elif track == "LOWBASE":
            track_badge = "[觀察][LOWBASE 低基期反轉]"
        else:
            track_badge = "[防守][DEFENSIVE 逢低防禦]"
        action_tag = f"【{card.action}】" if card else "【WATCH】"
        conf_str = f"{card.confidence:.1f}/100" if card else "N/A"
        price_str = f"${card.price:.2f}" if card else f"${item.close:.2f}"
        weight_str = f" | 配置: {item.portfolio_weight_pct:.1f}%" if getattr(item, 'portfolio_weight_pct', None) is not None else ""
        
        safe_print(f"\n┌─── [TOP #{rank}] {item.code} {item.name} ({item.board}) ── {track_badge}{weight_str} ─────────┐")
        safe_print(f"│ 現價: {price_str:<8} | 決策: {action_tag:<8} | 綜合信心: {conf_str:<8} | Alpha分: {item.alpha_score:<5.1f} │")
        safe_print("├────────────────────────────────────────────────────────────────────────────┤")
        
        if card:
            # 核心結論
            safe_print(f"│ 【核心結論】 {card.verdict[:62]:<62} │")
            
            # 進場區間與止損目標
            if card.entry_range and "作廢" not in getattr(card, 'action', ''):
                e_low, e_high = card.entry_range
                sg = card.raw_data.get('support_grade') if isinstance(card.raw_data, dict) else None
                sg_badge = f" {sg['badge']}" if (sg and isinstance(sg, dict) and 'badge' in sg) else ""
                safe_print(f"│ 【建議進場】 {e_low:.2f} ~ {e_high:.2f}{sg_badge:<20} | 止損: {card.stop_loss:.2f} | 第一目標: {card.take_profit:.2f} │")
                if sg and sg.get('confluence_desc'):
                    safe_print(f"│    ↳ 支撐交匯: {sg['confluence_desc'][:60]:<60} │")
            else:
                safe_print(f"│ 【執行指示】 信號已作廢/結構破位 — 交易點位已安全遮蔽 (禁止開倉下單)      │")
            
            # 雙軌盈虧比
            if card.rr_limit or card.rr_market:
                rr_lim = f"{card.rr_limit:.2f}:1" if card.rr_limit else "N/A"
                rr_mkt = f"{card.rr_market:.2f}:1" if card.rr_market else "N/A"
                safe_print(f"│ 【雙軌盈虧比】 限價回踩 RR [{rr_lim}] vs 市價追高 RR [{rr_mkt}]                 │")
            
            # 風控倉位指引 (依主攻或防禦軌道)
            role_hint = "主攻部位 (建議上限 10~20%)" if track == "ACTIVE" else "逢低防禦先遣倉 (建議上限 3~7%)"
            ps = card.raw_data.get('position_sizing') if (card.raw_data and isinstance(card.raw_data, dict)) else None
            if isinstance(ps, dict):
                pos_str = f"[{role_hint}] 承擔 {ps.get('risk_budget_pct', 0.0)}% 風險 (上限 {ps.get('max_position_pct', 0.0)}%)"
                safe_print(f"│ 【風控指引】 {pos_str[:66]:<66} │")
            elif getattr(item, 'portfolio_weight_pct', None) is not None:
                pos_str = f"[{role_hint}] BL 最優權重: {item.portfolio_weight_pct:.1f}%"
                safe_print(f"│ 【風控指引】 {pos_str[:66]:<66} │")
            elif card.position_advice:
                safe_print(f"│ 【風控指引】 [{role_hint}] {card.position_advice[:50]:<50} │")
            else:
                safe_print(f"│ 【風控指引】 {role_hint:<66} │")

            # 微觀校準指標
            lc = card.raw_data.get('lifecycle', {}) if (card.raw_data and isinstance(card.raw_data, dict)) else {}
            lc_label = lc.get('label', '[發條滿格 (FRESH 0/5)]')
            mesh_tag = "依台股升降單位 (Tick Size) 取整對齊" if card.raw_data.get('tick_aligned') else "標準精度"
            safe_print(f"│ 【微觀校準】 {mesh_tag} | {lc_label:<28} │")

            # 五大支柱精華
            safe_print("├────────────────────────────────────────────────────────────────────────────┤")
            for dim in card.dimensions:
                dim_name = dim['name']
                dim_score = dim['score']
                first_line = dim['desc'].splitlines()[0] if dim['desc'] else ""
                # 清洗開頭冗餘前綴與格式
                first_line = first_line.replace("官方三大法人集中度", "三大法人集中度")
                first_line = first_line.replace("官方標準法定產業", "二級產業分類")
                first_line = first_line.replace("佔比 0.0%", "佔比 <0.1%")
                first_line = first_line.replace("【官方標準法定產業】", "【二級產業分類】")
                
                # 簡化標籤名稱，避免標籤佔用過多寬度
                if "SMC" in dim_name:
                    short_dim = "SMC結構"
                elif "主力分點" in dim_name:
                    short_dim = "主力籌碼"
                elif "月營收" in dim_name:
                    short_dim = "月營收動能"
                elif "產業" in dim_name:
                    short_dim = "產業族群"
                else:
                    short_dim = dim_name[:8]

                if any(k in dim_name for k in ["SMC", "主力分點", "月營收", "產業族群"]):
                    # 避免在字串中間粗暴截斷關鍵量化數據
                    if len(first_line) > 65:
                        display_text = first_line[:62] + "..."
                    else:
                        display_text = first_line
                    safe_print(f"│ • {short_dim} [{dim_score}分]: {display_text:<58} │")
        else:
            safe_print(f"│ 5日漲幅: {item.rs_5d}% | 量比: {item.vol_ratio_5d}x | 營收YoY: {item.rev_yoy}%               │")
        
        safe_print(f"│ [覆盤指令] python main.py analyze {item.code:<42} │")
        safe_print("└────────────────────────────────────────────────────────────────────────────┘")
    
    safe_print("\n" + "═" * 78)
    safe_print("  [量化風控與交易紀律聲明] 本清單由主攻+防禦雙軌量化篩選產出，實單執行請嚴格恪守止損與防禦回踩規則。")
    safe_print("═" * 78)

def main():
    parser = argparse.ArgumentParser(description="機構級全市場四階段漏斗選股系統 (Institutional Funnel Screener)")
    parser.add_argument("--top", type=int, default=5, help="最終決策名單數量 (預設: 5)")
    parser.add_argument("--tier3", type=int, default=35, help="Tier 3 精鍊候選數量 (預設: 35)")
    parser.add_argument("--min-price", type=float, default=15.0, help="最低股價門檻 (預設: 15.0)")
    parser.add_argument("--min-lots", type=float, default=500, help="最低成交張數 (預設: 500)")
    parser.add_argument("--export", type=str, default="", help="匯出結果至 JSON 檔案路徑")
    parser.add_argument("--watchdog", action="store_true", help="篩選完後立即將 Top 標的加入 intraday_watchdog 即時監控")

    args = parser.parse_args()

    print_banner()
    screener = InstitutionalFunnelScreener(
        min_price=args.min_price,
        min_shares=args.min_lots * 1000.0,
        min_trade_value=30_000_000.0
    )

    results = screener.run_funnel(target_tier3=args.tier3, top_k=args.top)
    top_picks = results.get("top_picks", [])

    print_decision_report(top_picks)

    # 匯出 JSON
    if args.export:
        export_data = {
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "stats": {
                "tier1": results["tier1_total"],
                "tier2": results["tier2_total"],
                "tier3": results["tier3_total"],
                "tier4": results["tier4_total"],
                "elapsed_s": results["total_elapsed_s"]
            },
            "top_picks": [
                {
                    "code": p.code,
                    "name": p.name,
                    "board": p.board,
                    "close": p.close,
                    "alpha_score": p.alpha_score,
                    "action": p.decision_card.action if p.decision_card else "WATCH",
                    "confidence": p.decision_card.confidence if p.decision_card else 50.0,
                    "entry_range": p.decision_card.entry_range if p.decision_card else None,
                    "stop_loss": p.decision_card.stop_loss if p.decision_card else None,
                    "take_profit": p.decision_card.take_profit if p.decision_card else None,
                    "rr_ratio": p.decision_card.rr_ratio if p.decision_card else None
                }
                for p in top_picks
            ]
        }
        with open(args.export, "w", encoding="utf-8") as f:
            json.dump(export_data, f, ensure_ascii=False, indent=2)
        print(f"\n[匯出] 決策名單已匯出至: {args.export}")

    # 連動盤中即時監控 (Intraday Watchdog)
    if args.watchdog and top_picks:
        target_codes = [p.code for p in top_picks]
        print(f"\n[啟動] Intraday Watchdog 盤中即時監控: {', '.join(target_codes)} ...")
        import subprocess
        watch_cmd = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "intraday_watchdog.py"), "--codes", ",".join(target_codes)]
        try:
            subprocess.run(watch_cmd)
        except KeyboardInterrupt:
            print("\n[結束] 監控手動終止。")

if __name__ == "__main__":
    main()
