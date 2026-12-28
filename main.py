#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
main.py - 量化交易系統中央調度入口 (Unified Quant System Main CLI)
===================================================================
整合台股五階段決策流水線、幣圈期貨避險體系、SMC/估值/形態學與統一風控

用法:
  python main.py scan                     # 執行台股五階段全自動選股流 (pipeline)
  python main.py scan --top 5             # 篩選前 5 名標的
  python main.py inspect 2330             # 一鍵全鏈路深度診斷 (營收+籌碼+形態+2K圖表)
  python main.py analyze 2330             # 產出單檔全資產整合決策卡 (SMC+估值+法人+基本面)
  python main.py crypto                   # 執行加密貨幣 4h/1h 多空比與 Paper V2 避險掃描
  python main.py crypto --report          # 輸出 Paper V2 避險日誌統計與檢驗報告
  python main.py dashboard                # 啟動全景市場決策總覽 (台股+幣圈)
  python main.py validate                 # 執行走步與樣本外複驗套件
"""

import os as _os, sys as _sys
_PIPELINES_BOOT = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'pipelines')
if _os.path.isdir(_PIPELINES_BOOT) and _PIPELINES_BOOT not in _sys.path:
    _sys.path.insert(0, _PIPELINES_BOOT)
import os
import sys
import time
import json
import argparse
import subprocess

# 支援 Windows 控制台 UTF-8 輸出
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PWD = os.path.dirname(os.path.abspath(__file__))

def run_sub(cmd, timeout=180):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return r.stdout if r.returncode == 0 else r.stdout + r.stderr
    except Exception as e:
        return f"[Error] 執行失敗: {e}"

def safe_print(*args, **kwargs):
    """安全控制台列印：清除所有 Emoji 與特殊裝飾字元，保證終端機純淨專業輸出"""
    from core.novice_formatter import strip_emoji
    clean_args = [strip_emoji(str(a)) if isinstance(a, str) else a for a in args]
    print(*clean_args, **kwargs)

def _validate_scan(args):
    import re
    from core.card_publication import check_export
    from core.funnel_screener import ordinary_share

    top = getattr(args, "top", 5)
    if type(top) is not int or top < 1:
        raise ValueError("--top 必須為正整數")
    args.top = top
    args.export = getattr(args, "export", "")
    if args.export:
        check_export(os.path.join(PWD, "reports"), args.export)
    args.view = getattr(args, "view", "both")
    if getattr(args, "codes", None) is not None:
        codes = list(dict.fromkeys(s.strip().upper() for s in args.codes.split(",")))
        if not all(re.fullmatch(r"[0-9]{4,6}[A-Z]?", code) for code in codes):
            raise ValueError("--codes 須提供以逗號分隔的台股代號")
        if getattr(args, "mode", "funnel") == "funnel" and not all(ordinary_share(c) for c in codes):
            raise ValueError("漏斗模式限四位普通股代號（1 至 8 開頭），ETF 請用 analyze")
        args.codes = ",".join(codes)


def cmd_scan(args):
    try:
        _validate_scan(args)
        if getattr(args, "check", False):
            from core.scan_inputs import describe, examine
            report = examine(args.codes)
            if not describe(report):
                print(f"若要連網補檔，請執行 quantos sync --type screen --codes {args.codes}", file=sys.stderr)
                raise SystemExit(1)
            return report
        if getattr(args, "mode", "funnel") == "legacy":
            cmd = [sys.executable, os.path.join(PWD, "pipelines", "pipeline.py"),
                   "--top", str(args.top), "--view", args.view]
            if getattr(args, "codes", None):
                cmd.extend(["--codes", args.codes])
            if getattr(args, "force", False):
                cmd.append("--force")
            if args.export:
                cmd.extend(["--export", os.path.abspath(args.export)])
            return _run_scan_command(cmd, timeout=900)
        from pipelines.funnel_cli import execute
        return execute(args, os.path.join(PWD, "reports"))
    except Exception as exc:
        print(f"掃描未完成 • {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


def _print_analysis_details(card):
    from core.signals import MarketType
    session_header = f" | {card.session_tag}" if card.session_tag else ""
    safe_print(f"標的: {card.symbol} | 現價: {card.price:.2f}{session_header} | 市場狀態: {card.regime.value}")
    safe_print(f"研究分數 {card.confidence:.1f}/100  |  狀態【{card.action}】")
    safe_print("  [注意] 系統定位宣告: 本指標為多維結構完整度與背離風險審計，未經統計勝率實證，非漲跌保證，僅供決策排雷參考。")

    # 宏觀天平與管制風控橫幅 (Macro Balance & Regulatory Guardrail Status)
    if card.raw_data:
        rd = card.raw_data
        reg = rd.get('regulatory_risk')
        if reg and reg.get('status') == 'DISPOSITION':
            minutes = reg.get("interval_minutes")
            mode = f"約每 {minutes} 分鐘撮合" if minutes else "撮合頻率未核實"
            safe_print(f"  [處置] {reg.get('period', '')}，{mode}，新增部位預算 0%。")
        elif reg and reg.get('status') == 'WARNING':
            safe_print("  [注意] 列入注意股票，僅供觀察。")
        elif reg and reg.get("status") == "DATA_UNAVAILABLE":
            safe_print("  [資料不足] 無法確認當日注意與處置狀態。")

        breadth = rd.get('market_breadth')
        macro = rd.get('taifex_macro')
        status_parts = []
        if breadth and breadth.get("adr_pct") is not None:
            status_parts.append(f"{breadth.get('date')} 上漲占比 {breadth['adr_pct']:.1f}%")
        if macro and macro.get("foreign_tx_net_oi") is not None:
            status_parts.append(f"{macro.get('date')} 外資台指期淨未平倉 {macro['foreign_tx_net_oi']:+} 口")
        if macro and macro.get("pc_ratio") is not None:
            status_parts.append(f"選擇權 P/C {macro['pc_ratio']:.1f}%")
        if status_parts:
            safe_print(f"  [宏觀] 【大盤寬度與期權宏觀】" + " ｜ ".join(status_parts))

    if card.raw_data and card.raw_data.get('base_breakdown'):
        prefix = "三大模組加權" if card.market == MarketType.CRYPTO_FUTURES else "五大支柱加權"
        safe_print(f"  ↳ {prefix} (Layer 1): {card.raw_data['base_breakdown']}")
    if card.raw_data and card.raw_data.get('sub_pillar_formulas'):
        sub_f = card.raw_data['sub_pillar_formulas']
        if card.market == MarketType.CRYPTO_FUTURES:
            safe_print("  ↳ 模組子指標細項 (Layer 2):")
            for k, v in sub_f.items():
                safe_print(f"     • {k}: {v}")
        else:
            safe_print("  ↳ 支柱子指標加權 (Layer 2):")
            _pw = card.raw_data.get('pillar_weights') or {}
            _names = {'sector': '產業', 'chips': '籌碼', 'revenue': '營收',
                      'fundamental': '基本', 'technicals': '技術'}
            _order = ['sector', 'chips', 'revenue', 'fundamental', 'technicals']
            for k in _order:
                if k in sub_f:
                    w = _pw.get(k)
                    w_str = f"{w*100:.0f}%" if isinstance(w, (int, float)) else "—"
                    safe_print(f"     • {_names[k]} [{w_str}]: {sub_f[k]}")
    if card.raw_data and card.raw_data.get('formula_str'):
        safe_print(f"  ↳ 評分追溯: {card.raw_data['formula_str']}")
    if card.raw_data and card.raw_data.get('penalty_details'):
        safe_print(f"  ↳ 跨維度矛盾明細: {card.raw_data['penalty_details']}")
    if card.verdict:
        safe_print(f"核心結論: {card.verdict}")
    safe_print("-" * 65)
    safe_print("【多維度分析報告】")
    for dim in card.dimensions:
        score_label = f"{dim['score']} 分" if isinstance(dim["score"], (float, int)) else "未計分"
        safe_print(f"  • {dim['name']} [{score_label}] {dim['desc']}")
    safe_print("-" * 65)
    safe_print("【實戰交易計畫與風控管理】")
    if card.raw_data and card.raw_data.get('plan_status'):
        safe_print(f"  • 交易計畫狀態 : {card.raw_data['plan_status']}")
    if card.entry_range and "作廢" not in getattr(card, 'action', ''):
        hint = card.raw_data.get('entry_status_hint', '等待回踩確認') if card.raw_data else '等待回踩確認'
        sg = card.raw_data.get('support_grade') if card.raw_data else None
        sg_badge = f" ｜ {sg['badge']}" if sg else ""
        safe_print(f"  • 建議進場區間 : {card.entry_range[0]:.2f} ~ {card.entry_range[1]:.2f} ({hint}){sg_badge}")
        if sg and sg.get('confluence_desc'):
            safe_print(f"    ↳ 支撐交匯明細: {sg['confluence_desc']}")
        if sg and sg.get('desc'):
            safe_print(f"    ↳ 微觀防守特性: {sg['desc']}")
    else:
        safe_print("  • 未提供可執行的模擬交易計畫。")

    if card.staged_entry and "作廢" not in getattr(card, 'action', ''):
        if card.staged_entry.get('enabled'):
            t1 = card.staged_entry['tier1']
            t2 = card.staged_entry['tier2']
            safe_print(f"  • [目標] 雙階梯進場規劃 (雙重風報比合格):")
            safe_print(f"    ↳ ① {t1['label']} ({t1['weight_pct']}% 預算): ${t1['target_price']:.2f} (獨立緊湊止損: ${t1['stop_loss']:.2f} ｜ 階梯RR: {t1['rr']:.2f}:1)")
            if t2.get('range') is not None:
                _t2_range = t2['range']
                safe_print(f"    ↳ ② {t2['label']} ({t2['weight_pct']}% 預算): ${_t2_range[0]:.2f} ~ ${_t2_range[1]:.2f} (核心止損: ${t2['stop_loss']:.2f} ｜ 買區RR: {t2.get('rr', 0):.2f}:1)")
            else:
                _t2_price = t2.get('target_price', 0.0)
                safe_print(f"    ↳ ② {t2['label']} ({t2['weight_pct']}% 預算): ${_t2_price:.2f} (核心止損: ${t2['stop_loss']:.2f} ｜ 買區RR: {t2.get('rr', 0):.2f}:1)")
        elif card.staged_entry.get('rejected_tier1'):
            rej = card.staged_entry['rejected_tier1']
            safe_print(f"  • [警示] 階梯風控否決高位追價 : 試算高位進場價 ${rej['target_price']:.2f} 淨盈虧比僅 {rej['rr']:.2f} : 1 (< 1.80:1 門檻)，系統強制否決第一階梯！嚴禁追高，僅限回踩買區！")
    if card.stop_loss and "作廢" not in getattr(card, 'action', ''):
        sl_basis = card.raw_data.get('sl_basis', '') if card.raw_data else ''
        safe_print(f"  • 嚴格防線止損 : {card.stop_loss:.2f}{sl_basis}")
    if card.raw_data and card.raw_data.get('trailing_stop') and "作廢" not in getattr(card, 'action', ''):
        safe_print(f"  • 動態追蹤止損 : {card.raw_data['trailing_stop']}")
    if card.raw_data and card.raw_data.get('dual_tp_str') and "作廢" not in getattr(card, 'action', ''):
        safe_print(f"  • 預期目標獲利 : {card.raw_data['dual_tp_str']}")
    elif card.take_profit and "作廢" not in getattr(card, 'action', ''):
        safe_print(f"  • 預期目標獲利 : {card.take_profit:.2f}")

    if card.raw_data and card.raw_data.get('position_sizing'):
        safe_print(f"  • 部位風險定倉 : {card.raw_data['position_sizing']}")

    # 雙軌盈虧比輸出 (已精算交易摩擦)
    if card.rr_limit or card.rr_market:
        rr_lim_str = f"{card.rr_limit:.2f} : 1" if card.rr_limit else "N/A"
        rr_mkt_str = f"{card.rr_market:.2f} : 1" if card.rr_market else "N/A"
        safe_print(f"  • 雙軌真實淨盈虧比 : 回踩限價淨 RR [{rr_lim_str}] vs 現價市價淨 RR [{rr_mkt_str}] (已扣除雙向手續費+證交稅+滑價)")
        safe_print("    ↳ 比率按假設成交價計算，未估計勝率與期望報酬。")

    if card.raw_data and card.raw_data.get('staged_exit_str'):
        safe_print(f"  • 雙軌階梯出場指引 : {card.raw_data['staged_exit_str']}")

    # 避險對沖監控
    if card.raw_data and card.raw_data.get('hedge_status'):
        safe_print(f"  • 對沖避險監控 : {card.raw_data['hedge_status']}")

    # 訊號失效條件 (Invalidation Rules)
    if card.raw_data and card.raw_data.get('invalidation_rules'):
        safe_print("  • 訊號失效條件 (Invalidation Rules):")
        for rule in card.raw_data['invalidation_rules']:
            safe_print(f"    ↳ {rule}")

    safe_print("=" * 65)


def cmd_analyze(args):
    from core.signals import MarketType
    from core.unified_engine import UnifiedAssetEngine

    code = getattr(args, "code", "") or getattr(args, "code_opt", "")
    if not code:
        print("請指定股票代碼，例如 quantos analyze 2330", file=sys.stderr)
        raise SystemExit(2)
    print("=" * 65)
    print(f"  [查詢] [全資產分析] {code} 多維整合決策卡片")
    print("=" * 65)

    # 智能判斷資產類別 (加密期貨 vs 台股)
    upper_c = code.upper().strip()
    is_crypto = (
        upper_c.endswith("USDT") or
        upper_c.endswith("BUSD") or
        upper_c.endswith("USDC") or
        "-USD" in upper_c or
        upper_c in ["BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "AVAX", "LINK", "SUI", "APT", "NEAR", "AAVE", "MATIC", "OP", "ARB"]
    )
    market = MarketType.CRYPTO_FUTURES if is_crypto else MarketType.TW_STOCK

    engine = UnifiedAssetEngine(code=code, market=market)
    card = engine.analyze()

    if not card:
        print(f"DATA_UNAVAILABLE • 無法取得 {code} 的有效行情或分析結果", file=sys.stderr)
        raise SystemExit(1)

    if market == MarketType.TW_STOCK:
        from core.decision_policy import last_closed_session, scan_rejection, withhold_scan_entry
        from pipelines.pipeline import _arbitrate_card
        card = _arbitrate_card(card)
        code = engine.code
        refusal = scan_rejection(card, last_closed_session(), code=code)
        if refusal:
            withhold_scan_entry(card, refusal)
    view_mode = getattr(args, "view", "both")
    if view_mode in ("novice", "both"):
        from core.novice_formatter import NoviceViewFormatter
        print(NoviceViewFormatter.format_cli_novice_card(card))
    if view_mode in ("pro", "both"):
        _print_analysis_details(card)

    # ── 自動登錄事後回饋帳本 (Empirical Ledger: 建立預測與結果之閉環) ──
    from core.decision_policy import entry_blocked
    blocked = entry_blocked(card)
    if not blocked and os.getenv("QUANTOS_FROZEN_DEMO") != "1":
        try:
            from core.empirical_tracker import EmpiricalTracker
            tracker = EmpiricalTracker()
            tracker.record_prediction(
                symbol=card.symbol,
                price=card.price,
                confidence=card.confidence,
                action=card.action,
                base_score=card.raw_data.get('base_score', card.confidence) if card.raw_data else card.confidence,
                penalties=card.raw_data.get('penalties', []) if card.raw_data else [],
                plan_status=card.raw_data.get('plan_status', '') if card.raw_data else '',
                entry_range=card.entry_range,
                stop_loss=card.stop_loss,
                take_profit=card.take_profit,
                rr_ratio=card.rr_ratio,
                observation_date=(card.raw_data or {}).get("data_date"),
                board=(card.raw_data or {}).get("board") if card.market == MarketType.TW_STOCK else None,
                evidence=(card.raw_data or {}).get("evidence"),
            )
        except Exception as e:
            # 回饋帳本登錄失敗不中斷主流程，但必須留下線索 (預測閉環斷鏈將影響後續校準)
            print(f"[注意] 事後回饋帳本登錄失敗: {e}")

    # 單股檔案預設獨立，只有明確指定才合併至決策清單。
    if market == MarketType.TW_STOCK:
        try:
            raw = card.raw_data or {}
            plan = raw.get("plan") or {}
            name = raw.get("stock_name") or card.symbol.partition(" ")[2]
            single_export = [{
                "code": code, "name": name, "symbol": card.symbol, "board": raw.get("board"),
                "close": card.price, "alpha_score": card.confidence,
                "track_type": plan.get("status") or ("ON-HOLD" if blocked else "RESEARCH"),
                "portfolio_weight_pct": 0.0 if blocked else None,
                "max_allocation_pct": plan.get("max_allocation_pct"),
                "data_date": raw.get("data_date") or raw.get("latest_date"),
                "decision_card": card.to_dict(),
            }]

            from core.card_publication import CardSnapshot, export_json
            folder = os.path.join(PWD, "reports")
            export_json(os.path.join(folder, f"inspected_{code}.json"), single_export)
            safe_print(f"已保存 reports/inspected_{code}.json")
            if getattr(args, "add_to_dashboard", False):
                snapshot = CardSnapshot.publish(folder, single_export, merge=True)
                if snapshot.refresh_views():
                    safe_print("決策清單與圖表已更新。")
                else:
                    safe_print("決策清單已更新，可在 /decision 查看摘要。")
        except Exception as exc:
            safe_print(f"診斷報告未完成 • {exc}", file=sys.stderr)
            raise SystemExit(1) from exc

    from core.data_router import _offline
    if getattr(args, "notify", False) and _offline():
        print("離線模式無法傳送通知。", file=sys.stderr)
        raise SystemExit(1)
    if getattr(args, "notify", False):
        try:
            import crypto_futures as cf
            extra_notes = []
            # 台股隔日沖標籤
            for dim in card.dimensions:
                if "隔日沖大戶重度插旗" in dim.get('desc', ''):
                    extra_notes.append("[注意] 警報: 隔日沖大戶插旗，明日 09:00~09:20 嚴防開高倒貨！")
                    break
                elif "隔日沖短線客介入" in dim.get('desc', ''):
                    extra_notes.append("[信號] 提示: 隔日沖短線介入，明日早盤震盪加劇")
                    break

            # 幣圈清算磁吸標籤
            liq = card.raw_data.get('liq_info')
            if liq:
                extra_notes.append(f"[磁吸] 清算磁吸: {liq.get('magnet_direction')}")
                extra_notes.append(f"   ↳ 50x多強平: {liq.get('long_50x') or 0:.1f} | 50x空強平: {liq.get('short_50x') or 0:.1f}")

            msg_lines = [
                f"【量化決策卡: {card.symbol}】",
                f"現價: {card.price:.2f} | 信心分: {card.confidence:.1f}",
                f"建議動作: {card.action}",
                f"核心結論: {card.verdict}",
                f"進場區間: {card.entry_range[0]:.2f} ~ {card.entry_range[1]:.2f}" if card.entry_range else "",
                f"止損位: {card.stop_loss:.2f}" if card.stop_loss else "",
                f"目標價: {card.take_profit:.2f}" if card.take_profit else "",
                f"盈虧比: {card.rr_ratio:.2f}:1" if card.rr_ratio else ""
            ]
            if extra_notes:
                msg_lines.extend(extra_notes)
            msg_text = "\n".join([l for l in msg_lines if l])
            cf.push_summary(msg_text)
        except Exception as e:
            print(f"[注意] LINE 推播異常: {e}")

    if getattr(args, "plot", False):
        try:
            from core.chart_engine import InstitutionalChartEngine
            print("=" * 65)
            print(f"  [統計] 正在為 {code} 渲染全維度機構級雙主題量化交易圖 (淺色白底 + 深色夜黑)...")
            engine = InstitutionalChartEngine()
            instrument = code + card.raw_data["board"] if market == MarketType.TW_STOCK else code
            days = getattr(args, "days", 90)
            out_img = engine.generate_chart(instrument, days=days, dark=False)
            out_img_dark = engine.generate_chart(instrument, days=days, dark=True)
            if not out_img or not out_img_dark:
                raise RuntimeError("無法完成兩種主題的行情圖")
            if out_img:
                print(f"  [通過] [完成] 淺色機構級交易圖: {out_img}")
            if out_img_dark:
                print(f"  [通過] [完成] 深色機構級交易圖: {out_img_dark}")
        except Exception as e:
            print(f"交易圖產出失敗 • {e}", file=sys.stderr)
            raise SystemExit(1) from e

    if _offline():
        return
    # 估值帳本結算 (ValuationTracker: 對已達 T+20/T+60/T+120 的舊記錄以實際股價結算)
    try:
        from core.valuation_tracker import get_tracker
        _trk = get_tracker()
        _res = _trk.settle_records()
        if _res.get('newly_settled'):
            print(f"  [估值帳本] 本次結算 {_res['newly_settled']} 筆 (帳本總記錄 {_res['total_records']})")
    except Exception as _e:
        print(f"  [注意] 估值帳本結算失敗: {_e}")

def cmd_crypto(args):
    print("=" * 65)
    print("  [信號] [加密貨幣] 4h/1h 交易策略與 Paper V2 避險對沖掃描")
    print("=" * 65)
    if args.report:
        from core.hedge_engine import PaperV2HedgeManager
        mgr = PaperV2HedgeManager()
        summary = mgr.get_summary_report()
        print(f"Paper V2 避險複驗狀態: {summary.get('status')}")
        print(f"累積訊號總數: {summary.get('total_signals', 0)} 筆 | 已結算筆數: {summary.get('settled_count', 0)} 筆")
        if summary.get("settled_count", 0) > 0:
            print(f"勝率: {summary.get('win_rate')}% | 淨 Profit Factor (PF): {summary.get('net_pf')}")
            print(f"平均淨報酬: {summary.get('avg_net_pnl')}%")
            print(f"硬性閘門檢核: {'[通過] 通過' if summary.get('gate_passed') else '[處理中] 累積中/未達標'}")
        else:
            print(f"說明: {summary.get('msg')}")
    else:
        cmd = [sys.executable, os.path.join(PWD, "pipelines", "crypto_futures.py")]
        print(run_sub(cmd))

# 2026-09-29 修復(debug-deep8): 原此處有一個完整的 cmd_dashboard 定義(含黑馬雷達/月營收
# ATH 附掛), 被模組後方 ~1026 行的第二個同名定義整個覆蓋 — 屬死碼, 且其「外層 1200s 逾時」
# 的關鍵註解隨之失效(現行版只用 900s, pipeline 吃滿 700s 後深度分析會被外層砍掉)。
# 已刪除死碼; 逾時已在現行版對齊 1200s。黑馬/營收附掛如需恢復請另案接回現行定義。


def _sector_comparisons(report):
    if not report:
        return
    print(f"{report['date']} · {report['name']} · 收盤價未還原權息")
    if report.get("classification_period"):
        print(f"公開資訊觀測站 {report['classification_period']} 月報分類，依申報期限篩選，可能含後續修訂。")
    print(f"高於 20 日均線的比率 {_observation(report['ma20_breadth_pct'], '.1f', '%')} "
          f"（{report['ma20_samples']} 檔）")
    for n in (5, 20):
        key = f"rs_{n}d"
        print(f"{n} 日等權平均相對加權指數 {_observation(report[key], '+.3f', ' 個百分點')} "
              f"（{report[key + '_samples']} 檔）")
    if not report["rs_20d_samples"]:
        print("完整比較需要連續 21 個交易日。可執行 quantos sync --type sectors。")


def cmd_sector(args):
    """Report only dated sector samples and supplied industry relationships."""
    from core.sector_engine import SectorEngine
    engine = SectorEngine()
    query = str(getattr(args, "name", "") or "").strip()
    if query and (query[:4].isdigit() and len(query) >= 4):
        profile = engine.get_stock_profile(query)
        print(f"{profile['symbol']} {profile['name']} · {profile['sector_name'] or '分類未收錄'}")
        if profile.get("classification_period"):
            print(f"申報期限 {profile['classification_date']} · 匯出日期 {profile['classification_exported']}")
        elif profile.get("classification_date"):
            print(f"產業分類日期 {profile['classification_date']}")
        _sector_comparisons(engine.analyze_sector(query))
        if profile.get("tier") or profile.get("node_detail"):
            print(" · ".join(x for x in (profile.get("tier"), profile.get("node_detail")) if x))
        if profile.get("thematic_tags"):
            print("、".join(profile["thematic_tags"]))
        print(profile.get("supply_chain_chain") or "未收錄供應鏈關係。")
        peers = profile["peers_matrix"]
        if peers:
            basis = "直接同業" if profile["peer_basis"] == "DECLARED" else "同產業比較"
            print(f"{basis} · {profile['peer_date']} · 顯示 {len(peers)}/{profile['peer_candidates']} 檔")
            for row in peers:
                print(f"  {row['code']} {row['name']}  {row['close']:,.2f}  {_observation(row['pct'], '+.2f', '%')}")
        return

    if query:
        match = engine.analyze_sector(query)
        rows = [match] if match else []
    else:
        rows = engine.rank_sectors()[:max(1, int(getattr(args, "top", 15) or 15))]
    if not rows:
        print("找不到相符產業或缺少同日報價。")
        return
    basis = "收盤價 × 成交股數估算" if engine.turnover_basis == "CLOSE_TIMES_SHARES" else "申報成交額"
    print(f"{engine.quote_date} · 產業成交額排序 · {basis} · 共 {rows[0]['covered_universe_count']:,} 檔")
    print("產業  涵蓋檔數  金額（億元）  占比  可比漲跌樣本  平均漲跌  上漲占比")
    for row in rows:
        print(f"{row['name']}  {row['observed']}/{row['members']}  {_observation(row['total_val_億'])}  "
              f"{_observation(row['turnover_share_pct'], '.2f', '%')}  {row['return_samples']}  "
              f"{_observation(row['avg_pct'], '+.2f', '%')}  {_observation(row['breadth_pct'], '.1f', '%')}")
        if query:
            _sector_comparisons(row)
            for stock in row["stocks"]:
                print(f"  {stock['code']} {stock['name']}  {stock['close']:,.2f}  "
                      f"{_observation(stock['pct'], '+.2f', '%')}")
    print("— 表示缺少可比報價。")


def _observation(value, fmt=".2f", unit=""):
    """A measured zero is different from a missing market observation."""
    return "—" if value is None else f"{value:{fmt}}{unit}"


def cmd_revenue(args):
    from core.revenue_engine import RevenueEngine
    engine = RevenueEngine()

    if args.code:
        report = engine.analyze_revenue(args.code)
        print(f"\n[月營收] {report.code} {report.symbol_name}  |  基準日 {report.as_of_date}")
        if not report.history:
            print("DATA_UNAVAILABLE  沒有可用的月營收資料。")
            return
        print("月份         營收 (百萬元)        月增        年增")
        for row in report.history[-6:]:
            print(
                f"{row['ym']}  {row['revenue']:>17,.2f}  "
                f"{_observation(row['mom'], '+.2f', '%'):>10}  {_observation(row['yoy'], '+.2f', '%'):>10}"
            )
        if report.score is None:
            print("已有公告數字，缺少計算動能所需的連續月份或同比資料。")
            return
        print(f"{report.rating} ({report.score:.1f}/100)  {report.comment}")
        if report.is_ath:
            print("觀測期間營收新高")
        print(f"年增率變化 {report.alpha_rev:+.2f} pp  |  Z-Score {_observation(report.z_score, '+.2f')}")
        print(f"前瞻年化 EPS {_observation(report.projected_annual_eps)}  |  單季估計 {_observation(report.projected_q_eps)}")
        print(f"價格反應  {report.pead_status or '資料不足'}")
        return

    top_n = getattr(args, "top", 15) or 15
    codes = ["2330", "2454", "2317", "2382", "3035", "3661", "3443", "6669", "3008", "2379", "3374", "6415", "6907", "2603", "2002", "3081", "4979", "6290", "1727", "2615", "6426"]
    ranked = []
    for code in codes:
        try:
            row = engine.analyze_revenue(code)
            if row.score is not None:
                ranked.append(row)
        except (OSError, ValueError) as exc:
            print(f"[{code}] 資料讀取失敗 ({type(exc).__name__})")
    ranked.sort(key=lambda r: (r.is_ath, r.yoy_pct, r.alpha_rev), reverse=True)
    print(f"\n[月營收動能] 追蹤清單可評分 {len(ranked)}/{len(codes)}  |  前 {top_n} 名")
    print("代碼    公司        評級      營收 (百萬元)       月增       年增     加速度")
    for row in ranked[:top_n]:
        print(
            f"{row.code:<6} {row.symbol_name:<8} {row.rating.split()[0]:<5}"
            f"{row.revenue:>16,.2f} {row.mom_pct:>+8.1f}% {row.yoy_pct:>+8.1f}% {row.alpha_rev:>+8.1f} pp"
        )
    print("輸入 quantos revenue <股票代碼> 查看單一標的。")


def cmd_darkhorse(args):
    from core.darkhorse_engine import DarkHorseEngine

    engine = DarkHorseEngine()

    if args.code:
        res = engine.analyze_darkhorse(args.code)
        if not res:
            print(f"[注意] 無法取得 {args.code} 之 K 線或分析資料。")
            return
        print("=" * 72)
        print(f"  [目標] [潛力黑馬挖掘雷達] {res.code} {res.name} (現價: {res.price:.2f})")
        print("=" * 72)
        print(f"綜合評級: {res.tier} (黑馬爆發指數: {res.score:.1f}/100)")
        print(f"操盤結論: {res.action_verdict}")
        print("-" * 72)
        print("【五大維度量化診斷】")
        print(f"  1. 產業掩護 : 所屬【{res.sector_name}】(排名第 {res.sector_rank}/{res.sector_total} 名)")
        print(f"     ↳ 領頭羊 {res.sector_leader_name} ({res.sector_leader_pct:+.1f}%) | 補漲落後空間: {res.catchup_gap_pct:+.1f}%")
        print(f"  2. 低檔基期 : 60日相對位階 {res.base_pos_60d:.1f}% | 距離季線 MA60: {res.dist_ma60_pct:+.1f}% (安全基期)")
        print(f"  3. 主力籌碼 : {res.dominant_faction} | 5日集中度: {res.chip_concentration_5d:+.1f}%")
        print(f"     ↳ 主力成本: {res.anchor_cost:.2f} (現價偏離 {res.anchor_cost_dev_pct:+.1f}%，形成下檔保護)")
        print(f"  4. 營收轉機 : 【{res.rev_rating}】最新月營收 YoY: {res.rev_yoy_pct:+.1f}% (加速度: {res.rev_alpha:+.1f}pp | F-Score: {res.fscore}/9)")
        print(f"  5. 結構壓縮 : VCP 波動壓縮比率: {res.vcp_ratio:.2f} ({'籌碼沉澱完畢' if res.vcp_ratio<0.75 else '震盪整理中'})")
        print("-" * 72)
        print("【實戰盈虧比與補漲試算】")
        print(f"  • 預期補漲目標 : +{res.estimated_upside_pct:.1f}%")
        print(f"  • 預估盈虧比 (RR) : {res.rr_ratio:.2f} : 1")
        print("=" * 72)
    else:
        top_n = getattr(args, "top", 12) or 12
        print("=" * 75)
        print(f"  [評等] [全市場潛力黑馬排行榜 (Top {top_n})] (Top Dark Horse Breakout Radar)")
        print("=" * 75)
        darkhorses = engine.scan_universe_darkhorses()
        print(f"{'代碼':<6} {'名稱':<8} {'黑馬評級':<16} {'所屬族群':<12} {'位階':<6} {'補漲空間':<8} {'主力集中':<8} {'黑馬分'}")
        print("-" * 75)
        for d in darkhorses[:top_n]:
            tier_short = d.tier.split("(")[0].strip()
            print(f"{d.code:<6} {d.name:<8} {tier_short:<14} {d.sector_name[:6]:<12} {d.base_pos_60d:>4.0f}%  {d.catchup_gap_pct:>+6.1f}%  {d.chip_concentration_5d:>+6.1f}%  {d.score:>5.1f}分")
        print("=" * 75)
        print("[提示] 提示: 輸入 `python main.py darkhorse <股票代碼>` 即可查看該檔黑馬五維深度診斷！")


def cmd_sync(args):
    """全市場數據官方 Bulk 自動補檔 (MI_INDEX / T86 / 月營收)"""
    months = getattr(args, "months", None)
    reuse_reports = getattr(args, "reuse_reports", False)
    if reuse_reports and args.type != "history":
        print("--reuse-reports 只適用於個股 history。", file=sys.stderr)
        raise SystemExit(2)
    if months is not None and args.type not in ("history", "index", "revenue"):
        print("--months 只適用於個股 history、加權指數 index 和月營收 revenue。", file=sys.stderr)
        raise SystemExit(2)
    if args.type in ("valuation", "breadth") and (getattr(args, "codes", None) is not None
                                                  or getattr(args, "limit", None) is not None):
        print("估值與市場寬度需核對上市、上櫃整份報表，請移除 --codes 與 --limit。", file=sys.stderr)
        raise SystemExit(2)
    branch_file = getattr(args, "branch_file", None)
    if args.type == "branch-supplement":
        from core.taiwan_branch_supplement import sync as sync_supplement
        from core.taiwan_board import BAD_REPORT
        import zipfile

        if branch_file or args.codes or args.date or args.limit is not None:
            print("分點補充檔按固定日期與代號核對，請省略額外選項。", file=sys.stderr)
            raise SystemExit(2)
        try:
            report = sync_supplement()
        except BAD_REPORT + (zipfile.BadZipFile,) as exc:
            print("請在連線模式先載入交易所歷史日報。", file=sys.stderr)
            raise SystemExit(1) from exc
        print("新增", report["saved"], "沿用", report["reused"], "待補", report["failed"])
        if report["failed"]:
            raise SystemExit(1)
        return
    if args.type == "branch-archive":
        from core.taiwan_branch_archive import import_archive
        from core.taiwan_board import BAD_REPORT
        import csv
        import zipfile

        if args.codes or args.date or args.limit is not None:
            print("分點封存檔按固定交易日匯入，請省略 --codes、--date、--limit。", file=sys.stderr)
            raise SystemExit(2)
        try:
            result = import_archive(branch_file, progress=lambda i, d, n: print(i, d, n, flush=True) if i % 25 == 0 else None)
        except BAD_REPORT + (zipfile.BadZipFile, csv.Error) as exc:
            print("分點封存檔匯入失敗，請檢查發行版本與本機日報。", type(exc).__name__, file=sys.stderr)
            raise SystemExit(1) from exc
        print("封存檔可用組數", result["saved"], "日報無對應價格", result.get("noPrice", 0), "未通過", result.get("rejected", 0))
        return
    if branch_file is not None and args.type != "branch-shares":
        print("--branch-file 需搭配 --type branch-shares 或 branch-archive。", file=sys.stderr)
        raise SystemExit(2)
    if args.type in ("branches", "branch-gaps", "branch-esb", "branch-shares"):
        import sqlite3

        from core.exchange_quotes import quote_day
        from core.taiwan_board import BAD_REPORT
        from core.taiwan_branches import import_shares, sync_market

        day = args.date or quote_day()
        if args.type == "branch-shares" and (args.codes or args.limit is not None):
            print("逐股明細檔一次只匯入一日，請省略 --codes 與 --limit。", file=sys.stderr)
            raise SystemExit(2)

        def display(state):
            if not state["done"] or state["done"] % 25 == 0:
                print(state["current"], state["done"], "/", state["total"], flush=True)

        try:
            if args.type == "branch-shares":
                result = import_shares(day, branch_file)
                print("匯入檔數", result["saved"], "分點筆數", result["rows"],
                      "未通過核對", result["rejected"], "報表未列", result["absent"])
                if result["rejected"] or result["absent"]:
                    raise SystemExit(1)
            else:
                codes = args.codes.split(",") if args.codes is not None else None
                result = sync_market(day, args.limit if args.limit is not None else 1,
                                     symbols=codes, progress=display, emerging_only=args.type == "branch-esb",
                                     gaps_only=args.type == "branch-gaps")
                print("新增", result["saved"], "沿用", result["reused"], "封存檔", result.get("archived",0), "無成交價", result["noPrice"],
                      "未列名", result["notListed"], "待補", result["failed"])
                if result["failed"]:
                    raise SystemExit(1)
        except BAD_REPORT + (sqlite3.Error,) as exc:
            print("分點作業未完成，請核對日期、市場日報或資料權限。", type(exc).__name__, file=sys.stderr)
            raise SystemExit(1) from exc
        return
    if args.type == "statements":
        from core.taiwan_board import BAD_REPORT
        from core.taiwan_statements import sync
        if args.codes or args.date:
            print("statements 依全市場季別下載，請省略 --codes、--date。", file=sys.stderr)
            raise SystemExit(2)
        try:
            sync(8 if args.limit is None else args.limit)
        except BAD_REPORT as exc:
            print(f"財報未全部完成，保留已核對資料。{type(exc).__name__}", file=sys.stderr)
            raise SystemExit(1) from exc
        return
    if args.type == "market":
        from core.taiwan_board import BAD_REPORT, backfill
        if args.codes or args.date:
            print("market 取最近交易日的全市場資料，請省略 --codes、--date。", file=sys.stderr)
            raise SystemExit(2)
        try:
            backfill(21 if args.limit is None else args.limit)
        except BAD_REPORT as exc:
            print(f"市場報表未完成，已核對的日期可續用。{type(exc).__name__}", file=sys.stderr)
            raise SystemExit(1) from exc
        return
    if args.type == "sectors":
        import sqlite3
        from core.exchange_quotes import quote_day
        from core.market_data_sync import MarketDataSync
        from core.sector_sessions import sync
        try:
            if args.limit is not None or args.codes:
                raise ValueError("產業比較使用整體市場，請省略 --codes 與 --limit。")
            day = quote_day(args.date)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            raise SystemExit(2) from exc
        print(f"核對截至 {day} 的 21 個交易日。月報依申報期限篩選，可能含後續修訂。", flush=True)
        try:
            result = sync(MarketDataSync(), day, progress=lambda line: print(line, flush=True))
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            print(f"產業比較未完成。{exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        print(f"[OK] 產業名單 {result['period']} · {result['members']:,} 檔 · "
              f"核對 {result['sessions']} 個交易日，本次下載 {result['downloaded']} 日。")
        return
    if args.type == "quality":
        from core.mops_fundamentals import sync_quality
        from core.exchange_quotes import quote_day
        from core.scan_inputs import symbols
        try:
            if args.limit is not None or not args.codes:
                raise ValueError("請以 --codes 指定普通股，例如 quantos sync --type quality --codes 2317。")
            symbols(args.codes)
            day = quote_day(args.date)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            raise SystemExit(2) from exc
        print(f"依 {day} 的申報期限核對財報。每檔需 9 至 12 份報表，可能含後續修訂。", flush=True)
        try:
            sync_quality(args.codes, day, progress=lambda line: print(line, flush=True))
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"財報核對未完成。{exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        return
    if args.type == "screen":
        if args.date or args.limit is not None or not args.codes:
            print("請指定 --codes，例如 quantos sync --type screen --codes 2330。僅支援最近收盤日。", file=sys.stderr)
            raise SystemExit(2)
        from core.scan_inputs import describe, prepare, symbols
        try:
            selected = symbols(args.codes)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            raise SystemExit(2) from exc
        try:
            report = prepare(args.codes, output=lambda line: print(line, flush=True))
            if not describe(report):
                raise ValueError("仍有必要資料未通過核對。")
            if not all(all(item["risk"].values()) for item in report["items"]):
                raise ValueError("風控資料未通過核對，請先確認大盤與法規清單。")
        except Exception as exc:
            print(f"選股補檔未完成。個別來源已寫入的資料會保留。{exc}", file=sys.stderr)
            print(f"檢查本機資料可用 quantos scan --check --codes {','.join(selected)}", file=sys.stderr)
            raise SystemExit(1) from exc
        print(f"執行以下指令將更新本機研究清單。\nquantos scan --offline --codes {','.join(selected)}")
        return
    if args.type == "history":
        from core.stock_history import update

        if not args.codes or args.limit is not None:
            print("請指定 --codes，例如 quantos sync --type history --codes 2330,6488。無須 --limit。", file=sys.stderr)
            raise SystemExit(2)

        def progress(i, count, label):
            print(f"  [{i}/{count}] {label}", flush=True)

        try:
            from core.market_data_sync import DB_PATH
            results = update(args.codes, args.date, months=3 if months is None else months,
                             progress=progress, screen_database=DB_PATH if reuse_reports else None)
        except (OSError, ValueError) as exc:
            print(f"個股日線未全部更新。{exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        for record in results:
            print(f"{record['symbol']} · {record['start']} 至 {record['end']} · {record['sessions']} 日"
                  f" · 末日收盤 NT${record['last_close']:,.2f} · {record['last_shares']:,} 股"
                  f" · 本機共 {record['total']} 日，截至 {record['latest']}")
        print("台幣原始成交價，未還原除權息與分割。跨公司行動日期時，請先核對價格基準。")
        if any(record["total"] < 20 for record in results):
            print("不足 20 個成交日的標的尚無法繪製日線，請增加 --months。")
        return
    if args.type == "adr":
        from core.macro_arbitrage import MacroArbitrageEngine
        from core.macro_data_fetcher import MacroDataFetcher
        if args.date or args.codes or args.limit is not None:
            print("ADR 匯入固定讀取最近兩年的 TSM 和 USD/TWD，不接受日期、代號或數量。", file=sys.stderr)
            raise SystemExit(2)
        rows = MacroDataFetcher.get_adr_history(days=500, force_refresh=True)
        if not rows:
            print("TSM 及 USD/TWD 配對日線未更新。請確認網路、離線設定和快取寫入權限。", file=sys.stderr)
            raise SystemExit(1)
        matched = MacroArbitrageEngine().get_adr_history(days=250)
        print(f"Yahoo Finance · TSM × USD/TWD 最近 {len(rows)} 筆 · {rows[0]['date']} 至 {rows[-1]['date']}")
        if matched:
            latest = matched[-1]
            print(f"與 2330 收盤價同日的最近 {len(matched)} 筆 · {latest['date']} 溢價 {latest['premium_pct']:+.2f}%")
        else:
            print("本機還沒有同日的 2330 收盤價。可使用 quantos sync --type quote 匯入台股日報。")
        print("各市場收盤時間不同。僅供收盤後回顧。")
        return
    if args.type in ("tx", "futures"):
        from core.taifex_futures import sync
        if args.codes or args.limit is not None:
            print("台指期匯入涵蓋所有交割月份，不能指定代號或筆數。", file=sys.stderr)
            raise SystemExit(2)
        try:
            report = sync(args.date)
        except Exception as exc:
            print(f"台指期日報未更新，保留原本資料。{exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        print(f"{report['date']} · 台指期 TX · 期交所日報")
        for row in report["contracts"]:
            print(f"  {row['month']} · 日盤末筆 {_observation(row['last'], ',.0f')} 點"
                  f" · 結算 {row['settlement']:,.2f} 點 · 未平倉 {row['open_interest']:,} 口")
        return
    if args.type in ("options", "txo"):
        from core.taifex_options_sync import fetch_and_store_taifex_options
        if args.codes or args.limit is not None:
            print("TXO 按完整交易日核對，不能指定部分代碼或筆數。", file=sys.stderr)
            raise SystemExit(2)
        try:
            fetch_and_store_taifex_options(query_date=args.date)
        except Exception as exc:
            print(f"TXO 日報未更新，保留原本資料。{exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        return
    if args.type == "cb":
        from core.convertible_quotes import sync
        try:
            report = sync(args.date)
        except Exception as exc:
            print(f"轉債日報未更新，保留原本資料。{exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        print(f"{report['quote_date']} 股債同日配對 {report['paired_count']}/{report['board_count']} 檔"
              f" · 債券發行資料日 {report['registry_date']}")
        for reason, count in report["rejected"].items():
            print(f"略過 {count} 檔 · {reason}")
        print("僅使用達生效日的看板價格。轉換、贖回與停止交易期間仍須查閱發行公告。")
        return
    from core.market_data_sync import MarketDataSync, dividend_error, source_error
    if args.type == "revenue" and months is not None:
        from core.exchange_quotes import quote_day
        from core.revenue_archive import MAX_MONTHS
        if (getattr(args, "codes", None) is not None or getattr(args, "limit", None) is not None
                or type(months) is not int or not 1 <= months <= MAX_MONTHS):
            print(f"月營收按兩市場整批核對，請指定 --months 1 至 {MAX_MONTHS}。", file=sys.stderr)
            raise SystemExit(2)
        try:
            through = quote_day(args.date)
        except ValueError as exc:
            print(f"請指定已收盤的交易日。{exc}", file=sys.stderr)
            raise SystemExit(2) from exc
    elif args.type in ("revenue", "eps", "dividend") and args.date:
        print("申報與股利來源只提供目前可下載的資料，不能指定歷史基準日。", file=sys.stderr)
        raise SystemExit(2)

    def _filings(stats, period):
        counts = f"上市 {stats['twse_count']:,} 筆、上櫃 {stats['tpex_count']:,} 筆"
        error = source_error(stats)
        if error == "PROJECTION_WRITE_FAILED":
            raise RuntimeError(f"{error} · 資料庫已寫入，研究用 JSON 未更新，請核對檔案後重試。")
        if error:
            raise RuntimeError(f"{error} · {counts}。請核對網路與兩市場的回應。")
        print(f"  [OK] 最新申報期 {stats[period]} · {counts} · 入庫 {stats['total_updated']:,} 筆")

    # 收集失敗步驟，避免結尾一律報「全流程完成」而掩蓋中斷/失敗的事實。
    _sync_failures = []

    def _fail(msg):
        _sync_failures.append(msg)
        print(msg)

    syncer = MarketDataSync()
    print("=" * 65)
    print("  [執行] 下載與核對公開市場資料")
    print("=" * 65)
    t0 = time.time()
    if args.type in ("all", "calendar"):
        from datetime import date as calendar_date
        from core.trading_calendar import update_calendar_from_twse, backfill_calendar_from_market_data
        try:
            year = calendar_date.fromisoformat(args.date).year if args.date else None
            if update_calendar_from_twse(year):
                print(f"  [OK] 已核對證交所{year or '最新'}年表，區分交易日、僅交割日及休市日。")
            else:
                _fail("  [失敗] 證交所年表無法核對，保留原設定。")
            check = backfill_calendar_from_market_data()
            print(f"  [檢查] {check['total_files']} 檔本地日線，缺少 {len(check['missing_sessions'])} 個交易日，"
                  f"另有 {len(check['unexpected_sessions'])} 個非交易日出現成交紀錄。")
            for key in ("missing_sessions", "unexpected_sessions"):
                if check[key]:
                    print(f"  [待核對] {key} {check[key][:8]}")
        except (OSError, ValueError) as exc:
            _fail(f"  [失敗] 交易日曆檢查失敗 {exc}")
    if args.type in ("all", "quote"):
        print("▶ 正在執行全市場每日收盤行情同步 (TWSE MI_INDEX + TPEx Quotes)...")
        try:
            res_q = syncer.sync_daily_quotes(args.date)
            print(f"  [OK] {res_q['trade_date']} · 上市 {res_q['twse_count']:,} 筆、上櫃 {res_q['tpex_count']:,} 筆"
                  f" · 成交股數 · 已更新 {res_q['updated_cache_files']} 個快取")
            if res_q.get("cache_issues"):
                issues = list(res_q['cache_issues'].items())
                _fail(f"  [部分失敗] {len(issues)} 個快取未寫入，請核對交易日與原始資料。{issues[:5]}")
            if res_q.get("index_issue"):
                _fail(f"  [部分失敗] 個股已寫入，指數未更新。{res_q['index_issue']}")
        except Exception as exc:
            _fail(f"  [失敗] 無法完成兩市場行情核對與寫入。{exc}")
    if args.type == "index":
        try:
            index = syncer.sync_index_history(args.date, months=14 if months is None else months,
                                              progress=lambda line: print(line, flush=True))
            print(f"  [OK] 加權指數 {index['start']} 至 {index['end']}，完成 {index['sessions']} 日四價與全市場成交股數核對。")
        except Exception as exc:
            _fail(f"  [失敗] 加權指數資料未更新。{exc}")
    if args.type in ("all", "chip"):
        print("▶ 正在執行全市場每日三大法人買賣超同步 (TWSE T86 + TPEx 3-Inst)...")
        try:
            res_c = syncer.sync_institutional_chips(args.date)
            print(f"  [OK] 完成: TWSE {res_c['twse_count']} 檔, TPEx {res_c['tpex_count']} 檔 | 交易日: {res_c['trade_date']}")
        except Exception as exc:
            _fail(f"  [失敗] 法人日報核對或寫入失敗，保留既有紀錄。{exc}")
    if args.type in ("all", "valuation"):
        print("▶ 核對兩市場最新估值日報與產業分類")
        try:
            valuations = syncer.sync_market_snapshot(args.date)
            issue = source_error(valuations)
            if issue:
                raise ValueError(issue)
            print(f"  [OK] {valuations['snapshot_date']} 上市 {valuations['twse_count']:,} 檔"
                  f"、上櫃 {valuations['tpex_count']:,} 檔，合計 {valuations['total_updated']:,} 檔。")
            print(f"  有本益比 {valuations['pe_count']:,} 檔、股價淨值比 {valuations['pb_count']:,} 檔"
                  f"、殖利率 {valuations['yield_count']:,} 檔。")
            print(f"  產業分類出表日為上市 {valuations['twse_industry_date']}、上櫃 {valuations['tpex_industry_date']}。"
                  "晚於研究日的分類不回填。")
            print(f"  同日法人資料核對 {valuations['institutional_matches']:,} 檔，其餘留空。")
        except Exception as exc:
            _fail(f"  [失敗] 官方估值僅提供最新一期，未更新估值。{exc}")
    if args.type in ("all", "revenue"):
        try:
            if months is not None:
                print(f"核對 {through} 前已到申報期限的 {months} 個月。歷史檔可能含事後修訂。")
                report = syncer.sync_revenue_history(through, months, progress=lambda line: print(line, flush=True))
            else:
                print("下載兩市場最新月營收申報（TWSE 與 TPEx OpenAPI）")
                report = syncer.sync_monthly_revenue()
            _filings(report, "latest_ym")
        except Exception as exc:
            _fail(f"  [失敗] 月營收同步失敗。{exc}")
    if args.type in ("all", "margin"):
        print("▶ 正在執行全市場信用交易與借券賣出同步 (TWSE MI_MARGN + TPEx Margin + SBL)...")
        try:
            from core.margin_chip_engine import sync_margin_data
            m_cnt = sync_margin_data(trade_date=args.date)
            scope = args.date or "最近五個交易日"
            print(f"  [OK] {scope}，完成信用交易與借券餘額核對，共 {m_cnt:,} 筆資券紀錄")
        except Exception as e:
            _fail(f"  [失敗] 信用交易同步失敗: {e}")
    if args.type == "recall" or (args.type == "all" and not args.date):
        print("▶ 正在核對上市及上櫃停券預告表...")
        try:
            from core.recall_notices import sync_notices
            if args.date:
                raise ValueError("預告表僅提供最新一期，不接受指定歷史日期。")
            for market, notice in sync_notices().items():
                print(f"  [OK] {market} 更新日 {notice['date']}，{notice['count']} 筆預告。")
        except Exception as exc:
            _fail(f"  [失敗] 停券預告無法核對，保留既有紀錄。{exc}")
    if args.type in ("all", "regulatory"):
        print("▶ 正在執行證交所/櫃買處置股票與注意股票同步 (TWSE Punish/Notice + TPEx Warning)...")
        try:
            from core.source_health import MissingSourceError, require_attr
            _rg = require_attr("core.regulatory_guardrail", "sync_regulatory_status")
            r_cnt = _rg.sync_regulatory_status()
            print(f"  [OK] 完成: 處置與注意股票管制名單入庫 {r_cnt} 筆")
        except Exception as e:
            from core.source_health import MissingSourceError
            if isinstance(e, MissingSourceError):
                _fail("  [中斷] 處置/注意股票同步無法執行 (原始碼遺失):")
                for _ln in str(e).splitlines():
                    print(f"    {_ln}")
            else:
                _fail(f"  [失敗] 處置/注意股票同步失敗: {e}")
    if args.type in ("all", "breadth"):
        print("▶ 核對上市、上櫃漲跌家數與交易日期")
        try:
            from core.market_breadth_engine import sync_market_breadth, get_latest_market_breadth
            result = sync_market_breadth(trade_date=args.date)
            if result.get("status") != "OK":
                raise RuntimeError(result.get("error") or "BREADTH_NO_DATA")
            day = result["date"]
            reading = get_latest_market_breadth(target_date=day)
            if not reading or dict(reading, status="OK") != result:
                raise RuntimeError("BREADTH_READBACK_MISMATCH")
            print(f"  [OK] {day} 共上漲 {reading['total_advance']:,} 檔，下跌 {reading['total_decline']:,} 檔"
                  f"。上漲占漲跌家數 {reading['adr_pct']:.2f}%，分母排除平盤與無法比價。")
            for board, title in (("twse", "上市"), ("tpex", "上櫃")):
                print(f"  {title} 上漲 {reading[board + '_advance']:,}，下跌 {reading[board + '_decline']:,}"
                      f"，平盤 {reading[board + '_flat']:,}。")
        except Exception as e:
            _fail(f"  [失敗] 市場寬度同步失敗 {e}")
    if args.type in ("all", "macro"):
        print("▶ 正在執行期交所外資台指期未平倉與選擇權 Put/Call Ratio 宏觀同步...")
        try:
            from core.taifex_macro_engine import sync_taifex_macro_report, get_latest_taifex_macro
            macro = sync_taifex_macro_report(target_date=args.date)
            if macro["error"] or not macro["written"]:
                raise RuntimeError(macro["error"] or "TAIFEX_NO_ROWS_WRITTEN")
            day = macro["dates"][-1]
            row = get_latest_taifex_macro(target_date=day)
            if not row or row["date"] != day:
                raise RuntimeError("TAIFEX_READBACK_MISMATCH")
            print(f"  [OK] {day} 台指期外資成交淨額 {row['foreign_tx_net_volume']:+,} 口"
                  f" · 淨未平倉 {row['foreign_tx_net_oi']:+,} 口 · 買賣權未平倉比 {row['pc_ratio']:.2f}%")
            if row.get("volume_ratio") is not None:
                print(f"  買賣權成交量比 {row['volume_ratio']:.2f}%")
        except Exception as e:
            _fail(f"  [失敗] 期交所宏觀數據同步失敗: {e}")
    if args.type in ("all", "tdcc"):
        print("▶ 正在執行臺灣集中保管結算所 (TDCC) 集保戶股權分散表同步...")
        try:
            from core.tdcc_shareholder_engine import import_week
            weekly = import_week(expected_date=args.date if args.type == "tdcc" else None)
            print(f"  [OK] 集保資料日 {weekly['date']}，完成 {weekly['count']:,} 檔、{weekly['band_count']:,} 筆分級與總數核對")
        except Exception as e:
            _fail(f"  [失敗] 集保股權分散同步失敗: {e}")
    if args.type in ("all", "eps"):
        print("▶ 下載上市與上櫃公司累計 EPS，另存年化估算值。")
        try:
            _filings(syncer.sync_official_eps(), "latest_period")
        except Exception as e:
            _fail(f"  [失敗] 官方 EPS 同步失敗: {e}")
    if args.type in ("all", "dividend"):
        print("▶ 查詢 Yahoo 股利事件，僅彙整完整年度。殖利率另需全年未調整收盤價。")
        try:
            codes = args.codes.split(",") if getattr(args, "codes", None) is not None else None
            limit = getattr(args, "limit", None)
            if args.type == "all" and limit is None:
                limit = 5
            res_d = syncer.sync_dividends(codes=codes, limit=limit)
            issue = dividend_error(res_d)
            if issue == "NO_DIVIDEND_TARGETS":
                raise ValueError("沒有可用的追蹤清單。請指定 --codes，例如 2330,6488。")
            if issue == "PROJECTION_WRITE_FAILED":
                raise RuntimeError(f"{issue} · 股利或殖利率檔案未更新，請核對後重試。")
            if issue:
                failed = ", ".join(res_d.get("failed_codes", [])[:10])
                raise RuntimeError(f"{issue} · {res_d['processed']}/{res_d['attempted']} 檔已查詢，"
                                   f"{res_d['errors']} 檔未通過核對。{failed}")
            print(f"  [OK] 核對 {res_d['processed']} 檔 · 完整年度現金股利入庫 {res_d['total_updated']} 檔"
                  f" · 年均價殖利率 {res_d['yield_updated']} 檔")
        except Exception as e:
            _fail(f"  [失敗] 現金股利同步失敗: {e}")
    elapsed = time.time() - t0
    print("-" * 65)
    if _sync_failures:
        print(f"[部分失敗] 全流程結束但有 {len(_sync_failures)} 個步驟未完成"
              f" (總耗時: {elapsed:.2f} 秒)，詳見上方 [失敗]/[中斷] 項目:")
        for _m in _sync_failures:
            print(f"  - {_m.strip()}")
    else:
        print(f"[完成] 全流程完成！總耗時: {elapsed:.2f} 秒 (公開資料)")
    print("=" * 65)
    if _sync_failures:
        raise SystemExit(1)


def cmd_event(args):
    print("=" * 75)
    print("  [信號] [事件驅動] PEAD Q5 ∩ 法人 Q5 雙強共振即時推進流水線")
    print("=" * 75)
    try:
        from core.market_data_sync import MarketDataSync
        MarketDataSync().auto_sync_if_needed()
    except Exception as e:
        print(f"[注意] 資料預同步略過: {e}")

    from core.regime_sizing_engine import RegimeSizingEngine
    from core.event_pipeline import EventDrivenPipeline
    from core.tick_mesh import get_tick_size

    regime_engine = RegimeSizingEngine()
    regime = regime_engine.detect_regime()
    print(f"\n【大盤體制檢定 (TWII Regime)】: {regime.as_of_date}")
    if regime.twii_close is None:
        print("  • 大盤資料不足，無法計算進場部位")
    else:
        print(f"  • 加權收盤: {regime.twii_close:,.0f} | 20MA: {regime.twii_ma20:,.0f} | 60MA: {regime.twii_ma60:,.0f}")
    print(f"  • 體制狀態: {regime.regime_name} (風險乘數: {regime.risk_multiplier}x)")
    print(f"  • 體制說明: {regime.rationale}")
    if regime.is_circuit_breaker:
        print("  [警報] [全域熔斷警報] 目前大盤處於崩跌熔斷體制，嚴禁開立任何新多單！")

    pipeline = EventDrivenPipeline()
    period = args.period or _default_event_period()
    candidates = pipeline.get_dual_intersection_candidates(period)
    print(f"\n【雙強交集候選池 ({period})】: 篩選出 {len(candidates)} 檔極端 Q5 標的")
    if not candidates:
        print("  無符合雙強共振標的。")
        return

    equity = args.equity or 1000000.0
    top_n = args.top or 5
    print(f"  帳戶規模設定: {equity:,.0f} TWD | 產出前 {top_n} 檔精確決策卡\n")

    for rank, cand in enumerate(candidates[:top_n], 1):
        card = pipeline.generate_signal_card(cand)
        if not card:
            continue
        pos = regime_engine.calculate_position_size(
            symbol=card.symbol,
            account_equity=equity,
            entry_price=card.entry_limit_price,
            stop_loss_price=card.stop_loss_price,
            base_risk_pct=1.0
        )
        name_display = f"{card.symbol} {card.name}" if card.name else card.symbol
        print(f"┌─── [評等] #{rank} {name_display} ────────────────────────────────────────────────────────┐")
        print(f"│ 營收 YoY: +{card.revenue_yoy:>6.2f}% (Q5) | 法人集中: +{card.inst_ratio:>6.2f}% (Q5) | 現價: ${card.current_price:.2f} │")
        print(f"├────────────────────────────────────────────────────────────────────────────┤")
        print(f"│ 掛單策略 (Tick對齊):                                                       │")
        print(f"│   • 限價進場點: ${card.entry_limit_price:.2f} (跳動單位: {get_tick_size(card.entry_limit_price):.2f} 元)                     │")
        print(f"│   • 結構止損點: ${card.stop_loss_price:.2f} (向下取整 floor_to_tick)                   │")
        print(f"│   • 目標停利點: ${card.target_price:.2f} (盈虧比: {card.risk_reward_ratio:.2f}R)                               │")
        print(f"│ 風控定倉 (Regime Adaptive):                                                │")
        print(f"│   • 有效風險預算: {pos.effective_risk_pct:.2f}% (上限 {pos.max_loss_twd:,.0f} TWD)                            │")
        print(f"│   • 建議買進口數: {pos.recommended_shares:,} 股 ({pos.recommended_lots} 張 + {pos.odd_shares} 股零股)                         │")
        print(f"│   • 佔用資金總額: {pos.total_capital_twd:,.0f} TWD (資金佔比 {pos.capital_allocation_pct:.1f}%)                       │")
        print(f"│ 微觀共識防禦:                                                              │")
        print(f"│   • {card.fortress_desc:<66} │")
        if card.dividend_ex_date_nearby:
            print(f"│   • 近期除息提示: {card.dividend_ex_date_nearby:<54} │")
        print(f"└────────────────────────────────────────────────────────────────────────────┘\n")


def cmd_validate(args):
    if getattr(args, "forward", False):
        print("=" * 65)
        print("  [統計] [前向驗證] 加密貨幣實盤逐根前向結算報告 (Forward Validation)")
        print("=" * 65)
        cmd = [sys.executable, os.path.join(PWD, "pipelines", "forward_validate.py")]
        print(run_sub(cmd))
    elif getattr(args, "stock", False):
        print("=" * 65)
        print("  [成長] [信號日誌] 台股推薦信號週度回踩與反彈統計 (Signal Log)")
        print("=" * 65)
        try:
            import signal_log
            st = signal_log.weekly_stats()
            print(f"  • 近一週推薦標的: {st.get('n', 0)} 檔 (統計起始: {st.get('since')})")
            print(f"  • 觸及進場買區: {st.get('touched', 0)} 檔 (觸發率: {st.get('touch_rate', 0)}%)")
            print(f"  • 進場後反彈達標: {st.get('bounced', 0)} 檔 (反彈勝率: {st.get('bounce_rate', 0)}%)")
            print(f"  • 跌破防線止損: {st.get('stopped', 0)} 檔 (止損率: {st.get('stop_rate', 0)}%)")
            # avg_rr / avg_ret 在無已出場樣本時為 None，直接用 :+.2f 格式化會拋
            # TypeError 讓整份報告中斷，這裡改為顯式呈現「樣本不足」。
            _rr = st.get("avg_rr")
            _ret = st.get("avg_ret")
            if _rr is None or _ret is None:
                print("  • 平均盈虧比 (RR) / 平均回報: 無已出場樣本 (暫不計算)")
            else:
                print(f"  • 平均盈虧比 (RR): {_rr} : 1 ｜ 平均回報: {_ret:+.2f}%")
        except Exception as e:
            print(f"  [注意] 台股日誌讀取失敗: {e}")
        print("=" * 65)
    else:
        print("=" * 65)
        print("  [測試] [驗證套件] Walk-Forward (走步最佳化) 與 樣本外 (OOS) 複驗")
        print("=" * 65)
        cmd = [sys.executable, os.path.join(PWD, "pipelines", "wfo_validate.py")]
        print(run_sub(cmd))


def cmd_plot(args):
    code = getattr(args, "code", "") or getattr(args, "code_opt", "")
    if not code:
        print("[注意] 請指定股票代碼 (例: python main.py plot 2330 或 --code 2330)")
        return
    days = args.days or 90
    print("=" * 65)
    print(f"  [繪圖] [機構級量化交易圖] 正在渲染 {code} 全維度交易圖表 (K線 + SMC/FVG + 形態 + 交易計畫)...")
    print("=" * 65)
    try:
        from core.chart_engine import plot_stock
        out_path = plot_stock(code, days=days)
        if out_path:
            print(f"[通過] 交易圖表已產出: {out_path}")
        else:
            print(f"[失敗] 交易圖表產出失敗: {code}")
    except Exception as e:
        print(f"[失敗] 繪圖失敗: {e}")

def cmd_inspect(args):
    """一鍵全鏈路深度診斷 (月營收與估值 -> 分點主力籌碼 -> 形態測幅 -> 2K量化圖與互動HTML)"""
    code = getattr(args, "code", "") or getattr(args, "code_opt", "")
    if not code:
        print("請指定股票代碼，例如 quantos inspect 2330", file=sys.stderr)
        raise SystemExit(2)

    clean_code = code.upper().replace(".TWO", "").replace(".TW", "").strip()
    print("=" * 72)
    print(f"  [全鏈路深度診斷] {clean_code} 一鍵綜合分析 (基本面 ∩ 籌碼面 ∩ 結構學 ∩ 2K圖表)")
    print("=" * 72)

    # 1. 執行核心統一決策卡分析 (內部自動啟動大一統形態、籌碼、SMC與風控)
    args.plot = True
    cmd_analyze(args)

    # 2. 補充產業鏈與供應鏈地位
    try:
        from core.sector_engine import SectorEngine
        sec_eng = SectorEngine()
        prof = sec_eng.get_stock_profile(clean_code)
        if prof and prof.get("sector_name"):
            print("-" * 72)
            print(f"【所屬產業與供應鏈生態鏈】")
            print(f"  • 產業名稱: 【{prof['sector_name']}】({prof.get('category','')})")
            if prof.get("tier") or prof.get("node_detail"):
                print("  • " + " ｜ ".join(s for s in (prof.get("tier"), prof.get("node_detail")) if s))
            tags_str = " ".join([f"[{t}]" for t in prof.get("thematic_tags", [])])
            if tags_str:
                print(f"  • 核心題材標籤: {tags_str}")
            # 假拉積檢查
            sq = sec_eng.detect_index_squeeze_divergence()
            if sq.get("is_squeeze"):
                print(f"  • 宏觀防禦警報: {sq['warning_msg']}")
    except Exception:
        pass

    print("=" * 72)
    print(f"[完成] {clean_code} 全維度一鍵檢驗完畢！2K PNG 與 HTML 圖表已產出至 reports/charts/")
    print("=" * 72)

def cmd_ui(args):
    """啟動全資產視覺化總控台與 FastAPI 服務 (Cockpit & API Server, 吸收原 run.py)"""
    host = getattr(args, "host", "127.0.0.1")
    port = getattr(args, "port", 8000)

    # ── fail-closed 綁定檢查 (2026-10-03) ────────────────────────────
    # 這是整套 API 認證機制裡**唯一真正擋住事情**的地方。中間件只是在守一個
    # 已經對外開放的服務，而警告對急著看盤的人不起作用。
    # 非 loopback 綁定卻沒有 token -> 拒絕啟動，並印出具體修復指令。
    try:
        from api.auth import TOKEN_ENV, assert_bind_is_safe, describe_auth_state
        assert_bind_is_safe(host, port)
        _auth_state = describe_auth_state(host)
    except ImportError as e:
        print(f"[FATAL] 無法載入 api.auth 模組，無法驗證綁定安全性: {e}", file=sys.stderr)
        sys.exit(2)
    except Exception as e:
        print(f"[FATAL] {e}", file=sys.stderr)
        sys.exit(2)

    # ── 產品就緒狀態 (把「用位元組碼跑」擺在使用者每天會看到的介面上) ──
    try:
        from core.product_readiness import (
            assert_operational, check_product_readiness, format_readiness_banner)
        assert_operational()
        _report = check_product_readiness()
        if not _report["ready"]:
            print(format_readiness_banner(_report))
    except Exception as e:
        print(f"[WARN] 無法取得產品就緒狀態: {e}", file=sys.stderr)

    print("\n" + "=" * 65)
    print("  [*] 正在啟動 Nexus QuantOS 全資產大師視覺化總控台")
    print(f"  [*] 台股決策控制台   : http://{host}:{port}/")
    print(f"  [*] 四象限彭博終端   : http://{host}:{port}/terminal")
    print(f"  [*] 系統健康診斷介面 : http://{host}:{port}/api/health")
    if _auth_state["configured"]:
        print(f"  [*] API 認證         : 已啟用 (需 X-API-Token 或 Bearer)")
    else:
        print(f"  [*] API 認證         : 未設定 {TOKEN_ENV}，僅限本機存取")
    print("=" * 65 + "\n")
    if getattr(args, "dry_run", False):
        print("[通過] 乾跑測試成功: FastAPI 服務與路由正常就緒")
        return
    import uvicorn
    uvicorn.run("app:app", host=host, port=port, reload=False)


def cmd_health(args):
    """全系統多資產資料庫、快取與模組保鮮度健康自檢 (吸收原 run.py)"""
    print("\n" + "=" * 65)
    print("  [健康診斷] Nexus QuantOS 全系統多資產資料庫與狀態自檢")
    print("=" * 65)
    try:
        from api.data_bridge import get_system_health
        health = get_system_health()
        for k, v in health.items():
            if isinstance(v, dict):
                print(f"  • {k}:")
                for sub_k, sub_v in v.items():
                    print(f"      ↳ {sub_k}: {sub_v}")
            else:
                print(f"  • {k}: {v}")
    except Exception as e:
        print(f"  [!] 健康診斷讀取異常: {e}")
    print("=" * 65)


def cmd_readiness(args):
    """產品就緒狀態自檢 (2026-10-03 新增)

    回答一個一直沒有答案的問題: 「我現在跑出來的決策，可不可信？」

    系統的決策引擎實際跑在 133KB 的位元組碼上 (`core/unified_engine.pyc`)。
    （2026-10-03 更新：`core/unified_engine.py` 已還原為 126,409 bytes 且與該 pyc
    位元組碼等價，不再是 0-byte 佔位檔；但 fallback finder 仍讓 .pyc 優先載入，
    所以「跑的是不可稽核的資產」這件事沒變，只是原因不同了。）
    這件事過去只存在於
    `core/product_readiness.py` 裡，而那個函式從未被任何 CLI 指令呼叫過 ——
    於是它等於不存在。使用者沒有任何管道得知自己依賴的是不可稽核的資產。

    本指令把三層狀態直接攤在畫面上:
      operational  系統現在能不能跑出決策
      ready        是否達到可上線的工程標準 (目前為 False)
      paper_only   永遠 True，本系統尚未對接實盤下單
    """
    import json as _json
    from core.product_readiness import check_product_readiness, format_readiness_banner
    from core.runtime_guard import format_runtime_report

    report = check_product_readiness()

    if getattr(args, "json", False):
        print(_json.dumps(report, ensure_ascii=False, indent=2))
        return

    print()
    print(format_readiness_banner(report, quiet_if_clean=False))
    print(format_runtime_report(report.get("runtime")))
    print()

    rt = report["runtime"]
    if rt["bytecode_dependent_modules"]:
        print("  位元組碼依賴模組 (必須在 CPython "
              f"{rt['required']} 下執行):")
        for m in rt["bytecode_dependent_modules"]:
            print(f"     - core.{m}")
        print()

    if not report["ready"]:
        print("  修復方向:")
        print("     1. 確認使用 CPython " + rt["required"] + " (pyc 的 bytecode 版本是綁定的)")
        print("     2. 決策引擎原始碼重建進度見 tools/recovered_candidates/README.md")
        print("     3. 注意: 重建原始碼本身不等於行為等價 —— core/__init__.py 的")
        print("        _attach_staged_entry() 會猴補 analyze()，需一併納入驗證")
        print()

    sys.exit(0 if report["operational"] else 2)


def cmd_test(args):
    """執行全系統自動化回歸與契約測試套件"""
    print("\n" + "=" * 65)
    print("  [自動化測試] 執行核心量化與契約測試套件 (pytest)")
    print("=" * 65)
    target = getattr(args, "target", "") or "tests/test_core_invariants.py"
    cmd = [sys.executable, "-m", "pytest", target]
    if getattr(args, "verbose", False):
        cmd.append("-v")
    res = subprocess.run(cmd, cwd=PWD)
    if res.returncode != 0:
        sys.exit(res.returncode)


def cmd_workflow(args):
    """台股工作流 (一鍵掃描 / 指定自選清單 / 單檔全鏈路深度分析, 吸收原 workflow.py)"""
    code = getattr(args, "code", "") or getattr(args, "code_opt", "")
    codes = getattr(args, "codes", "")
    if code:
        args.code = code
        args.code_opt = code
        args.plot = bool(getattr(args, "chart", False) or getattr(args, "plot", False))
        for _attr, _default in (("notify", False), ("view", "both")):
            if not hasattr(args, _attr):
                setattr(args, _attr, _default)
        cmd_analyze(args)
    elif codes:
        args.codes = codes
        args.mode = "legacy"
        for _attr, _default in (("top", 5), ("force", False), ("export", ""), ("view", "both")):
            if not hasattr(args, _attr):
                setattr(args, _attr, _default)
        cmd_scan(args)
    else:
        cmd_scan(args)


def cmd_macro(args):
    """Show a dated, auditable cross-market report. Missing quotes cannot create a signal."""
    import json
    from core.macro_cross_asset import MacroCrossAssetEngine

    refresh = getattr(args, "refresh", False)
    result = MacroCrossAssetEngine().analyze(force_refresh=refresh, local_only=getattr(args, "offline", False))
    path = getattr(args, "html", None)
    if path is not None:
        from tools.build_gap_report import export
        try:
            if result.source in ("CACHE_AFTER_ERROR", "UNSAVED") or refresh and result.status != "OK":
                raise ValueError("INCOMPLETE_REFRESH")
            export(result.gap_audit, path)
        except (OSError, ValueError) as exc:
            if getattr(args, "json", False):
                print(json.dumps({"status": "EXPORT_FAILED", "error": str(exc)}))
            else:
                print(f"無法匯出開盤缺口報告。{exc}", file=sys.stderr)
                print("需要完整的 60 次驗證紀錄及可寫入的 .html 檔案。既有檔案必須是同類報告。", file=sys.stderr)
            raise SystemExit(1) from exc
    if getattr(args, "json", False):
        print(json.dumps(result.to_dict(), allow_nan=False, ensure_ascii=False, indent=2))
    else:
        print(f"跨市場收盤回顧 · {result.source} · {result.timestamp or '無匯入時間'}")
        if result.quotes:
            print("標的           收盤日        前次收盤日       收盤值         變動")
            for key, row in result.quotes.items():
                print(f"{key:<12} {row['date']}    {row['prev_date']}    "
                      f"{row['close']:>11,.4f}    {row['change_pct']:>+7.2f}%  {row['name']}")
        if result.missing:
            print("缺少可核對的報價 · " + "、".join(result.missing))
        print(f"風險觀察 · {result.risk_date or '—'} · {result.risk_regime}")
        print(f"台積電 2330 · {result.tw_date or '—'} · {_observation(result.tw_2330_price, ',.2f', ' 元')}")
        if result.adr_equivalent_twd is not None:
            print(f"TSM 換算 · {result.adr_date} · 每股 {result.adr_equivalent_twd:,.2f} 元"
                  f" · 同日溢價 {_observation(result.adr_premium_pct, '+.2f', '%')}")
        for note in result.commentary:
            print(note)
        audit = result.gap_audit
        print(f"\n台股開盤缺口檢驗 · {audit['status']}")
        if audit["holdouts"]:
            print(f"{audit['first_open']} 至 {audit['last_open']} · 逐日驗證 {audit['holdouts']} 筆"
                  f" · 每次用當時已知的 {audit['training']} 筆估計")
            print(f"平均絕對誤差 · 模型 {audit['mae_bps']:.2f} 基點 · 沿用昨收 {audit['unchanged_mae_bps']:.2f} 基點")
            print(f"模型誤差較小 {audit['better_count']} 次 · 最大誤差 {audit['worst_error_bps']:.2f} 基點"
                  f" · 發生於 {audit['worst_open']}")
        if result.twse_gap_point_est is not None:
            low, high = result.twse_gap_range
            print(f"研究情境 · {audit['feature_date']} 指數收盤 {audit['index_close']:,.2f} 點"
                  f" · {audit['target_date']} 開盤變動估計 {result.twse_gap_point_est:+,.1f} 點")
            print(f"按歷史絕對誤差第 80 百分位上下偏移 · {low:+,.1f} 到 {high:+,.1f} 點。未來涵蓋率未知。")
        elif audit["status"] in ("MISSING_EXCHANGE_INDEX", "INSUFFICIENT_HISTORY"):
            print("需要完整的加權指數開盤與收盤紀錄。請執行 quantos sync --type index。")
        elif not result.quotes:
            print("目前沒有可用的跨市場日線。連線後可執行 quantos macro --refresh。")
        else:
            print("本次不提供開盤點數估計。")
        if path is not None:
            print(f"已匯出開盤缺口檢驗 · {path}")
    if (result.status == "DATA_UNAVAILABLE"
            or result.source in ("CACHE_AFTER_ERROR", "UNSAVED")
            or refresh and result.status != "OK"):
        raise SystemExit(1)


def cmd_consensus(args):
    """Compare reported revenue with the estimate formed from earlier months."""
    from core.analyst_consensus_engine import get_consensus_card

    print("[SURP] 月營收模型預期差  |  未接入分析師研報")
    code = getattr(args, "code", "") or getattr(args, "code_opt", "")
    if code:
        card = get_consensus_card(code)
        print(f"{card['symbol']} {card.get('name', '')}  |  營收期別 {card['period'] or '—'}")
        print(f"公告營收  {card['actual_revenue_display']}  |  年增 {_observation(card['yoy_reported'], '+.2f', '%')}")
        print(f"模型預期  {card['expected_revenue_display']}  |  預期差 {_observation(card['surprise_pct'], '+.2f', '%')}")
        print(f"基準估值  {_observation(card['target_median'])}  |  範圍 {_observation(card['target_low'])} ~ {_observation(card['target_high'])}")
        print(f"收盤價  {_observation(card['current_price'])}  |  估值差距 {_observation(card['upside_pct'], '+.2f', '%')}")
        print(f"前瞻 EPS  {_observation(card['expected_eps_fy'])}")
        print(card["comment"])
        return
    print("代碼    名稱           公告營收         模型預期       預期差     基準估值")
    for sym in ["2330", "2454", "2317", "2382", "3231", "3490", "2603", "3037", "2308", "2345"]:
        card = get_consensus_card(sym)
        print(
            f"{sym:<6} {card.get('name', ''):<8} {card['actual_revenue_display']:>15} "
            f"{card['expected_revenue_display']:>15} {_observation(card['surprise_pct'], '+.2f', '%'):>10} "
            f"{_observation(card['target_median']):>10}"
        )


def cmd_attribution(args):
    """Use one identified source. Never join forecast returns into an account balance."""
    import csv
    from pathlib import Path
    import tempfile

    from core.portfolio_attribution import PortfolioAttributionEngine, describe, from_sector_file

    try:
        if args.source == "demo":
            # Initialize paths in a fresh offline process before importing any engine.
            with tempfile.TemporaryDirectory(prefix="quantos-attribution-") as directory:
                session = Path(directory) / "replay"
                subprocess.run(
                    [sys.executable, "-c",
                     "from pathlib import Path; import sys; "
                     "from scripts.demo_runtime import offline_only; offline_only(); "
                     "from scripts.seed_demo_snapshot import _prepare; _prepare(Path(sys.argv[1]), False)",
                     str(session)],
                    cwd=directory, env={**os.environ, "PYTHONPATH": PWD, "PYTHONDONTWRITEBYTECODE": "1"},
                    stdout=sys.stderr, check=True,
                )
                data = PortfolioAttributionEngine(replay_path=session / "strategy.db").run_attribution()
        elif args.sectors is not None:
            data = from_sector_file(args.sectors)
        else:
            data = PortfolioAttributionEngine(args.ledger).run_attribution()
    except (OSError, ValueError, csv.Error, subprocess.CalledProcessError, ArithmeticError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier() else "ATTRIBUTION_INPUT_UNAVAILABLE"
        data = {"status": "DATA_UNAVAILABLE", "available": False, "reason": reason}
    print(json.dumps(data, ensure_ascii=False, allow_nan=False) if args.json else describe(data))
    if data["status"] != "success":
        raise SystemExit(1)


def cmd_dashboard(args):
    """啟動全景市場決策總覽 (dashboard.py)"""
    print("=" * 65)
    print("  [啟動] [決策總覽] 全景市場決策總覽 (台股 + 宏觀避險 + 歷史存證)")
    print("=" * 65)
    cmd = [sys.executable, os.path.join(PWD, "pipelines", "dashboard.py")]
    if getattr(args, "top", None):
        cmd.extend(["--top", str(args.top)])
    if getattr(args, "codes", ""):
        cmd.extend(["--codes", args.codes])
    if getattr(args, "force", False):
        cmd.append("--force")
    if getattr(args, "no_paper", False):
        cmd.append("--no-paper")
    _run_scan_command(cmd, 1200)


def _run_scan_command(cmd, timeout):
    try:
        child = subprocess.run(cmd, timeout=timeout)
    except subprocess.TimeoutExpired:
        print("掃描逾時，未完成。", file=sys.stderr)
        raise SystemExit(124)
    if child.returncode:
        raise SystemExit(child.returncode)


def cmd_watch(args):
    """啟動台股盤中微觀守護巡檢器 (09:00~13:30 即時微觀狀態監控)"""
    from intraday_watchdog import IntradayWatchdog
    codes_arg = getattr(args, "codes", "") or getattr(args, "code_opt", "") or getattr(args, "code_pos", "")
    codes_list = [c.strip() for c in codes_arg.split(",") if c.strip()] if codes_arg else None
    watchdog = IntradayWatchdog(codes=codes_list, mock=getattr(args, "mock", False))

    if not getattr(args, "loop", False):
        results = watchdog.run_cycle(mock_scenario=getattr(args, "scenario", None))
        watchdog.print_dashboard(results)
        if getattr(args, "notify", False):
            alerts = [r for r in results if r.get("is_alert")]
            if alerts:
                try:
                    import crypto_futures as cf
                    lines = ["[盤中微觀守護警報]"]
                    for a in alerts:
                        lines.append(f"• {a['code']} {a['name']} ({a['price']:.1f}): {a['state_label']}")
                        lines.append(f"  -> {a['action_guide']}")
                    cf.push_summary("\n".join(lines))
                except Exception:
                    pass
    else:
        interval = getattr(args, "interval", 30)
        print(f"[啟動] 盤中微觀守護巡檢器啟動中... 每 {interval} 秒輪詢一次 (按 Ctrl+C 結束)")
        # 2026-09-29 修復(debug-deep8): 與 intraday_watchdog 同構缺陷 — --loop 忽略 --notify
        #   (常駐永不推送) + 非鍵盤例外直接殺死守護進程。改: 有警報就推送 + 單輪例外續跑。
        from intraday_watchdog import _push_watchdog_alerts
        while True:
            try:
                results = watchdog.run_cycle(mock_scenario=getattr(args, "scenario", None))
                watchdog.print_dashboard(results)
                if getattr(args, "notify", False):
                    alerts = [r for r in results if r.get("is_alert")]
                    if alerts:
                        _push_watchdog_alerts(alerts)
            except KeyboardInterrupt:
                print("\n[停止] 盤中微觀守護巡檢器已停止。")
                return
            except Exception as e:
                import traceback as _tb
                print("[警告] 巡檢輪例外(將於下輪重試): " + str(e) + " " + _tb.format_exc()[-500:])
            time.sleep(interval)


def _default_event_period():
    """動態預設: 最近已結束的申報月份 (當前月往前推一月, 格式 YYYY-MM). 避免硬編碼過期周期."""
    import datetime as _dt
    _last = _dt.date.today().replace(day=1) - _dt.timedelta(days=1)
    return _last.strftime("%Y-%m")


def cmd_calibrate_valuation(args):
    """離線校準刷新: 依 tracker 已結算帳本計算各估值方法實證偏差，產出建議 METHOD_CALIB 更新報告"""
    from core.valuation_calibration import compute_method_calibration, apply_calibration_report, REPORT_PATH
    min_samples = getattr(args, "min_samples", 30)
    out = getattr(args, "output", "") or REPORT_PATH
    print("=" * 78)
    print("  [估值校準] 離線校準自動刷新 (Offline Calibration Refresh)")
    print(f"  資料來源: data/valuation_ledger.json (已結算樣本) ｜ 最小樣本門檻: {min_samples}")
    print("=" * 78)
    report = compute_method_calibration(min_samples=min_samples, output_path=out)
    methods = report.get("methods", {})
    print(f"  • 已結算帳本記錄: {report.get('total_settled_records', 0)} 筆 ｜ 用於校準: {report.get('total_samples', 0)} 筆")
    print("-" * 78)
    print(f"{'方法':<22}{'樣本數':>6}  {'窗口':<5}  {'實證偏差':>9}  {'現有校準':>9}  {'建議校準':>9}  狀態")
    print("-" * 78)
    for name, m in sorted(methods.items(), key=lambda kv: (kv[1].get("status") != "ok", kv[0])):
        emp = f"{m['empirical_bias']:+.4f}" if m["empirical_bias"] is not None else "   N/A"
        sug = f"{m['suggested_calibration']:+.4f}" if m["suggested_calibration"] is not None else "   N/A"
        win = m["window"] or "-"
        print(f"{name:<22}{m['sample_count']:>6}  {win:<5}  {emp:>9}  {m['existing_calibration']:+.4f}  {sug:>9}  {m['status']}")
    print("-" * 78)
    print(f"  報告已輸出: {out}")
    print("  [提醒] 報告僅供人工審閱；欲套用請加 --apply (套用前會先備份原 METHOD_CALIB 至報告內)")
    if getattr(args, "apply", False):
        print("=" * 78)
        print("  [估值校準] 套用報告建議回寫 valuation.py 的 METHOD_CALIB ...")
        res = apply_calibration_report(out)
        for a in res.get("applied", []):
            print(f"  • 套用 {a['method']}: {a['from']:+.4f} -> {a['to']:+.4f}")
        for s in res.get("skipped", []):
            print(f"  • 跳過 {s['method']} ({s['reason']})")
        print(f"  • 原 METHOD_CALIB 已備份至報告内 last_apply.backup_method_calib")
        print(f"  • valuation.py 原始碼改寫: {'成功' if res.get('source_rewritten') else '失敗(僅執行期生效)'}")


def cmd_refresh_macro(args):
    """半自動更新宏觀參數:
    1. PE 水位: 經 core.market_pe_calculator 重算並寫入 data/market_pe.json，
       再顯示其對 pe_mult 的實際影響
    2. rf/ERP: 可經 --rf/--erp 寫入 data/macro_overrides.json (環境變數仍最優先)
    印出變更前後與各自來源，絕不硬給假值。

    歷史: 2026-10-04 之前本指令不做 PE 重算 —— 當時 core.market_pe_calculator
    是 0-byte 空殼且無可驗證位元組碼。該模組已重建（詳見其檔頭的還原說明），
    故自動重算恢復。`--skip-pe` 可退回「只讀不寫」以人工檢視。"""
    from core import macro_params
    from core.macro_params import OVERRIDES_FILE as _OVR_FILE, PE_STATE_FILE as _PE_FILE
    import json as _json

    print("=" * 78)
    print("  [宏觀參數] 半自動刷新 (refresh-macro)")
    print("=" * 78)

    before = macro_params.get_macro_params()

    # ── 1. 全市場 PE 水位 (重算並落盤) ──
    _skip_pe = bool(getattr(args, 'skip_pe', False))
    print(f"  • 步驟 1/2: {'略過重算，讀取' if _skip_pe else '重算並寫入'} 全市場中位數 PE ({_PE_FILE})")
    if _skip_pe:
        print("    → --skip-pe: 不重算、不覆寫，僅檢視既有落盤值")
    else:
        # require_attr 而非直接 import: 模組若再次淪為空殼，這裡會拋出帶修復指引的
        # ImportError，而不是讓呼叫端在取屬性時才炸。見 core/source_health.py。
        from core.source_health import require_attr
        try:
            _out = require_attr("core.market_pe_calculator", "run_refresh")()
            _res = _out['result']
            _ps = _res['price_sources']
            print(f"    → 樣本 {_res['sample_count']} 檔 (主源 tw_cache {_ps['tw_cache']} + 精選池補 {_ps['universe_supplement']})")
            if _out['saved']:
                print(f"    → 中位數 PE = {_res['pe_median']}，已寫入 {_PE_FILE}")
            else:
                print(f"    → [{_res['status']}] 樣本不足，未覆寫既有水位 "
                      f"(macro_params 將回退錨點 {macro_params.MARKET_PE_ANCHOR})；不硬給假值")
        except ImportError as e:
            print(f"    [WARN] core.market_pe_calculator 不可用，本次跳過重算: {e}")

    _pe_state = None
    if os.path.exists(_PE_FILE):
        try:
            with open(_PE_FILE, 'r', encoding='utf-8') as f:
                _pe_state = _json.load(f)
        except Exception as e:
            print(f"    [WARN] 無法讀取 {_PE_FILE}: {e}")
    if _pe_state and _pe_state.get('pe_median'):
        ps = _pe_state.get('price_sources') or {}
        print(f"    → 生效中: 樣本 {_pe_state.get('sample_count')} 檔 (主源 {ps.get('tw_cache', 0)} + 精選池補 {ps.get('universe_supplement', 0)}) "
              f"| 中位數 PE = {_pe_state['pe_median']} | 產出時間 {_pe_state.get('saved_at', '?')}")
        if ps.get('universe_supplement', 0) > 0:
            print("    [!] 樣本含 universe.json 精選池快照價格 (可能為較舊收盤)，僅作補充、不改變主源新鮮度")
    else:
        print(f"    → [{os.path.basename(_PE_FILE)}] 不存在或無 pe_median，維持錨點 {macro_params.MARKET_PE_ANCHOR}，不硬給假值")

    # ── 2. rf / ERP (半自動: 僅當 --rf/--erp 明確給定才寫入；範圍防呆校驗) ──
    rf_new = getattr(args, "rf", None)
    erp_new = getattr(args, "erp", None)

    # 防呆: 拒絕超出合理範圍的輸入（rf 0~10%、erp 0~20%），避免誤輸小數/百分數造成錨點失真
    def _sanitize_rate(val, lo, hi, label):
        try:
            v = float(val)
        except (TypeError, ValueError):
            print(f"    [X] {label} 輸入無效 ({val!r})，必須為小數（如 0.018 = 1.8%），本次忽略")
            return None
        if not (lo <= v <= hi):
            print(f"    [X] {label} 超出合理範圍 ({v})，應在 {lo*100:.0f}%~{hi*100:.0f}% 之間，本次忽略")
            return None
        return v

    rf_safe = _sanitize_rate(rf_new, 0.0, 0.10, "無風險利率") if rf_new is not None else None
    erp_safe = _sanitize_rate(erp_new, 0.0, 0.20, "股權風險溢價") if erp_new is not None else None
    if rf_safe is None and rf_new is not None:
        rf_new = None
    if erp_safe is None and erp_new is not None:
        erp_new = None

    if rf_new is not None or erp_new is not None:
        payload = {}
        try:
            if os.path.exists(_OVR_FILE):
                with open(_OVR_FILE, 'r', encoding='utf-8') as f:
                    payload = _json.load(f)
        except Exception:
            payload = {}
        if rf_new is not None:
            payload['rf'] = float(rf_new)
        if erp_new is not None:
            payload['erp'] = float(erp_new)
        try:
            os.makedirs(os.path.dirname(_OVR_FILE), exist_ok=True)
            with open(_OVR_FILE, 'w', encoding='utf-8') as f:
                _json.dump(payload, f, ensure_ascii=False, indent=2)
            print(f"  • 步驟 2/2: rf/ERP 覆寫已寫入 {_OVR_FILE}: {payload}")
        except Exception as e:
            print(f"  [WARN] 覆寫寫入失敗: {e}")
    else:
        print(f"  • 步驟 2/2: 未指定 --rf/--erp，rf/ERP 沿用現值 (可透環境變數 MACRO_RF/MACRO_ERP 或 --rf/--erp 更新)")

    # ── 變更前後對照 ──
    after = macro_params.get_macro_params()
    print("-" * 78)
    print(f"{'參數':<16}{'變更前':>12}  {'變更後':>12}")
    print(f"{'無風險利率':<14}{before['rf_pct']:>10.2f}%  {after['rf_pct']:>10.2f}%")
    print(f"{'股權風險溢價':<14}{before['erp_pct']:>10.2f}%  {after['erp_pct']:>10.2f}%")
    print(f"{'市場PE水位':<14}{before['market_pe_current']:>12.2f}  {after['market_pe_current']:>12.2f}")
    print(f"{'PE乘數(clamp)':<14}{before['pe_mult']:>12.4f}  {after['pe_mult']:>12.4f}")
    print("-" * 78)
    print(f"  生效來源: rf={after['rf_source']} | erp={after['erp_source']} | market_pe={after['market_pe_source']}")
    print(f"  生效方式: 本次程序內 get_macro_params() 已動態解析；其他程序需重啟後生效。")


def cmd_lakehouse(args):
    """時序時空列式湖倉調度器 (DuckDB + Parquet Lakehouse)"""
    if getattr(args, "worker", False):
        print("=" * 72)
        print("  [啟動] [湖倉] Tick-to-Lakehouse 即時追加背景 Worker")
        print("=" * 72)
        from core.tick_lakehouse_worker import TickToLakehouseWorker
        from core.streaming_ipc_gateway import StreamingIPCGateway
        from core.tick_lakehouse import TickLakehouseEngine
        gw = StreamingIPCGateway.get_instance()
        engine = TickLakehouseEngine()
        worker = TickToLakehouseWorker(gateway=gw, tick_engine=engine)
        worker.start()
        print(f"  • Worker 已啟動，輪詢寫入目錄: {worker.output_dir}")
        print("  • 正在背景監聽 StreamingIPCGateway 行情串流 (按 Ctrl+C 結束)...")
        try:
            while True:
                time.sleep(2.0)
                stats = worker.get_worker_stats()
                print(f"\r  [Lakehouse Worker 遙測] 累計攝入: {stats['total_ingested']} 筆 | 累計刷出: {stats['total_flushed']} 筆 | 批次: {stats['batches_count']}", end="", flush=True)
        except KeyboardInterrupt:
            print("\n  • 正在安全停止 Worker 並執行最終 Flush...")
            worker.stop()
            print("  • Lakehouse Worker 已安全停止。")
    elif getattr(args, "query", ""):
        code = args.query.replace('.TWO','').replace('.TW','').strip()
        print("=" * 72)
        print(f"  [查詢] [湖倉微結構] {code} 納秒級 ASOF 時序對齊與價差分析")
        print("=" * 72)
        from core.tick_lakehouse import TickLakehouseEngine
        engine = TickLakehouseEngine()
        df = engine.compute_asof_aligned_microstructure(code)
        if df is not None and len(df) > 0:
            print(f"  • 查詢成功: 共有 {len(df)} 筆成交對齊盤口資料")
            print(df.head(10))
        else:
            print(f"  [提示] 標的 {code} 目前無內存盤口快照資料，可使用 `quantos lakehouse --worker` 啟動實時攝入。")
    else:
        from core.lakehouse_manager import LakehouseManager
        mgr = LakehouseManager.get_instance()
        stats = mgr.get_status()
        print("=" * 72)
        print("  [狀態] [時序湖倉] Nexus QuantOS 列式儲存狀態總覽")
        print("=" * 72)
        print(f"  • 引擎核心: DuckDB In-Memory OLAP + Snappy Parquet")
        print(f"  • 湖倉就緒: {'已就緒 (READY)' if stats.get('ready') else '初始化中'}")
        print(f"  • 註冊視圖: {stats.get('views', [])}")
        print(f"  • 日K線歷史筆數: {stats.get('bars_count', 0):,} 筆")
        print(f"  • 三大法人歷史筆數: {stats.get('institutional_count', 0):,} 筆")
        print("=" * 72)


def cmd_oms(args):
    """機構級訂單管理與即時動態防守系統 (OMS & Real-Time Defense)"""
    if getattr(args, "defense", ""):
        code = args.defense.replace('.TWO','').replace('.TW','').strip()
        shares = getattr(args, "shares", None)
        entry_price = getattr(args, "entry_price", None)
        import math
        if shares is None or shares <= 0 or entry_price is None or not math.isfinite(entry_price) or entry_price <= 0:
            print("[FAIL-CLOSED] `quantos oms --defense <CODE>` 必須顯式指定真實持倉參數 `--shares <股數> --entry-price <進場價>`，拒絕套用虛構預設部位。", file=sys.stderr)
            sys.exit(2)
        print("=" * 72)
        from core.position_lifecycle_engine import observed_atr14
        try:
            atr = observed_atr14(code)
        except Exception as exc:
            print(f"{code} 無法取得 ATR(14)，已停止模擬監聽。{exc}", file=sys.stderr)
            sys.exit(2)
        print(f"  [模擬] ATR(14) {atr:.4f}，初始停損與第一目標依進場價 −5% / +5% 試算")
        print(f"  [防守] [波幅棘輪] 啟動標的 {code} 即時微觀盤口與 Chandelier 2.0 防守 ({shares:,} 股 @ {entry_price:.2f})")
        print("=" * 72)
        from core.oms.defense_listener import RealtimeDefenseListener
        from core.oms.router import UnifiedBrokerRouter
        from core.shared_memory_ring_buffer import SharedMemoryRingBuffer
        broker = UnifiedBrokerRouter.get_router(simulation=True)
        shm = SharedMemoryRingBuffer(name="twquant_mbo_ringbuffer", create=False)
        listener = RealtimeDefenseListener(broker_client=broker, shm_buffer=shm)
        listener.register_position(symbol=code, shares=int(shares), entry_price=float(entry_price), atr_14=atr)
        listener.start()
        print(f"  • 標的 {code} 已註冊受動態防守保護，監聽共享記憶體中 (按 Ctrl+C 結束)...")
        try:
            while True:
                time.sleep(2.0)
                tel = listener.get_defense_telemetry()
                print(f"\r  [OMS Defense 遙測] 監聽 Ticks: {tel['total_ticks_inspected']} | 擊發: {tel['total_triggers_fired']} | 平均反應延遲: {tel['avg_reaction_latency_ms']}ms", end="", flush=True)
        except KeyboardInterrupt:
            listener.stop()
            print("\n  • 防守監聽器已停止。")
    else:
        from core.oms.router import UnifiedBrokerRouter
        tw_broker = UnifiedBrokerRouter.get_router(simulation=True)
        crypto_broker = UnifiedBrokerRouter.get_crypto_router(simulation=True)
        tw_summary = tw_broker.get_account_summary()
        crypto_summary = crypto_broker.get_account_summary()
        print("=" * 72)
        print("  [帳戶] [OMS 統一券商路由器] 跨資產持倉與風控總覽")
        print("=" * 72)
        print("【台股現貨帳戶 (TWSE Paper)】")
        print(f"  • 現金餘額: {tw_summary.get('cash_balance_twd', 0):,.2f} TWD")
        print(f"  • 持倉市值: {tw_summary.get('market_value_twd', 0):,.2f} TWD")
        print(f"  • 總權益額: {tw_summary.get('total_equity_twd', 0):,.2f} TWD")
        print(f"  • 實現盈虧: {tw_summary.get('realized_pnl_twd', 0):+,.2f} TWD")
        print(f"  • 現貨持倉檔數: {tw_summary.get('positions_count', 0)} 檔")
        cb = tw_summary.get('circuit_breaker', {})
        print(f"  • 熔斷器狀態: {'熔斷觸發 (TRIPPED)' if cb.get('is_tripped') else '正常運行 (NORMAL)'} (當日回撤: {cb.get('drawdown_pct', 0.0):.2f}%)")
        print("-" * 72)
        print("【加密期貨帳戶 (Crypto USDT Perpetual)】")
        print(f"  • 保證金餘額: {crypto_summary.get('collateral_usdt', 0):,.2f} USDT")
        print(f"  • 實現盈虧額: {crypto_summary.get('realized_pnl_usdt', 0):+,.2f} USDT")
        print(f"  • 開倉合約數: {crypto_summary.get('open_positions_count', 0)} 個")
        print("=" * 72)


def cmd_serve(args):
    """Serve the local research workspace and paper account."""
    import uvicorn
    from api.auth import ApiBindRefused, assert_bind_is_safe
    host = getattr(args, "host", "127.0.0.1")
    port = getattr(args, "port", 8501)
    reload = getattr(args, "reload", False)
    try:
        assert_bind_is_safe(host, port)
    except ApiBindRefused as exc:
        print(f"[SECURITY FAIL-CLOSED] {exc}", file=sys.stderr)
        sys.exit(2)
    from pathlib import Path
    from core.paths import FROZEN_DEMO, STRATEGY_DB_PATH

    # A fresh local workspace needs tables, not seed positions or sample trades.
    # Never migrate an existing file or recreate a missing mounted account here.
    home = Path(os.environ.get("QUANT_HOME") or PWD).resolve()
    default_path = home / "strategy.db"
    if (not FROZEN_DEMO and STRATEGY_DB_PATH == default_path
            and not default_path.is_symlink() and not default_path.exists()):
        from taiwan_strategy.db import init_database
        init_database(default_path)
    offline = FROZEN_DEMO or os.getenv("QUANTOS_OFFLINE") == "1"
    print("=" * 72)
    label = "DEMO · PAPER" if FROZEN_DEMO else ("OFFLINE · PAPER" if offline else "PAPER")
    print(f"  [{label}] [Web 服務] 啟動 FastAPI 戰情室服務於 http://{host}:{port}")
    print("=" * 72)
    if not FROZEN_DEMO:
        print(f"  台股全市場  http://{host}:{port}/market")
    if offline and reload:
        # Spawned reload workers do not inherit Python audit hooks.
        uvicorn.run("scripts.demo_runtime:offline_app", factory=True, host=host, port=port, reload=True)
    else:
        uvicorn.run("app:app", host=host, port=port, reload=reload)


def cmd_friction(args):
    """跨市場法定交易摩擦試算 (TWSE / LSE / US / BINANCE_PERP)"""
    from core.institutional_friction_engine import TaiwanFrictionEngine

    fe = TaiwanFrictionEngine()
    quote = fe.evaluate_market_order_cost(
        market=args.market,
        price=float(args.price),
        shares=float(args.shares),
        is_sell=(str(args.side).strip().upper() == "SELL"),
        is_etf=bool(args.etf),
        is_day_trade=bool(args.day_trade),
        is_futures=bool(args.futures),
        is_maker=bool(args.maker),
    )
    print(json.dumps(quote, indent=2, ensure_ascii=False))


def cmd_crossover(args):
    """One dated 5/20 study with a recorded next open and separate realized P&L."""
    import csv
    from core.technical_replay import describe, study

    try:
        result = study(args.symbol, source=args.source, lookback=args.days, hold=args.hold,
                       signal=args.average + "_cross", capital=args.capital)
    except (ValueError, TypeError, KeyError, OSError, csv.Error, ArithmeticError, RuntimeError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier() else "UNVERIFIED_HISTORY"
        if args.json:
            print(json.dumps({"status": "DATA_UNAVAILABLE", "reason": reason, "closed": []}))
        else:
            print(f"無法核對回測資料（{reason}）。可用 quantos crossover 2603 --source demo 試跑。", file=sys.stderr)
        raise SystemExit(1) from None
    print(json.dumps(result, ensure_ascii=False, allow_nan=False) if args.json else describe(result))


def cmd_macd(args):
    """Read one symbol and produce a historical ledger without using the paper account."""
    import csv
    from core.technical_replay import describe_macd, macd_study

    try:
        result = macd_study(args.symbol, source=args.source, rule=args.rule,
                            capital=args.capital, as_of=args.as_of)
    except (ValueError, TypeError, KeyError, OSError, csv.Error, ArithmeticError, RuntimeError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier() else "UNVERIFIED_HISTORY"
        if args.json:
            print(json.dumps({"status": "DATA_UNAVAILABLE", "reason": reason}))
        else:
            print(f"無法核對 MACD 資料（{reason}）。可用 quantos macd 2603 --source demo 試跑。", file=sys.stderr)
        raise SystemExit(1) from None
    print(json.dumps(result, ensure_ascii=False, allow_nan=False) if args.json else describe_macd(result))


def cmd_hrp(args):
    """階層風險平價 (HRP) 組合配置計算 (Lopez de Prado 2016)"""
    import csv
    import re
    from pathlib import Path

    from core.frozen_prices import DEMO_SPLIT, completed_rows
    from core.hrp_optimizer import HierarchicalRiskParityOptimizer
    from core.portfolio_history import aligned_returns

    symbols = [s.strip().upper() for s in str(args.symbols).split(",")]
    if (len(symbols) < 2 or len(set(symbols)) != len(symbols) or
            not all(re.fullmatch(r"[A-Z0-9^][A-Z0-9.^_-]{0,24}", s) for s in symbols)):
        print("[ERROR] HRP requires at least 2 distinct comma-separated symbols", file=sys.stderr)
        sys.exit(2)

    source = args.source
    if source != "demo":
        from core.paths import PRICE_CACHE_DIR
    if source == "auto":
        # Refuse a partial local panel. Never splice sample history into a
        # user's cached prices just because a symbol has no local file.
        source = "local" if any((PRICE_CACHE_DIR / f"{s}.csv").exists() for s in symbols) else "demo"
    folder = PRICE_CACHE_DIR if source == "local" else Path(PWD) / "examples" / "demo_snapshot" / "price_cache"

    def load_closes(symbol):
        path = folder / f"{symbol}.csv"
        if not path.is_file():
            return None
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.DictReader(stream)
            if not {"date", "close"} <= set(rows.fieldnames or ()):
                raise ValueError(f"Missing date or close column for {symbol}")
            if source == "demo":
                rows = completed_rows(path, list(rows))
            dates, prices = [], []
            for row in rows:
                if source == "demo" and row.get("volume") and float(row["volume"]) == 0:
                    continue
                dates.append(row["date"])
                prices.append(row["close"])
        return dates, prices

    try:
        dates, hist = aligned_returns(
            {s: load_closes(s) for s in symbols}, min_returns=10, window=args.days,
        )
        hrp = HierarchicalRiskParityOptimizer.from_returns(
            symbols=symbols, historical_returns=hist, linkage_method=args.linkage,
        )
        res = hrp.optimize(max_single_weight=args.max_weight)
    except (ValueError, OSError, csv.Error) as exc:
        print(f"[ERROR] HRP ({source}) {exc}", file=sys.stderr)
        sys.exit(2)
    print(json.dumps({
        "source": source,
        "sample_start": dates[0],
        "sample_end": dates[-1],
        "overlapping_bars": len(dates) - 1,
        "split_adjustments": [DEMO_SPLIT] if (
            source == "demo" and DEMO_SPLIT["symbol"] in symbols
            and dates[0] < DEMO_SPLIT["archive_in_new_units_from"]
        ) else [],
        "symbols": res.symbols,
        "ordered_symbols": res.ordered_symbols,
        "weights": dict(zip(res.symbols, res.weights)),
        "cash_weight": res.cash_weight,
        "diversification_ratio": res.diversification_ratio,
        "herfindahl_index": res.herfindahl_index,
        "effective_n": res.effective_n,
    }, indent=2, ensure_ascii=False))


def cmd_oms_audit(args):
    """檢驗 SHA-256 雜湊鏈 OMS 審計日誌完整性"""
    from core.oms.router import UnifiedBrokerRouter

    broker = UnifiedBrokerRouter.get_router(simulation=True)
    summary = broker.get_audit_journal(limit=int(args.limit))
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if not summary.get("chain_valid", False):
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description="量化交易系統中央調度 CLI (Unified Quant Engine)")
    parser.add_argument(
        "--strict", action="store_true",
        help="將產品就緒降級視為致命錯誤 (預設只顯示橫幅警告)")
    subparsers = parser.add_subparsers(dest="command", help="子指令選單")

    # event
    p_event = subparsers.add_parser("event", help="執行高頻事件驅動雙強共振流水線與大盤體制動態定倉")
    p_event.add_argument("--period", type=str, default=_default_event_period(), help="評估營收週期 (例: 2026-07, 預設最近已結束申報月份)")
    p_event.add_argument("--top", type=int, default=5, help="取前 N 檔候選 (預設 5)")
    p_event.add_argument("--equity", type=float, default=1000000.0, help="帳戶資金規模 (TWD, 預設 1,000,000)")


    # scan
    p_scan = subparsers.add_parser("scan", help="執行台股全自動選股流水線 (機構級漏斗 / 舊版管線)")
    p_scan.add_argument("--mode", choices=["funnel", "legacy"], default="funnel", help="選股模式: funnel(機構級四階漏斗, 預設) 或 legacy(舊版五階段流水線)")
    p_scan.add_argument("--top", type=int, default=5, help="取前 N 名標的 (預設 5)")
    p_scan.add_argument("--offline", action="store_true", help="只使用本機資料，按最近收盤日篩選並更新研究清單")
    p_scan.add_argument("--check", action="store_true", help="只核對指定普通股的本機資料，不連網、不更新研究清單")
    p_scan.add_argument("--codes", type=str, help="逗號分隔的股票代號。漏斗模式限四位普通股代號（1 至 8 開頭）")
    p_scan.add_argument("--force", action="store_true", help="強制執行跳過盤後時間檢查")
    p_scan.add_argument("--export", type=str, default="", help="匯出結果至 JSON 檔案路徑")
    p_scan.add_argument("--view", choices=["novice", "pro", "both"], default="both", help="視角模式: novice(大眾簡明速讀), pro(機構專業審計), both(兩者兼備, 預設)")

    # analyze
    p_ana = subparsers.add_parser("analyze", help="產出單檔全資產整合決策卡")
    p_ana.add_argument("code", nargs="?", default="", help="股票代碼 (例: 2330)")
    p_ana.add_argument("--code", type=str, dest="code_opt", help="股票代碼 (例: 2330)")
    p_ana.add_argument("--view", choices=["novice", "pro", "both"], default="both", help="視角模式: novice(大眾簡明速讀), pro(機構專業審計), both(兩者兼備, 預設)")
    p_ana.add_argument("--add-to-dashboard", action="store_true", help="加入決策儀表板自選池")
    p_ana.add_argument("--notify", action="store_true", help="將決策卡推播至 LINE")
    p_ana.add_argument("--plot", action="store_true", help="分析完成後同步產出機構級量化交易圖")

    # plot
    p_plot = subparsers.add_parser("plot", help="渲染產出全維度機構級量化交易圖 (K線 + SMC/FVG + 和諧 + PE河流圖 + 交易計畫)")
    p_plot.add_argument("code", nargs="?", default="", help="股票代碼 (例: 2330, 6907, 6214)")
    p_plot.add_argument("--code", type=str, dest="code_opt", help="股票代碼 (例: 2330)")
    p_plot.add_argument("--days", type=int, default=90, help="顯示K棒天數 (預設 90)")

    # inspect
    p_ins = subparsers.add_parser("inspect", help="一鍵全鏈路深度診斷 (月營收與估值 -> 分點籌碼 -> 形態測幅 -> 2K量化圖)")
    p_ins.add_argument("code", nargs="?", default="", help="股票代碼 (例: 2330)")
    p_ins.add_argument("--code", type=str, dest="code_opt", help="股票代碼 (例: 2330)")
    p_ins.add_argument("--days", type=int, default=90, help="顯示K棒天數 (預設 90)")
    p_ins.add_argument("--notify", action="store_true", help="將診斷結果推播至 LINE")
    p_ins.add_argument("--add-to-dashboard", action="store_true", help="將診斷標的增量加入決策儀表板自選池 (預設不修改掃描候選池)")

    # darkhorse
    p_dh = subparsers.add_parser("darkhorse", help="潛力黑馬挖掘雷達 (低基期/族群掩護/主力吃貨/補漲)")
    p_dh.add_argument("code", nargs="?", type=str, help="股票代碼 (例: 3363, 不填則列出全市場黑馬榜)")
    p_dh.add_argument("--top", "-n", type=int, default=12, help="顯示排行榜數量 (預設 12)")

    # revenue
    p_rev = subparsers.add_parser("revenue", help="高頻月營收雙增動能與 EPS 前瞻鎖定")
    p_rev.add_argument("code", nargs="?", type=str, help="股票代碼 (例: 2330, 不填則列出全市場排行榜)")
    p_rev.add_argument("--top", "-n", type=int, default=15, help="顯示排行榜數量 (預設 15)")

    # sector
    p_sec = subparsers.add_parser("sector", help="產業族群動能排行與深度分析")
    p_sec.add_argument("name", nargs="?", type=str, help="族群名稱或股票代碼 (例: CPO, 散熱, 3035)")
    p_sec.add_argument("--offline", action="store_true", help="只讀本機資料，停用行情更新")
    p_sec.add_argument("--top", "-n", type=int, default=15, help="顯示排行榜數量 (預設 15)")

    # crypto
    p_cry = subparsers.add_parser("crypto", help="執行加密貨幣掃描與 Paper V2 避險")
    p_cry.add_argument("--report", action="store_true", help="輸出 Paper V2 避險累積統計日誌報告")

    # dashboard
    p_dash = subparsers.add_parser("dashboard", help="啟動全景市場決策儀表板")
    p_dash.add_argument("--top", type=int, default=3, help="深度分析前 N 檔")
    p_dash.add_argument("--codes", type=str, help="指定股票代碼 (逗號分隔)")
    p_dash.add_argument("--force", action="store_true", help="強制執行跳過盤後時間檢查")
    p_dash.add_argument("--no-paper", action="store_true", help="只產出研究報告，不預留紙上委託")
    p_book = subparsers.add_parser("paper-ledger", help="台股排程模擬帳戶，獨立於網頁示範")
    account_commands = p_book.add_subparsers(dest="ledger_action", required=True)
    account_commands.add_parser("status", help="只讀帳戶與委託摘要")
    account_commands.add_parser("settle", help="核對已收盤的委託並重建模擬帳戶餘額")
    create = account_commands.add_parser("open", help="在空白帳本指定一次模擬本金")
    create.add_argument("--cash", type=float, required=True, help="新台幣模擬本金")
    # sync
    p_sync = subparsers.add_parser("sync", help="匯入台灣公開市場資料，或單獨取用 TX、TXO、可轉債、TSM 和匯率日線")
    p_sync.add_argument("--type", choices=["all", "calendar", "quote", "market", "statements", "branches", "branch-gaps", "branch-esb", "branch-shares", "branch-archive", "branch-supplement", "history", "screen", "quality", "sectors", "adr", "cb", "options", "txo", "tx", "futures", "index", "chip", "revenue", "margin", "recall", "regulatory", "breadth", "macro", "tdcc", "eps", "dividend", "valuation"], default="all", help="補檔資料類型")
    p_sync.add_argument("--date", type=str, help="指定補檔日期 (YYYY-MM-DD)。breadth 可指定已收盤日，valuation 只接受最近一期。")
    p_sync.add_argument("--codes", type=str, help="指定補檔股票代碼 (逗號分隔)。screen 會下載最近收盤日所需的公開選股資料，quality 另核對季度財報。")
    p_sync.add_argument("--branch-file", help="匯入分點封存 ZIP 或指定日期的 FinMind TaiwanStockTradingDailyReport Parquet")
    p_sync.add_argument("--reuse-reports", action="store_true",
                        help="個股 history 可沿用核對無誤的本機兩市場日報，只補缺少的上櫃交易日。")
    p_sync.add_argument("--months", type=int, help="個股 history 為 1 至 14 個月（預設 3），指數 index 為 1 至 60 個月（預設 14）。月營收 revenue 指定 1 至 24 個月時依申報期限核對兩市場歷史檔。")
    p_sync.add_argument("--limit", type=int, default=None, help="股利補檔上限，statements 財報季數（1–8，預設 8），或 market 全市場收盤日數（1–250，預設 21）")

    # watch
    p_watch = subparsers.add_parser("watch", help="啟動台股盤中微觀五檔與守護巡檢器 (09:00~13:30 即時微觀狀態監控)")
    p_watch.add_argument("code_pos", nargs="?", default="", help="指定守護標的代碼 (可選位置參數，例: 2330)")
    p_watch.add_argument("--codes", type=str, help="指定守護標的代碼 (逗號分隔，未指定則自動載入最新決策卡)")
    p_watch.add_argument("--code", type=str, dest="code_opt", help="指定守護標的代碼 (例: 2330)")
    p_watch.add_argument("--loop", action="store_true", help="常駐循環巡檢模式")
    p_watch.add_argument("--interval", type=int, default=30, help="常駐巡檢輪詢間隔 (秒，預設 30 秒)")
    p_watch.add_argument("--mock", action="store_true", help="啟用非盤中情境模擬測試模式")
    p_watch.add_argument("--scenario", type=str, choices=["clean_pullback", "adverse_selection", "stop_loss", "take_profit", "spoofing_cancel"],
                         help="模擬情境選擇 (clean_pullback=良性量縮回踩, adverse_selection=逆向選擇爆量摜破, spoofing_cancel=盤中抽單出逃)")
    p_watch.add_argument("--notify", action="store_true", help="若觸發熔斷或就位警報，自動發送通知")

    # audit
    p_audit = subparsers.add_parser("audit", help="唯讀檢視歷史決策卡績效與樣本外校準")
    audit_mode = p_audit.add_mutually_exclusive_group()
    audit_mode.add_argument("--preview", action="store_true", help="試算並顯示預計結算的項目，不寫入預測帳本")
    audit_mode.add_argument("--settle", action="store_true", help="先結算並寫入預測帳本，可能存取市場資料")
    p_audit.add_argument("--ledger", help="指定既有的預測帳本 JSON 檔")
    p_audit.add_argument("--json", action="store_true", help="輸出機器可讀的 JSON")

    # risk
    p_risk = subparsers.add_parser("risk", help="以共同收盤日分析指定持倉的波動、回撤與市場曝險")
    p_risk.add_argument("portfolio_pos", nargs="?", default=None, help="等權清單或資金比例，如 2330:0.3,2603:0.3")
    p_risk.add_argument("--portfolio", help="同上，未配置的比例保留為現金")
    p_risk.add_argument("--capital", type=float, default=1_000_000.0, help="試算本金（新台幣，預設 1,000,000）")
    p_risk.add_argument("--source", choices=["local", "demo"], default="local", help="本機價格或獨立的內附歷史資料")
    p_risk.add_argument("--prices-dir", help="自訂本機 CSV 目錄，須含各標的及 TAIEX.csv")
    p_risk.add_argument("--days", type=int, default=60, help="連續共同交易日報酬筆數（20 到 1250）")
    p_risk.add_argument("--as-of", help="指定已結算交易日 YYYY-MM-DD，缺該日收盤就停止")
    p_risk.add_argument("--json", action="store_true", help="輸出評估與每日報酬 JSON")
    p_risk.add_argument("--html", help="匯出單檔、可離線開啟的中英互動報告")

    # validate
    p_val = subparsers.add_parser("validate", help="執行驗證與回測複驗")
    p_val.add_argument("--forward", action="store_true", help="執行加密期貨實盤前向驗證與逐筆結算 (1h K線持有至TP/SL/保本)")
    p_val.add_argument("--stock", action="store_true", help="執行台股信號日誌週度回踩驗證 (統計觸發率/反彈率/止損率)")

    p_calib = subparsers.add_parser("calibrate-valuation", help="離線校準刷新: 依已結算帳本計算各估值方法實證偏差, 產出建議 METHOD_CALIB 更新報告")
    p_calib.add_argument("--min-samples", type=int, default=30, help="各方法最小樣本數門檻 (預設 30)")
    p_calib.add_argument("--apply", action="store_true", help="審閱後套用報告建議回寫 valuation.py 的 METHOD_CALIB (套用前先備份原值至報告內)")
    p_calib.add_argument("--output", type=str, default="", help="報告 JSON 輸出路徑 (預設 data/valuation_calibration_report.json)")

    p_refresh = subparsers.add_parser("refresh-macro", help="半自動刷新宏觀參數: 全市場中位數 PE 自動計算 + rf/ERP 手動覆寫 (寫入 data/)")
    p_refresh.add_argument("--rf", type=float, help="無風險利率 (小數, 例 0.018); 寫入 data/macro_overrides.json")
    p_refresh.add_argument("--erp", type=float, help="股權風險溢價 (小數, 例 0.06); 寫入 data/macro_overrides.json")
    p_refresh.add_argument("--skip-pe", action="store_true", dest="skip_pe",
                           help="不重算全市場 PE，只檢視 data/market_pe.json 既有值 (不寫任何檔)")

    p_macro = subparsers.add_parser("macro", help="跨市場收盤價、同日 ADR 溢價與開盤缺口歷史檢驗")
    read_mode = p_macro.add_mutually_exclusive_group()
    read_mode.add_argument("--offline", action="store_true", help="只讀本機已核對的日線")
    read_mode.add_argument("--refresh", action="store_true", help="重新匯入八個市場指標，缺少任一項時回報失敗")
    p_macro.add_argument("--html", help="匯出中英雙語離線開盤缺口檢驗報告")
    p_macro.add_argument("--json", action="store_true", help="輸出各標的的日期、計算基礎和檢驗結果")

    # consensus (台版彭博分析師預期差)
    p_cons = subparsers.add_parser("consensus", help="分析師共識與預期差模型 (SURP / 盈餘意外, 台版彭博)")
    p_cons.add_argument("code", nargs="?", default="", help="股票代碼 (例: 2330, 不填則顯示重點池榜單)")
    p_cons.add_argument("--code", type=str, dest="code_opt", help="股票代碼")

    for name in ("bport", "attribution"):
        command = subparsers.add_parser(name, help="回測損益、預測統計或單期產業歸因")
        source = command.add_mutually_exclusive_group()
        source.add_argument("--source", choices=("demo", "local"), default="local",
                            help="demo 在獨立目錄離線重算示範回測，local 讀取本機預測帳本")
        source.add_argument("--ledger", help="指定台股預測帳本 JSON")
        source.add_argument("--sectors", help="載入單期產業權重與報酬 CSV，計算 Brinson–Fachler 歸因")
        command.add_argument("--json", action="store_true", help="附上全部明細與計算基礎的 JSON")

    # ui (整合原 run.py)
    p_ui = subparsers.add_parser("ui", help="啟動全資產視覺化總控台與 FastAPI 服務 (Cockpit & API Server, 整合原 run.py)")
    p_ui.add_argument("--host", type=str, default="127.0.0.1", help="綁定主機 (預設 127.0.0.1)")
    p_ui.add_argument("--port", type=int, default=8000, help="服務端口 (預設 8000)")
    p_ui.add_argument("--dry-run", action="store_true", help="乾跑驗證服務就緒狀態而不常駐運行")

    # health (整合原 run.py)
    p_health = subparsers.add_parser("health", help="全系統多資產資料庫、快取與模組保鮮度健康自檢 (整合原 run.py)")

    # readiness (2026-10-03 新增: 讓「用位元組碼跑」這件事隨時可查)
    p_ready = subparsers.add_parser(
        "readiness",
        help="顯示產品就緒狀態、執行環境與決策引擎原始碼來源 (operational / ready / degradations)")
    p_ready.add_argument("--json", action="store_true", help="輸出 JSON (供程式化檢查)")

    # test (整合原 run.py)
    p_test = subparsers.add_parser("test", help="執行系統自動化回歸與契約測試 (pytest)")
    p_test.add_argument("target", nargs="?", default="tests/test_core_invariants.py", help="測試目標路徑 (預設 tests/test_core_invariants.py，全量請傳 tests/)")
    p_test.add_argument("-v", "--verbose", action="store_true", help="詳細輸出")

    # workflow (整合原 workflow.py)
    p_wf = subparsers.add_parser("workflow", help="一鍵式台股工作流 (單檔診斷 / 自選多檔 / 全市場五階段, 整合原 workflow.py)")
    p_wf.add_argument("code", nargs="?", default="", help="股票代碼 (例: 2330, 不填則跑全市場流水線)")
    p_wf.add_argument("--code", type=str, dest="code_opt", help="股票代碼")
    p_wf.add_argument("--codes", type=str, help="指定多檔代碼 (逗號分隔)")
    p_wf.add_argument("--chart", action="store_true", help="產出圖表")

    # lakehouse
    p_lake = subparsers.add_parser("lakehouse", help="時序時空列式湖倉管理 (DuckDB + Parquet Lakehouse, 即時追加與ASOF查詢)")
    p_lake.add_argument("--worker", action="store_true", help="啟動背景 Tick-to-Lakehouse 即時追加寫入 Worker")
    p_lake.add_argument("--query", type=str, default="", help="查詢特定股票代碼之湖倉微結構與 ASOF 時序對齊 (例: 2330)")

    # oms
    p_oms = subparsers.add_parser("oms", help="機構級訂單管理與即時動態防守系統 (OMS 跨資產持倉與 Chandelier 防守)")
    p_oms.add_argument("--defense", type=str, default="", help="啟動特定代碼之動態波幅棘輪防守監聽器 (例: 2330)")
    p_oms.add_argument("--shares", type=int, default=None, help="搭配 --defense 必選：真實持倉股數")
    p_oms.add_argument("--entry-price", type=float, default=None, help="搭配 --defense 必選：真實進場成本價")
    p_oms.add_argument("--status", action="store_true", help="查詢統一券商路由器之現貨與加密期貨帳戶總覽")

    # friction (v2.1 Multi-Market Statutory Friction CLI)
    p_fric = subparsers.add_parser("friction", help="跨市場法定交易摩擦試算 (TWSE / LSE / US / BINANCE_PERP)")
    p_fric.add_argument("--market", type=str, default="LSE", help="市場代碼 (TWSE / LSE / US / BINANCE_PERP)")
    p_fric.add_argument("--side", type=str, choices=["BUY", "SELL"], default="BUY", help="買賣方向")
    p_fric.add_argument("--price", type=float, required=True, help="委託價格")
    p_fric.add_argument("--shares", type=float, required=True, help="委託股數或合約數量")
    p_fric.add_argument("--etf", action="store_true", help="ETF 商品 (適用 ETF 減免稅率)")
    p_fric.add_argument("--day-trade", action="store_true", help="當沖交易 (TWSE)")
    p_fric.add_argument("--futures", action="store_true", help="指數期貨 (TWSE TAIFEX)")
    p_fric.add_argument("--maker", action="store_true", help="Maker 掛單費率")

    p_cross = subparsers.add_parser("crossover", help="台股 5/20 均線交叉研究，次日開盤買入並計入費稅及滑價")
    p_cross.add_argument("symbol", help="台股普通股或 ETF 代號")
    p_cross.add_argument("--source", choices=("local", "demo"), default="local", help="本機快取或內附快照")
    p_cross.add_argument("--days", type=int, default=60, help="訊號觀察交易日數")
    p_cross.add_argument("--hold", type=int, default=5, help="預定持有交易日數，含進場日，至少 2 天")
    p_cross.add_argument("--capital", type=float, default=10_000_000, help="模擬本金（新台幣），每次買入一張")
    p_cross.add_argument("--average", choices=("sma", "ema"), default="sma", help="均線種類")
    p_cross.add_argument("--json", action="store_true", help="輸出完整交易及每日淨值")

    p_macd = subparsers.add_parser("macd", help="台股 MACD 關鍵 K 線回放，核對確認、次日進場和分批結算")
    p_macd.add_argument("symbol", help="台股普通股或新台幣 ETF 代號")
    p_macd.add_argument("--source", choices=("local", "demo"), default="local", help="本機快取或內附快照")
    p_macd.add_argument("--rule", choices=tuple("abcde"), default="a",
                        help="a 順勢回檔（預設）、b 零軸突破、c 底背離、d KD 反彈、e 布林通道")
    p_macd.add_argument("--capital", type=float, default=1_000_000, help="模擬本金（新台幣，預設 100 萬）")
    p_macd.add_argument("--as-of", help="指定最後一個已收盤交易日 YYYY-MM-DD")
    p_macd.add_argument("--json", action="store_true", help="輸出關鍵 K 線、進出場、費稅和逐日帳本")

    # hrp (v2.1 Hierarchical Risk Parity CLI)
    p_hrp = subparsers.add_parser("hrp", help="階層風險平價 (HRP) 組合配置計算 (Lopez de Prado 2016)")
    p_hrp.add_argument("--symbols", type=str, default="2330,2454,2317,2382,0050", help="逗號分隔標的清單")
    p_hrp.add_argument("--days", type=int, help="採用最後 N 個共同報酬區間，至少 10 個，預設採用全部")
    p_hrp.add_argument("--source", choices=["auto", "local", "demo"], default="auto",
                       help="整組使用單一資料來源。auto 在指定代號全無本機檔案時使用示範快照")
    p_hrp.add_argument("--max-weight", type=float, default=0.40, help="單一資產最大權重上限 (預設 0.40)")
    p_hrp.add_argument("--linkage", type=str, default="single", choices=["single", "complete", "average", "ward"], help="階層分群連結演算法")

    # oms-audit (v2.1 SHA-256 Hash-Chained OMS Audit Journal CLI)
    p_omsa = subparsers.add_parser("oms-audit", help="檢驗 SHA-256 雜湊鏈 OMS 審計日誌完整性")
    p_omsa.add_argument("--limit", type=int, default=25, help="顯示最近 N 筆審計事件")

    p_tour = subparsers.add_parser("tour", help="離線執行七項研究檢查，匯出圖表與壓力測試結果")
    p_tour.add_argument("--output-dir", default="reports", help="圖表輸出路徑（預設為目前目錄下的 reports）")

    p_demo = subparsers.add_parser("demo", help="啟動隔離的歷史行情與模擬交易示範")
    p_demo.add_argument("--host", default="127.0.0.1")
    p_demo.add_argument("--port", type=int, default=8501)

    # serve
    p_serve = subparsers.add_parser("serve", help="啟動本機研究與模擬交易服務")
    p_serve.add_argument("--host", type=str, default="127.0.0.1", help="監聽主機 (預設 127.0.0.1)")
    p_serve.add_argument("--offline", action="store_true", help="只讀取本機行情，停用線上更新與排程任務")
    p_serve.add_argument("--port", type=int, default=8501, help="服務端口 (預設 8501)")
    p_serve.add_argument("--reload", action="store_true", help="啟用熱重載模式 (開發除錯用)")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        return

    # ── 產品就緒預檢 (2026-10-03) ─────────────────────────────────────
    # 為什麼在這裡: `check_product_readiness()` 原本只有 `ready` 一個欄位，而它
    # 因為決策引擎以位元組碼執行而**永遠**是 False。因此 `assert_product_ready()`
    # 寫好了卻從未被呼叫 —— 一個永遠 False 的欄位不是門禁，是裝飾品。
    # 現在分成 operational (能不能跑) 與 ready (能不能上線) 兩層，
    # 前者可以安全地接進每一個啟動路徑。
    if args.command == "paper-ledger":
        from taiwan_strategy.live.paper_ledger import command
        raise SystemExit(command(args))
    if args.command == "tour":
        entry = os.path.join(PWD, "examples", "quickstart_flagship_tour.py")
        if not os.path.isfile(entry):
            parser.error("找不到離線導覽。請從同一版本的完整專案或安裝套件重新安裝。")
        raise SystemExit(subprocess.run([sys.executable, entry, "--output-dir", args.output_dir]).returncode)
    if args.command == "demo":
        # Keep the temporary workspace owner as the CLI process. An extra
        # subprocess.call kills that owner on Ctrl+C before it can clean up.
        from scripts.seed_demo_snapshot import main as demo_main
        raise SystemExit(demo_main(["--serve", "--host", args.host, "--port", str(args.port)]))
    if args.command == "scan" and (args.offline or args.check):
        if args.mode != "funnel":
            parser.error("--offline 與 --check 僅適用於 funnel 模式。")
        if args.check and (not args.codes or args.export or args.force):
            parser.error("--check 需要 --codes，不接受 --export 或 --force。")
        os.environ["QUANTOS_OFFLINE"] = "1"
        from scripts.demo_runtime import offline_only
        offline_only()
    if args.command in ("serve", "sector") and (args.offline or os.getenv("QUANTOS_OFFLINE") == "1"
                                               or os.getenv("QUANTOS_FROZEN_DEMO") == "1"):
        os.environ["QUANTOS_OFFLINE"] = "1"
        from scripts.demo_runtime import offline_only
        offline_only()
    if args.command == "readiness":
        cmd_readiness(args)
        return

    try:
        from core.product_readiness import (
            assert_operational, check_product_readiness, format_readiness_banner)

        # 硬阻擋：系統真的跑不出決策時立即停下 (今天不會觸發)
        assert_operational()

        # 軟警告：可執行但有降級。預設只顯示，不擋任何指令。
        _report = check_product_readiness()
        if not _report["ready"]:
            print(format_readiness_banner(_report), file=sys.stderr if getattr(args, "json", False) else sys.stdout)
            if getattr(args, "strict", False):
                print("[FATAL] --strict 已啟用：產品就緒降級視為致命錯誤。")
                sys.exit(2)
    except ImportError as e:
        # product_readiness 本身出問題不得讓整個 CLI 癱瘓，但必須說話
        print(f"[WARN] 無法執行產品就緒預檢: {e}", file=sys.stderr)

    if args.command == "scan":
        try:
            _validate_scan(args)
        except ValueError as exc:
            parser.error(str(exc))

    # 全域數據自動保鮮感應 (Auto-Heal Sync: 盤後自動極速補齊三大法人與當日行情)
    offline = any(os.environ.get(key) == "1" for key in ("QUANTOS_FROZEN_DEMO", "QUANTOS_OFFLINE"))
    if not offline and args.command in ("event", "scan", "dashboard", "darkhorse", "revenue", "sector", "workflow"):
        try:
            from core.market_data_sync import MarketDataSync
            MarketDataSync().auto_sync_if_needed()
        except Exception as exc:
            print(f"行情同步未完成，將檢查現有資料 • {exc}", file=sys.stderr)

    if args.command == "sync":
        cmd_sync(args)
    elif args.command == "event":
        cmd_event(args)
    elif args.command == "scan":
        cmd_scan(args)
    elif args.command == "analyze":
        cmd_analyze(args)
    elif args.command == "darkhorse":
        cmd_darkhorse(args)
    elif args.command == "revenue":
        cmd_revenue(args)
    elif args.command == "sector":
        cmd_sector(args)
    elif args.command == "crypto":
        cmd_crypto(args)
    elif args.command == "dashboard":
        cmd_dashboard(args)
    elif args.command == "audit":
        cmd_audit_performance(args)
    elif args.command == "risk":
        cmd_risk(args)
    elif args.command == "validate":
        cmd_validate(args)
    elif args.command == "plot":
        cmd_plot(args)
    elif args.command == "inspect":
        cmd_inspect(args)
    elif args.command == "watch":
        cmd_watch(args)
    elif args.command == "calibrate-valuation":
        cmd_calibrate_valuation(args)
    elif args.command == "refresh-macro":
        cmd_refresh_macro(args)
    elif args.command == "ui":
        cmd_ui(args)
    elif args.command == "health":
        cmd_health(args)
    elif args.command == "readiness":
        cmd_readiness(args)
    elif args.command == "test":
        cmd_test(args)
    elif args.command == "workflow":
        cmd_workflow(args)
    elif args.command == "macro":
        cmd_macro(args)
    elif args.command == "consensus":
        cmd_consensus(args)
    elif args.command in ("bport", "attribution"):
        cmd_attribution(args)
    elif args.command == "lakehouse":
        cmd_lakehouse(args)
    elif args.command == "oms":
        cmd_oms(args)
    elif args.command == "friction":
        cmd_friction(args)
    elif args.command == "crossover":
        cmd_crossover(args)
    elif args.command == "macd":
        cmd_macd(args)
    elif args.command == "hrp":
        cmd_hrp(args)
    elif args.command == "oms-audit":
        cmd_oms_audit(args)
    elif args.command == "serve":
        cmd_serve(args)

def cmd_risk(args):
    """Review an explicit research portfolio using one consistent set of local observations."""
    from core.portfolio_review import describe, review

    named = getattr(args, "portfolio", None)
    positional = getattr(args, "portfolio_pos", None)
    machine = getattr(args, "json", False)
    try:
        if named and positional:
            raise ValueError("DUPLICATE_PORTFOLIO")
        data = review(
            named or positional, capital=getattr(args, "capital", 1_000_000.),
            source=getattr(args, "source", "local"), days=getattr(args, "days", 60),
            as_of=getattr(args, "as_of", None), prices_dir=getattr(args, "prices_dir", None),
        )
    except (ValueError, OSError, ArithmeticError) as exc:
        reason = str(exc)
        usage = reason.startswith(("INVALID_WEIGHT", "WEIGHTS_", "MIXED_PORTFOLIO", "PORTFOLIO_REQUIRED",
                                   "INVALID_CAPITAL", "INVALID_WINDOW", "INVALID_OR_DUPLICATE_ASSET",
                                   "DUPLICATE_PORTFOLIO", "INVALID_PRICE_SOURCE", "INVALID_AS_OF_DATE"))
        status = "INVALID_INPUT" if usage else "DATA_UNAVAILABLE"
        if machine:
            print(json.dumps({"status": status, "error": reason}, ensure_ascii=False))
        else:
            print(f"[{status}] {reason}", file=sys.stderr)
            print("離線範例  quantos risk 2330:0.3,2603:0.3 --source demo", file=sys.stderr)
            if not usage:
                print("請核對每檔持倉和 TAIEX 的共同交易日與收盤價。未輸出風險數字或避險口數。", file=sys.stderr)
        raise SystemExit(2 if usage else 1) from exc

    destination = getattr(args, "html", None)
    if destination is not None:
        from tools.build_portfolio_report import export
        try:
            export(data, destination)
        except (ValueError, OSError) as exc:
            if machine:
                print(json.dumps({"status": "EXPORT_FAILED", "error": str(exc)}, ensure_ascii=False))
            else:
                print(f"[EXPORT_FAILED] {exc}", file=sys.stderr)
                print("請指定可寫入的 .html 檔案。程式只會覆寫先前匯出的持倉報告。", file=sys.stderr)
            raise SystemExit(1) from exc
    print(json.dumps(data, ensure_ascii=False, allow_nan=False) if machine else describe(data))
    if destination is not None and not machine:
        print(f"\n已匯出互動報告  {destination}")


def cmd_audit_performance(args):
    """Read the ledger without making market requests unless explicitly settling."""
    from core.empirical_tracker import EmpiricalTracker
    from core.position_advice import describe_calibration, symbol_token

    preview = getattr(args, "preview", False)
    settle = getattr(args, "settle", False)
    machine = getattr(args, "json", False)
    path = getattr(args, "ledger", None)
    try:
        if path is not None and not os.path.isfile(path):
            raise ValueError("PREDICTION_LEDGER_NOT_FOUND")
        tracker = EmpiricalTracker(path) if path is not None else EmpiricalTracker()
        changes = tracker.auto_settle_ledger(persist=settle) if preview or settle else None
        report = tracker.audit_predictions()
    except (ValueError, OSError, RuntimeError) as exc:
        if machine:
            print(json.dumps({"status": "DATA_UNAVAILABLE", "reason": str(exc)}, ensure_ascii=False))
        else:
            print(f"無法完成預測審計 • {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    if machine:
        if changes is not None:
            report["preview" if preview else "settlement"] = changes
        print(json.dumps(report, ensure_ascii=False, allow_nan=False))
        return
    if changes is not None:
        header = "結算試算 • 未寫入" if preview else "結算完成"
        print(f"{header} • 新結案 {changes['newly_settled']} 筆")
        for sample in changes["results"]:
            net = sample.get("t5_net_return_pct")
            result = "未觸及進場區間" if net is None else (
                f"{sample['fill_date']} 模擬進場 {sample['entry_ref']:g} • "
                f"{sample['exit_date']} 固定持有期淨報酬 {net:+.2f}%"
            )
            touch = {"SL_HIT": "先觸及停損", "TP_HIT": "先觸及停利"}.get(sample["outcome"])
            if touch:
                result += f" • {touch}，未提前出場"
            print(f"  {sample['date']} {sample['symbol']} • {result}")
        for reason, count in changes["pending_reasons"].items():
            print(f"  保留待審 {count} 筆 • {reason}")
        if changes.get("weights_persisted") is False:
            print("預測帳本已儲存。因子權重更新失敗。", file=sys.stderr)
        if preview:
            print("以下統計採用目前已儲存的帳本，未納入試算。")
    if report["status"] == "empty":
        print("尚無歷史預測。通過風控的研究計畫才會納入追蹤。")
        return
    print(f"預測審計 • 最近台股收盤 {report['as_of']} • 帳本共 {report['total_raw_records']} 筆")
    print("同日同代碼重複整組排除。僅統計已結算的固定持有期淨報酬，含成本，未模擬提前停損或停利。")
    print("不同樣本的持有期可能重疊，相關性只用於描述歷史。")
    for market, pool in report["pools"].items():
        if not pool["total_samples"]:
            continue
        tw = market == "tw_stock"
        label = "台股 • 成交後五個交易日" if tw else f"加密資產 • 30 根四小時線 • 截至 {pool['as_of']}"
        print(f"\n{label} • 納入 {pool['matured_count']} 筆，待結算 {pool['pending_count']} 筆，"
              f"未成交 {pool['not_touched_count']} 筆，排除 {pool['excluded_count']} 筆")
        if tw:
            print(describe_calibration(pool["calibration"]))
        ic = pool["spearman_rank_ic"]
        print(f"分數與淨報酬的 Spearman 相關 {ic:+.3f}" if ic is not None
              else "無法計算 Spearman 相關，至少需要五筆且兩組數值均有變化。")
        for bucket in pool["bucket_stats"]:
            if bucket["sample_size"]:
                print(f"  {bucket['label']} 分 • {bucket['sample_size']} 筆 • "
                      f"平均淨報酬 {bucket['avg_net_return_pct']:+.2f}% • "
                      f"淨報酬為正 {bucket['net_win_rate_pct']:.1f}%")
    if report["recent_predictions"]:
        print("\n最近納入的預測")
        for row in report["recent_predictions"]:
            print(f"  {row['date']} • {symbol_token(row)} • {row['confidence']:.1f} 分 • "
                  f"結算 {row['exit_date']} • 淨報酬 {row['t5_net_return_pct']:+.2f}%")

if __name__ == "__main__":
    main()
