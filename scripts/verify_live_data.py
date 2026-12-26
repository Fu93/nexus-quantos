# -*- coding: utf-8 -*-
"""
Verification Script for Live Data Source Connections.
Tests all newly connected data pipelines and prints actual empirical outputs.
"""
import sys
import os
import json
from typing import Any

# Ensure project root is in sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# Ensure proper encoding and unbuffered output
sys.stdout.reconfigure(encoding='utf-8', line_buffering=True)

def print_section(title: str):
    print("\n" + "=" * 65)
    print(f" {title}")
    print("=" * 65)

def test_mops():
    from api.routers.terminal import get_terminal_mops_news_route
    print_section("1. MOPS LIVE NEWS (TWSE/TPEx OpenAPI 直連)")
    
    # 1.1 全市場最新重大訊息 (limit 3)
    resp_all = get_terminal_mops_news_route(code=None, limit=3)
    res_all = json.loads(resp_all.body.decode('utf-8'))
    print(f"[市場最新] 總公告數: {res_all.get('total')} 則 | 資料來源: {res_all.get('source')}")
    for item in res_all.get("items", [])[:3]:
        print(f"  * [{item.get('date')} {item.get('time')}] {item.get('code')} {item.get('name')} ({item.get('market')}):")
        print(f"    主旨: {item.get('title')}")
        content = item.get('content', '')
        preview = (content[:90] + '...') if len(content) > 90 else content
        preview_clean = preview.replace('\n', ' ')
        print(f"    內容摘要: {preview_clean}")

    # 1.2 個股篩選測試 (以第一筆或台積電為例)
    first_code = res_all.get("items", [{}])[0].get("code", "2330")
    resp_stock = get_terminal_mops_news_route(code=first_code, limit=2)
    res_stock = json.loads(resp_stock.body.decode('utf-8'))
    print(f"\n[個股過濾: {first_code}] 查詢結果: {res_stock.get('total')} 則")
    for item in res_stock.get("items", [])[:2]:
        print(f"  * 日期: {item.get('date')} | 主旨: {item.get('title')}")

def test_revenue():
    from core.revenue_engine import RevenueEngine
    from main import _observation
    print_section("2. REVENUE ENGINE (SQLite institutional.db monthly_revenue)")
    
    engine = RevenueEngine()
    series = engine.fetch_revenue_series("2330")
    recent = series[-6:] if len(series) >= 6 else series
    print(f"台積電 (2330) 真實歷史月營收時間序列 (最近 {len(recent)} 個月):")
    for s in recent:
        print(f"  * {s.get('ym')}: 營收={s.get('revenue'):,} 百萬新台幣 | MoM={_observation(s.get('mom'), '+.2f', '%')} | YoY={_observation(s.get('yoy'), '+.2f', '%')}")
        
    analysis = engine.analyze_revenue("2330")
    print("\n營收動能綜合診斷評級:")
    print(f"  * 標的代號: {analysis.code} ({analysis.symbol_name})")
    print(f"  * 最新申報月份: {analysis.latest_month}")
    if analysis.score is None:
        print("  DATA_UNAVAILABLE  月營收歷史不足以評分")
        return
    print(f"  * 最新單月營收: {analysis.revenue:,} 百萬元")
    print(f"  * 年增率 (YoY): {analysis.yoy_pct:+.2f}% | 月增率 (MoM): {analysis.mom_pct:+.2f}%")
    print(f"  * 評級結果: {analysis.rating} (量化總分: {analysis.score:.1f})")
    print(f"  * PEAD 盈餘宣告後漂移狀態: {analysis.pead_status}")
    print(f"  * 診斷評論: {analysis.comment}")

def test_pit_financials():
    from core.pit_engine import PITFinancialService
    print_section("3. PIT VALUATION & FINANCIAL RIVER (institutional.db daily_quotes)")
    
    profile = PITFinancialService.get_pit_valuation_profile("2330")
    print(f"台積電 (2330) Point-in-Time 嚴格無前視偏差估值報告:")
    print(f"  * 基準日期 (As-Of Date): {profile.get('as_of_date')}")
    print(f"  * 當日/基準日股價: {profile.get('current_price')} 元")
    
    latest_q = profile.get('latest_pit_quarter') or {}
    print(f"  * 最新 PIT 季度財報: {latest_q.get('quarter_str')} (法定申報死線: {latest_q.get('filing_deadline')})")
    print(f"    - 單季 EPS: {latest_q.get('eps')} 元 | 年化 EPS: {latest_q.get('eps_annualized')} 元")
    
    latest_rev = profile.get('latest_pit_revenue') or {}
    print(f"  * 最新 PIT 月營收: {latest_rev.get('year_month')} (法定申報死線: {latest_rev.get('filing_deadline')})")
    from main import _observation
    print(f"    - 單月營收: {_observation(latest_rev.get('revenue_million'), ',.2f', ' 百萬元')} | YoY: {_observation(latest_rev.get('yoy_pct'), '+.2f', '%')}")
    
    val = profile.get('valuation') or {}
    print(f"  * 內在合理價值估算 (Fair Value Appraisal):")
    print(f"    - 基準合理價 (Base): {val.get('fair_base')} 元")
    print(f"    - 悲觀防守價 (Bear): {val.get('fair_bear')} 元")
    print(f"    - 樂觀目標價 (Bull): {val.get('fair_bull')} 元")
    print(f"    - 安全邊際 (Margin of Safety): {val.get('margin_of_safety_pct')}%")
    print(f"    - 估值模型可靠度: {val.get('reliability_label')} (分數: {val.get('reliability_score')})")
    print(f"    - 估值模型類別: {val.get('valuation_type')}")
    print(f"  * PIT 審計合規性: {profile.get('pit_compliance', {}).get('audit_note')}")

def test_arbitrage_bands():
    from api.services.terminal_arbitrage_service import TerminalArbitrageService
    print_section("4. ETF & INDEX FUTURES ARBITRAGE BANDS (DerivativesEngine + DataProvider)")
    
    bands_res = TerminalArbitrageService.compute_arbitrage_bands()
    bands = bands_res.get("arbitrage", {})
    print("台指期貨 vs 0050 ETF 現貨合成籃子無套利上下邊界:")
    print(f"  * 0050 現貨籃子價格 (Basket Spot): {bands.get('basket_spot'):,.2f} 點")
    print(f"  * 台指期現價 (Futures Price): {bands.get('futures_price'):,.2f} 點")
    print(f"  * 理論期貨公允價值 (Theoretical Fair): {bands.get('fair_futures_price'):,.2f} 點")
    print(f"  * 上套利軌道 (+賣現買期摩擦成本): {bands.get('upper_arbitrage_bound'):,.2f} 點 (門檻溢價: +{bands.get('upper_band_cost_points')} 點)")
    print(f"  * 下套利軌道 (-買現賣期摩擦成本): {bands.get('lower_arbitrage_bound'):,.2f} 點 (門檻折價: -{bands.get('lower_band_cost_points')} 點)")
    print(f"  * 實質基差 (Actual Basis): {bands.get('actual_basis'):+0.2f} 點")
    print(f"  * 套利信號裁決 (Signal): {bands.get('signal')} (邊際優勢: {bands.get('edge_points')} 點, 可否執行: {bands.get('is_actionable')})")

def test_cross_market():
    from api.services.terminal_arbitrage_service import TerminalArbitrageService
    print_section("5. CROSS-MARKET ARBITRAGE (Yahoo Finance BTC-USD + TAIFEX Night TX)")
    
    cross = TerminalArbitrageService.get_cross_market_arbitrage()
    sig = cross.get("signal", {})
    print("跨市場 Lead-Lag 與期現基差套利掃描器:")
    print(f"  * 配對名稱: {sig.get('pair_name')}")
    lp = sig.get('leader_price')
    print(f"  * 領先資產 ({sig.get('leader_symbol')}): 報價={f'{lp:,.2f}' if lp is not None else 'N/A'} USD")
    lag_p = sig.get('laggard_price')
    print(f"  * 落後資產 ({sig.get('laggard_symbol')}): 報價={f'{lag_p:,.2f}' if lag_p is not None else 'N/A'} 點")
    print(f"  * 動態傳導 Beta: {sig.get('dynamic_beta')}")
    zs = sig.get('z_score')
    print(f"  * 價差偏離 (Spread): {sig.get('spread_value')}% | Z-Score: {f'{zs:.2f}' if zs is not None else 'N/A'}")
    print(f"  * 執行信號 (Action): {sig.get('action')}")
    print(f"  * 多單腿: {sig.get('long_leg')} | 空單腿: {sig.get('short_leg')}")
    print(f"  * 預估年化收益: {sig.get('annualized_yield_pct')}%")
    print(f"  * 判斷邏輯: {sig.get('rationale')}")

def test_market_breadth():
    from core.market_breadth_engine import get_mega_cap_contribution, get_latest_market_breadth
    print_section("6. MARKET BREADTH & MEGA-CAP CONTRIBUTION (DataProvider Series)")
    
    contrib = get_mega_cap_contribution(top_n=5)
    print("前大權值股動能貢獻評估 (Top 5 Mega Caps):")
    print(f"  * 台積電 (2330) 漲跌幅: {contrib.get('tsmc_chg'):+0.2f}%")
    print(f"  * 權值股平均漲跌幅: {contrib.get('avg_mega_chg'):+0.2f}%")
    print("  * 各權值股細部變動:")
    for sym, chg in contrib.get("detail", {}).items():
        print(f"    - {sym}: {chg:+0.2f}%")

    latest_b = get_latest_market_breadth()
    if latest_b:
        print("\n最新市場寬度快照 (Market Breadth Snapshot):")
        print(f"  * 日期: {latest_b.get('date')}")
        print(f"  * 上漲家數: {latest_b.get('total_advance')} | 下跌家數: {latest_b.get('total_decline')}")
        print(f"  * 漲跌比 ADR: {latest_b.get('adr_pct')}% | 漲停家數: {latest_b.get('limit_up_count')} | 跌停家數: {latest_b.get('limit_down_count')}")
        print(f"  * 市場體制: {latest_b.get('breadth_regime')} (風險乘數: {latest_b.get('risk_multiplier')})")
        print(f"  * 是否掩護出貨 (TSMC Camouflage): {latest_b.get('is_tsmc_camouflage')}")

def test_security_financials():
    from core.data_provider import DataProvider
    from api.services.terminal_security_service import TerminalSecurityService
    print_section("7. SECURITY VALUATION & OFFICIAL FINANCIAL RATIOS (market_data.db BWIBBU_ALL)")
    
    for code in ["2330", "2317", "2454", "0050"]:
        fin = DataProvider.get_financials(code)
        sec = TerminalSecurityService.get_security_description(code)
        mc = sec.get('market_cap_twd')
        so = sec.get('shares_outstanding')
        so_str = f"{so:,}" if so else "N/A"
        mc_str = f"{mc/1e8:,.2f}" if mc else "N/A"
        lo = sec.get('52w_low')
        hi = sec.get('52w_high')
        print(f"個股 {code} - {sec.get('name', '')} ({sec.get('sector', '')}):")
        print(f"  * 本益比 (PE): {fin.pe_ratio} 倍 | 股價淨值比 (PB): {fin.pb_ratio} 倍")
        print(f"  * 每股淨值 (BPS): {fin.book_value_per_share} 元 | 殖利率: {fin.dividend_yield_pct}%")
        print(f"  * 最新市價: {sec.get('current_price')} 元 | 52週區間: {lo} ~ {hi} 元")
        print(f"  * 總發行股數: {so_str} 股 | 估算總市值: {mc_str} 億新台幣")

def main():
    print("STARTING LIVE DATA SOURCE VERIFICATION RUN...")
    test_mops()
    test_revenue()
    test_pit_financials()
    test_arbitrage_bands()
    test_cross_market()
    test_market_breadth()
    test_security_financials()
    print("\nALL VERIFICATION TESTS COMPLETED SUCCESSFULLY!")

if __name__ == "__main__":
    main()
