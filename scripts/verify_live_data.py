# -*- coding: utf-8 -*-
"""
Verification Script for Live Data Source Connections.
Tests all newly connected data pipelines and prints actual empirical outputs.
"""
import sys
import os
import json

# Ensure project root is in sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

if __name__ == "__main__" and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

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
    first_code = (res_all.get("items") or [{}])[0].get("code", "2330")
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
    print(f"  年增率 {_observation(analysis.yoy_pct, '+.2f', '%')}  月增率 {_observation(analysis.mom_pct, '+.2f', '%')}")
    print(f"  * 評級結果: {analysis.rating} (量化總分: {analysis.score:.1f})")
    if analysis.pead_status:
        print(f"  盈餘宣告後漂移 {analysis.pead_status}")
    if analysis.comment:
        print(f"  {analysis.comment}")

def test_pit_financials():
    from core.pit_engine import PITFinancialService
    from main import _observation

    print_section("3. DATED EARNINGS AND VALUATION")
    profile = PITFinancialService.get_pit_valuation_profile("2330")
    quarter = profile.get("latest_pit_quarter") or {}
    month = profile.get("latest_pit_revenue") or {}
    valuation = profile.get("valuation") or {}
    print(f"台積電 2330  基準日 {profile['as_of_date']}  {profile['status']}")
    print(f"  收盤日 {profile.get('price_date') or '—'}  收盤 {_observation(profile.get('current_price'))} 元")
    print(f"  財報 {quarter.get('quarter_str') or '—'}  申報期限 {quarter.get('filing_deadline') or '—'}")
    print(f"  累計 EPS {_observation(quarter.get('eps_ytd'))} 元"
          f"  單季 EPS {_observation(quarter.get('eps_quarter'))} 元"
          f"  年化 EPS {_observation(quarter.get('eps_annualized'))} 元")
    print(f"  月營收 {month.get('year_month') or '—'}  {_observation(month.get('revenue_million'), ',.2f', ' 百萬元')}"
          f"  年增率 {_observation(month.get('yoy_pct'), '+.2f', '%')}")
    print(f"  固定本益比估算區間 {_observation(valuation.get('fair_bear'))} 至"
          f" {_observation(valuation.get('fair_bull'))} 元")
    print("  " + profile["pit_compliance"]["audit_note"])


def test_arbitrage_bands():
    from api.services.terminal_arbitrage_service import TerminalArbitrageService
    print_section("4. DATED ETF CLOSES")
    snapshot = TerminalArbitrageService.monitor_etf_arbitrage()
    for quote in snapshot["etf_quotes"]:
        print(quote["etf_code"], quote["as_of"] or "—", quote["etf_market_price"] or "DATA_UNAVAILABLE")
    print("期現基差試算需分別提供同標的現貨與期貨點數。")


def test_cross_market():
    from api.services.terminal_arbitrage_service import TerminalArbitrageService
    print_section("5. CROSS-MARKET ARBITRAGE (Yahoo Finance BTC-USD + TAIFEX Night TX)")
    
    cross = TerminalArbitrageService.get_cross_market_arbitrage()
    if not cross.get("signal"):
        print(f"DATA_UNAVAILABLE {cross.get('missing', [])}")
        return
    sig = cross["signal"]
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
    from core.market_breadth_engine import get_latest_market_breadth
    from main import _observation

    print_section("6. MARKET BREADTH")
    latest = get_latest_market_breadth()
    if not latest:
        print("DATA_UNAVAILABLE  缺少核對過的兩市場報表。")
        return False
    print(f"{latest['date']} 上漲 {latest['total_advance']:,} 檔，下跌 {latest['total_decline']:,} 檔，"
          f"上漲占比 {latest['adr_pct']:.2f}%。")
    print(f"上市漲停 {latest['limit_up_count']:,} 檔，上市跌停 {latest['limit_down_count']:,} 檔。")
    print(f"台積電漲跌幅 {_observation(latest.get('tsmc_change_pct'), '+.2f', '%')}")
    spread = latest.get("is_tsmc_camouflage")
    print("大型股分歧 " + ("缺少同日比較資料" if spread is None else "達門檻" if spread else "未達門檻"))
    return True


def test_security_financials():
    from core.data_provider import DataProvider
    from api.services.terminal_security_service import TerminalSecurityService
    from main import _observation

    print_section("7. DATED ISSUER MULTIPLES")
    complete = True
    for code in ("2330", "2317", "2454", "0050"):
        sec = TerminalSecurityService.get_security_description(code)
        day = sec.get("price_date")
        print(f"{code} {sec.get('name', '')}  {day or '—'}  收盤 {_observation(sec.get('current_price'), ',.2f', ' 元')}")
        if sec.get("kind") == "ETF" or code == "0050":
            print("個股財務比率不適用於 ETF。")
            continue
        fin = DataProvider.get_financials(code, as_of_date=day)
        if not fin.multiples_date:
            print("DATA_UNAVAILABLE  缺少估值日報。")
            complete = False
        else:
            print(f"估值日 {fin.multiples_date}  本益比 {_observation(fin.pe_ratio)} 倍"
                  f"  股價淨值比 {_observation(fin.pb_ratio)} 倍"
                  f"  殖利率 {_observation(fin.dividend_yield_pct, '.2f', '%')}")
        print(f"年化 EPS {fin.eps_quarter or '—'}  {_observation(fin.annualized_eps)} 元"
              f"  ROE {fin.roe_month or '—'}  {_observation(fin.roe_pct, '.2f', '%')}")
    return complete


def main():
    from core.data_router import _offline
    print("開始核對公開資料")
    online = not _offline()
    if online:
        test_mops()
    else:
        print("離線模式略過公告與跨市場連線。")
    test_revenue()
    test_pit_financials()
    test_arbitrage_bands()
    if online:
        test_cross_market()
    test_market_breadth()
    test_security_financials()
    print("\n核對結束。請逐項檢查資料日期與 DATA_UNAVAILABLE 標記。")

if __name__ == "__main__":
    main()
