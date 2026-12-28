"""A quote in foreign currency and 100-unit lots must never be treated as TWD × 1,000."""
import json

from fastapi.testclient import TestClient
from playwright.sync_api import expect
import pytest

from core.trading_constants import is_foreign_currency_etf


@pytest.mark.parametrize("code", ["00657K", "00687C.TWO", "00625K.TW", "00668k", "00643k.tw"])
def test_currency_classification_precedes_data_request(code, monkeypatch):
    from core.data_provider import DataProvider
    from core.data_router import DataRouter
    from core.exchange_quotes import session_quotes

    monkeypatch.setattr(DataProvider, "_load_cached_kline", lambda *a: pytest.fail("foreign price read as TWD"))
    assert is_foreign_currency_etf(code)
    assert DataProvider.get_cached_close_series(code) is None
    assert DataProvider.get_kline(code) is None
    assert not session_quotes(code)
    for reader in (DataRouter().get_ohlcv, DataRouter().get_ohlcv_adj):
        with pytest.raises(RuntimeError, match="UNSUPPORTED_QUOTE_CURRENCY"):
            reader(code)


@pytest.mark.parametrize("code", ["0050", "00635U", "00878", "00632R", "00631L", "2891C", "2882C.TW", "00980D", None])
def test_do_not_block_domestic_funds_or_preferred_shares(code):
    assert not is_foreign_currency_etf(code)


@pytest.mark.parametrize("symbol", ["00687C", "00657K.TW"])
def test_paper_engine_refuses_foreign_cash_lots_and_preserves_equity(symbol):
    from core.oms.router import PaperBrokerClient

    client = PaperBrokerClient(initial_cash=1_000_000)
    with pytest.raises(ValueError, match="UNSUPPORTED_QUOTE_CURRENCY"):
        client.snapshot_buy_capacity(symbol, 9, 9)
    rejected = client.submit_order(symbol=symbol, action="BUY", price=9.0, lots=1)
    assert rejected["status"] == "REJECTED"
    assert "UNSUPPORTED_QUOTE_CURRENCY" in rejected["error_reason"]
    assert not client.positions and client.cash == 1_000_000
    assert client.submit_order(symbol="0050", action="BUY", price=75.0, lots=1)["status"] == "FILLED"


def test_foreign_fund_stays_in_original_reports_but_not_twd_caches_or_cb(tmp_path, monkeypatch):
    from core import exchange_quotes as quotes, market_data_sync as sync
    from core.convertible_bond_engine import ConvertibleBondEngine
    from core.db_helper import db_session

    day = "2026-12-24"
    db = tmp_path / "institutional.db"
    with db_session(db) as conn:
        conn.execute("""CREATE TABLE daily_quotes(code TEXT,date TEXT,open REAL,high REAL,low REAL,
                     close REAL,volume INTEGER,PRIMARY KEY(code,date))""")
    domestic = dict(board=".TW", o=2100, h=2140, l=2095, c=2120, v=14879244)
    fx = dict(board=".TWO", o=9, h=9.01, l=8.99, c=9, v=25000)
    combined = quotes.publish(db, day, {"2330": domestic}, {"00687C": fx})
    monkeypatch.setattr(quotes, "quote_day", lambda: day)
    assert quotes.session_quotes("2330", database=db)[0][-1] == 14879244
    assert not quotes.session_quotes("00687C", database=db)
    with db_session(db, readonly=True) as conn:
        assert conn.execute("SELECT volume FROM daily_quotes WHERE code='00687C'").fetchone()[0] == 25000
    monkeypatch.setattr(sync, "TW_CACHE_DIR", str(tmp_path))
    path = tmp_path / "00687C_TWO.json"
    before = json.dumps(dict(dates=["2026-12-23"], o=[8], h=[8], l=[8], c=[8], v=[50]))
    path.write_text(before)
    service = sync.MarketDataSync.__new__(sync.MarketDataSync)
    assert not service._apply_quotes_to_tw_cache(combined, day)
    assert path.read_text() == before
    bonds = ConvertibleBondEngine(tmp_path / "absent.json", db)
    assert bonds.latest_spot("00687C.TWO") is None


@pytest.mark.parametrize("sym", ["00657K", "00687C"])
def test_symbol_is_identified_but_no_twd_prices_or_orders(sym, monkeypatch):
    from app import app
    from api.routers import terminal
    from core.chart_data_service import ChartDataService

    def unexpected(*a, **kw):
        pytest.fail("reached TWD history or paper broker")

    monkeypatch.setattr(terminal, "get_terminal_broker", unexpected)
    monkeypatch.setattr(ChartDataService, "get_symbol_chart_data", staticmethod(unexpected))
    root = "/api/terminal/"
    client = TestClient(app)
    hit = client.get(root + "securities/search?q=" + sym).json()["results"][0]
    assert hit["code"] == sym and hit["quote_restriction"] == "UNSUPPORTED_QUOTE_CURRENCY"
    for url in [f"chart_data/{sym}", f"chart_data/{sym}?include_plan=false&coverage=true", f"chart/{sym}?format=meta"]:
        r = client.get(root + url)
        assert r.status_code == 200
        data = r.json()
        assert data["reason"] == "UNSUPPORTED_QUOTE_CURRENCY" and data["status"] == "DATA_UNAVAILABLE"
        assert "current_price" not in data and "trade_plan" not in data and "price_unit" not in data
    for r in [
        client.get(root + f"paper-quote/{sym}"),
        client.get(root + "chart/" + sym),
        client.post(root + "optimize_portfolio", json={"symbols": ["2330", sym]}),
        client.post(root + "order", json={"code": sym, "price": 9.0, "action": "BUY", "lots": 1}),
    ]:
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == "UNSUPPORTED_QUOTE_CURRENCY"


@pytest.mark.parametrize("sym,lang,width", [("00657K", "en", 1360), ("00687C", "zh-TW", 320)])
def test_foreign_currency_panel_returns_to_domestic_etf_without_stale_ticket(desk, sym, lang, width):
    desk.set_viewport_size({"width": width, "height": 900})
    requests = []
    desk.on("request", lambda req: requests.append(req.url))
    desk.goto(f"/terminal?lang={lang}&symbol=2330")
    expect(desk.locator("#orderPrice")).to_have_value("2195", timeout=15_000)
    cmd = desk.locator("#cmdInput")
    cmd.fill(sym + " GP")
    cmd.press("Enter")
    box = desk.locator("#chartReports")
    expect(box).to_contain_text("Foreign-currency ETF" if lang == "en" else "外幣計價 ETF")
    expect(box).to_contain_text("100")
    expect(box.locator("code")).to_have_count(0)
    expect(desk.locator("#orderPrice")).to_have_value("")
    expect(desk.locator("#orderMax")).to_be_disabled()
    assert not any("paper-quote/" + sym in url for url in requests)
    assert box.evaluate("e => e.scrollWidth <= e.clientWidth")
    box.get_by_role("button").click()
    expect(box).to_be_hidden()
    expect(desk.locator("#chartSymbolBadge")).to_have_text("0050.TW")
    expect(desk.locator("#orderPrice")).not_to_have_value("")
