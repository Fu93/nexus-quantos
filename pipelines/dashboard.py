#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / dashboard.py
「深度整合總覽」— 一條龍決策流程，把散落模組串成完整決策

量化規範(14:58)：深度整合，不再各自為政。跑一次 → 完整決策。

流程 (串起所有已建能力):
  1. 建立股票池或使用指定清單
  2. 五階段掃描與風險複核
  3. 核對本輪報告、研究卡與收盤日
  4. 紙上帳戶有足夠餘額時預留下個交易日的模擬委託

用法:
  python3 dashboard.py                   # 完整深度整合(動態池)
  python3 dashboard.py --codes 3034,2881 # 指定清單
  python3 dashboard.py --top 5           # 深度分析前5檔(預設3)
  python3 dashboard.py --force           # 跳過盤後時間檢查

整合模組: market_regime/ops/signal_log/pipeline/analyze.py
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, subprocess, time
from pathlib import Path
import tempfile
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ops, signal_log
from core.card_publication import CardSnapshot, restore_scan_card
from core.decision_policy import last_closed_session, scan_rejection
from core.market_time import market_now

pwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def run(cmd, timeout=120):
    """跑子程序, 回傳 (stdout文字, rc)。
    2026-09-29 修復(debug-deep8): 舊碼回傳值只當文字、rc 全吞 — dashboard 幾乎只會
    exit 0, pipeline/建池/基本面重建整段崩潰時 heartbeat 仍記「成功」, doctor 對
    台股鏈全面失明。呼叫端只取文字處不受影響; 需要判斷成敗處改用 [1]。"""
    try:
        r=subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        text=(r.stdout or "") if r.returncode==0 else ((r.stdout or "") + (r.stderr or ""))
        return text, r.returncode
    except Exception as e:
        return f"(子程序失敗: {e})", 1



def _run_scan(command):
    """Require the child process's own receipt, even when no stock passed."""
    with tempfile.TemporaryDirectory(prefix="quantos-scan-") as tmp:
        receipt = Path(tmp) / "receipt.json"
        output, rc = run([*command, "--receipt", str(receipt)], 700)
        if rc != 0:
            print(output[-2000:], file=sys.stderr)
            raise RuntimeError(f"掃描失敗 (rc={rc})")
        session = last_closed_session()
        snapshot, regime = CardSnapshot.for_run(Path(pwd) / "reports", receipt, session=session)
        cards = [restore_scan_card(row, session) for row in snapshot.cards]
        snapshot.require_current()
        return snapshot, cards, regime, session


def _label(card, session):
    return "觀察" if scan_rejection(card, session) else "可模擬"


def main():
    import ops
    args=sys.argv[1:]
    top=3; force=False; codes=None; push=False; funnel=False
    if '--top' in args: top=int(args[args.index('--top')+1])
    if '--force' in args: force=True
    if '--codes' in args: codes=args[args.index('--codes')+1]
    if '--push' in args: push=True
    if '--funnel' in args: funnel=True
    ops.setup_log("dashboard")
    ops.log(" 深度整合總覽 啟動")
    ops.check_time(14,30, force)
    t0=time.time()

    print("\n"+"═"*65)
    print("  [目標] 台股深度整合總覽 (大盤 → 選股 → Unified 多維決策)")
    print("═"*65)

    offline = any(os.environ.get(key) == "1" for key in ("QUANTOS_FROZEN_DEMO", "QUANTOS_OFFLINE"))
    if not (codes or funnel or offline):
        import universe_builder
        core_pool, sat_pool, all_ = universe_builder.build(size=300)
        if not core_pool and not sat_pool:
            raise RuntimeError("DATA_UNAVAILABLE • 全市場建池失敗")
        universe_builder.save(core_pool, sat_pool)
        print(f"\n[1] 全市場 {len(all_)} 檔，核心 {len(core_pool)} 檔，衛星 {len(sat_pool)} 檔")

    # The scheduled data chain handles fundamentals before this command.
    # A targeted or offline scan must not start a second full-market download.
    # [2] 五階段 pipeline → TOP
    pipe_mode = '--funnel' if funnel else '--pool'
    print(f"\n[2]  五階段 pipeline (選股篩選: {pipe_mode}) ...")
    pipe_cmd=[sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)),'pipeline.py'), pipe_mode, '--top', str(top)]
    if codes:
        pipe_cmd=[sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)),'pipeline.py'),'--codes',codes,'--top',str(top)]
    if force:
        pipe_cmd.append('--force')
    snapshot, cards, reg, session = _run_scan(pipe_cmd)
    ops.log(f"收盤日 {session}，大盤 {reg}，本輪研究卡 {len(cards)} 檔")
    if not cards:
        print("  本輪掃描完成，沒有符合條件的標的。")

    # [4] 今日多維整合決策卡片

    print("\n"+"═"*65)
    print("   今日多維整合決策卡片 (大盤 + SMC + 主力籌碼 + 營收 + 雙軌RR)")
    print("═"*65)
    for card in cards:
        session_header = f" | {card.session_tag}" if card.session_tag else ""
        print(f"\n[{_label(card, session)}] 標的: {card.symbol} | 收盤: {card.price}{session_header} | 市場狀態: {card.regime.value}")
        print(f"   研究分數: {card.confidence:.1f}/100 | 建議動作: 【{card.action}】")
        if card.verdict:
            print(f"   核心結論: {card.verdict}")
        print("   " + "-" * 58)
        print("   【多維核心因子】")
        for dim in card.dimensions:
            desc_lines = dim['desc'].split("\n")
            print(f"   • {dim['name']} [{dim['score']}分]: {desc_lines[0]}")
            for extra in desc_lines[1:]:
                print(f"     {extra}")
        print("   " + "-" * 58)
        print("   【模擬進場與風險限制】")
        if card.entry_range:
            print(f"   • 建議進場區間 : {card.entry_range[0]:.2f} ~ {card.entry_range[1]:.2f}（僅模擬下個交易日開盤落在區間內）")
        if card.stop_loss:
            print(f"   • 模擬停損 : {card.stop_loss:.2f}")
        if card.take_profit:
            print(f"   • 模擬目標 : {card.take_profit:.2f}")
        if card.rr_limit or card.rr_market:
            rr_lim_str = f"{card.rr_limit:.2f} : 1" if card.rr_limit else "N/A"
            rr_mkt_str = f"{card.rr_market:.2f} : 1" if card.rr_market else "N/A"
            print(f"   • 雙軌盈虧比   : 回踩限價 RR [{rr_lim_str}] vs 現價市價 RR [{rr_mkt_str}]")
            if card.rr_market and card.rr_market < 1.3:
                print(f"     ↳ 戰術指引: [WARN] 現價追高盈虧比狹窄 ({rr_mkt_str})，請耐心掛單於回踩區間，回踩後 RR 大幅升至 {rr_lim_str}")
        if card.raw_data and card.raw_data.get('staged_exit_str'):
            print(f"   • 雙軌階梯出場 : {card.raw_data['staged_exit_str']}")
        if card.position_advice:
            print(f"   • 動態部位規模 : {card.position_advice}")
        if card.liquidity_cap:
            print(f"   • 流動性估計 : {card.liquidity_cap}")
        if card.raw_data and card.raw_data.get('playbook_warnings'):
            print("   【操盤手劇本警示】")
            for pw in card.raw_data['playbook_warnings']:
                print(f"   [WARN] {pw}")

    print("\n研究分數描述當期資料，不能解讀為獲利機率。")
    if "--no-paper" not in args:
        from taiwan_strategy.live.card_orders import queue_scan
        result = queue_scan(snapshot, session, reg)
        ops.log(f"[紙上] {result['status']} ｜ 新預留 {result['queued']} ｜ 保留 {result.get('retained', 0)}"
                f" ｜ 已取消 {result['cancelled']} ｜ 部位或成本限制 {len(result.get('blocked', []))}")
        if result["status"] in ("NO_ACCOUNT", "NO_BALANCE"):
            print("  沒有同日模擬餘額，未新增委託。使用 quantos paper-ledger status 查看模擬帳戶。")

    dur = time.time()-t0
    summary_txt = "\n".join(f"[{_label(c, session)}] {c.symbol} {c.action} (研究分數 {c.confidence:.1f})"
                            for c in cards) or "本次掃描完成，沒有符合條件的標的。"
    ops.archive("dashboard", summary_txt, extras={"session":session, "regime":reg, "top":top, "duration_s":round(dur,1)})
    ops.record_run("dashboard", {"regime":reg, "initial":len(cards), "final":len(cards),
                                 "duration_s":round(dur,1), "top":",".join(c.symbol.split()[0] for c in cards)})
    print(f"\n[OK] 已完成，耗時 {dur:.1f} 秒")
    if not (offline or codes):
        try:
            from api.routers.signals import refresh_macd_candidates_cache
            cand_res, _ = refresh_macd_candidates_cache(limit_universe=300, persist=True)
            print(f"[MACD] 已更新 {len(cand_res)} 檔候選")
        except Exception as exc:
            print(f"[警告] MACD 快取未更新 ({type(exc).__name__})")

    # ── --push: LINE 精簡推播 (整合供應鏈、主力籌碼、雙軌RR與月營收) ──
    if push and not offline:
        snapshot.require_current()
        try:
            from crypto_futures import notify_line
            buf=[]
            buf.append(f"[機器人] 台股深度整合總覽 {market_now().strftime('%m-%d %H:%M')}")
            buf.append(f"大盤狀態: {reg} (耗時 {dur:.0f}s)")
            buf.append("──"*18)

            # ── empty cards 警告（分析全失敗時明確告知，不假裝無機會）──
            if not cards:
                buf.append("本輪掃描完成，沒有符合條件的標的。")
                buf.append("──"*18)

            for c in cards:
                buf.append(f"[{_label(c, session)}] {c.symbol} 【{c.action}】(研究分數 {c.confidence:.0f}分)")
                if c.verdict:
                    buf.append(f"   ↳ {c.verdict}")
                if c.entry_range:
                    buf.append(f"    進場區: {c.entry_range[0]:.1f}~{c.entry_range[1]:.1f} | 止損: {c.stop_loss:.1f}")
                rr_lim_str = f"{c.rr_limit:.2f}:1" if c.rr_limit else "N/A"
                rr_mkt_str = f"{c.rr_market:.2f}:1" if c.rr_market else "N/A"
                buf.append(f"   [目標] 限價 RR: {rr_lim_str} (現價市價 RR: {rr_mkt_str})")
                if c.raw_data and c.raw_data.get('staged_exit'):
                    se = c.raw_data['staged_exit']
                    t1_p = se.get('tier1_1r', {}).get('target_price')
                    if t1_p:
                        buf.append(f"    出場: 1R ${t1_p}鎖利40%+移保本 ｜ 7日時間停損")
                if c.position_advice:
                    buf.append(f"    部位: {c.position_advice}")
                if c.liquidity_cap:
                    buf.append(f"    容量: {c.liquidity_cap}")
                if c.raw_data and c.raw_data.get('playbook_warnings'):
                    for pw in c.raw_data['playbook_warnings'][:2]:   # 最多2條，防訊息爆長
                        buf.append(f"   [WARN] 劇本: {pw}")
                
                # 抓取關鍵維度亮點 (營收、籌碼、族群)
                highlights = []
                for d in c.dimensions:
                    dname = d['name']
                    if "月營收" in dname:
                        first_l = d['desc'].split("\n")[0]
                        highlights.append(f"[上升] 營收: {first_l}")
                    elif "主力分點" in dname:
                        first_l = d['desc'].split("\n")[0]
                        highlights.append(f"[優選] 籌碼: {first_l}")
                        for sub_l in d['desc'].splitlines():
                            if "外資賣超分點穿透" in sub_l:
                                highlights.append(f"   {sub_l.strip()}")
                                break
                    elif "產業族群" in dname:
                        first_l = d['desc'].split("\n")[0]
                        highlights.append(f" 族群: {first_l}")
                for hl in highlights[:3]:
                    buf.append(f"   {hl}")
                buf.append("──"*18)
            
            # 過去信號追蹤（不限 regime，追蹤所有體制下記錄的歷史信號）
            try:
                tr = signal_log.track_recent_signals(days=5, limit=8, regimes=None)
                hits = tr['at_zone'] + tr['near_zone']
                if hits or tr['stopped']:
                    buf.append(f"[定位] 過去 5 天信號追蹤(現價vs進場區):")
                    for x in tr['at_zone']:
                        buf.append(f"  [目標] {x['code']} 已到進場區[{x['entry_low']}~{x['entry_high']}] 現價{x['price']}")
                    for x in tr['near_zone']:
                        buf.append(f"   {x['code']} 接近進場區[{x['entry_low']}~{x['entry_high']}] 現價{x['price']}")
                    for x in tr['stopped']:
                        buf.append(f"  [禁止] {x['code']} 已跌破止損{x['stop']} 現價{x['price']}")
                else:
                    buf.append(f"[定位] 過去 5 天信號: {tr['n']} 筆皆未到進場區 (續等回撤)")
            except Exception as _tr:
                buf.append(f"[定位] 信號追蹤: (略, {_tr})")
            
            msg = "\n".join(buf)
            ok=notify_line(msg)
            ops.log(f"LINE推送: {'成功' if ok else '失敗'} (訊息 {len(msg)} 字元)")
            print(f"   LINE推送: {'成功' if ok else '失敗'} ({len(msg)} 字元)")
        except Exception as _e:
            ops.log(f"LINE推送失敗: {_e}")
            print(f"   LINE推送失敗: {_e}")

    return snapshot


if __name__=="__main__":
    main()
