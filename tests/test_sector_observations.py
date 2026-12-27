"""Membership, coverage, same-session comparisons and price/custody units."""
from core.trading_calendar import get_trading_days
import json
from types import SimpleNamespace

import pytest

from api.routers import terminal
from api.services import terminal_security_service as descriptions
from core import sector_engine as sectors
from core.data_provider import DataProvider
from core.db_helper import db_session
from core.unified_engine import _observed_industry_breadth


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def industry(tmp_path, monkeypatch):
    monkeypatch.setattr(sectors, "DATA_DIR", tmp_path)
    monkeypatch.setattr(descriptions, "DATA_DIR", tmp_path)
    with db_session(str(tmp_path / "market_data.db")) as db:
        db.execute("CREATE TABLE market(code,industry,snapshot_date,pe,pb,yield)")
        db.executemany("INSERT INTO market VALUES(?,?,'2026-02-01',22.34,8.13,0)", [
            ("2330", 24), ("2454", "24"), ("2603", "15"), ("1104", 1), ("9999", "00"),
        ])
    return tmp_path


def quotes(root, rows):
    with db_session(str(root / "institutional.db")) as db:
        db.execute("CREATE TABLE IF NOT EXISTS daily_quotes(code,date,close,volume)")
        db.executemany("INSERT INTO daily_quotes VALUES(?,?,?,?)", rows)


def test_classification_only_never_generates_a_supply_chain_or_prices(industry):
    e = sectors.SectorEngine()
    profile = e.get_stock_profile(" 2330.tw ")
    assert profile["name"] == "台積電" and profile["symbol"] == "2330.TW"
    assert profile["sector_name"] == "半導體業" and profile["sector_code"] == "24"
    assert profile["classification_date"] == "2026-02-01"
    assert profile["direct_peers"] == profile["peers_matrix"] == profile["thematic_tags"] == []
    assert profile["tier"] is profile["node_detail"] is profile["supply_chain_chain"] is None
    assert e.get_stock_profile("1104")["sector_code"] == "01"
    assert e.get_stock_profile("0050")["sector_name"] == "ETF"
    assert not e.get_stock_profile("9999")["sector_name"]
    assert e.rank_sectors() == [] and e.analyze_sector("2330") is None
    assert e.detect_index_squeeze_divergence()["squeeze_level"] == "DATA_UNAVAILABLE"
    response = json.loads(terminal.get_terminal_sector_heatmap_route().body)
    assert response["status"] == "DATA_UNAVAILABLE" and response["sectors"] == []


def test_one_session_can_show_prices_and_turnover_not_direction_or_rank_score(industry):
    quotes(industry, [
        ("2330", "2026-02-02", 100, 3000), ("2454", "2026-02-02", 50, 2000),
        ("2603", "2026-02-02", 10, 10000), ("1104", "2026-02-02", 1, 0),
        ("9999", "2026-02-02", 90, 2e8),
    ])
    e = sectors.SectorEngine()
    report = json.loads(terminal.get_terminal_sector_heatmap_route(summary=True).body)
    assert (report["scope"], report["basis"], report["date"]) == ("INDUSTRY", "CLOSE_TIMES_SHARES", "2026-02-02")
    assert report["classified"] == 4 and report["covered"] == 3
    assert "stocks" not in report["sectors"][0]
    assert [s["turnover_share_pct"] for s in report["sectors"]] == [80, 20]
    assert e.analyze_sector("official_24") == e.analyze_sector("2330.TW") == e.analyze_sector("半導體")
    r = e.analyze_sector("2330")
    assert r["return_samples"] == 0 and r["turnover_twd"] == 400000
    for field in ("avg_pct", "leader", "laggard", "breadth_pct", "rs_5d", "ma20_breadth_pct"):
        assert r[field] is None
    p = json.loads(terminal.get_terminal_stock_chain_route("2330.TW").body)["profile"]
    assert p["peer_basis"] == "SECTOR" and p["peer_candidates"] == 1 and not p["direct_peers"]
    assert p["peers_matrix"][0]["code"] == "2454" and p["peers_matrix"][0]["pct"] is None
    assert _observed_industry_breadth(p, r, r["date"])[0] is None
    assert _observed_industry_breadth(p, r, "2026-01-31")[0] is None


def test_comparison_requires_same_prior_session_and_a_dated_benchmark(industry):
    days = [d.isoformat() for d in get_trading_days("2026-02-02", "2026-03-31")][:21]
    assert len(days) == 21
    observations = []
    for i, day in enumerate(days):
        observations += [("2330", day, 100 + i, 10), ("2454", day, 200 - i, 100), ("^TWII", day, 9000 + i, 1)]
        if i != 19:
            observations.append(("2603", day, 50, 20))
    quotes(industry, observations)
    e = sectors.SectorEngine()
    r = e.analyze_sector("2454")
    assert r["return_samples"] == 2 and r["breadth_pct"] == 50 and r["ma20_breadth_pct"] == 50
    assert r["ma20_samples"] == r["rs_5d_samples"] == r["rs_20d_samples"] == 2
    assert r["leader"]["code"] == "2330" and r["laggard"]["code"] == "2454"
    assert r["rs_20d"] == round(100 * ((.20 - .10) / 2 - 20/9000), 3)
    assert r["rs_5d"] == round(100 * ((5/115 - 5/185) / 2 - 5/9015), 3)
    assert r["alpha_vs_sec"] < 0 and r["diff_vs_leader"] < 0
    assert _observed_industry_breadth(e.get_stock_profile("2454"), r, r["date"])[0] == 50
    assert e.analyze_sector("2603")["return_samples"] == 0
    assert e.detect_index_squeeze_divergence(target_date=days[0])["squeeze_level"] == "DATA_UNAVAILABLE"
    assert e.detect_index_squeeze_divergence(target_date=days[-1])["breadth_pct"] == 50
    assert e.detect_index_squeeze_divergence(3, 30)["penalty_multiplier"] == .5
    assert e.detect_index_squeeze_divergence(1.5, 39.9)["penalty_multiplier"] == .75
    assert e.detect_index_squeeze_divergence(2, 100.1)["squeeze_level"] == "DATA_UNAVAILABLE"


def test_explicit_relationships_and_dated_universe_never_duplicate_or_backfill(industry):
    write(industry / "stock_supply_chain.json", {
        "2330": {"tier": "晶圓代工", "direct_peers": ["2330", "2454", "2454.TW"], "node_detail": "樣本"},
    })
    write(industry / "sector_tree.json", {
        "custom": {"name": "測試群組", "stocks": ["2330", "2454", "2454", "2603"]},
        "alt": {"name": "測試群組二", "stocks": ["2603"]},
    })
    write(industry / "universe.json", {"date": "2026-02-02", "core": [
        {"code": "2330", "close": 100, "change": 0, "trade_value": 1e8},
        {"code": "2454", "close": 50, "change": -5, "trade_value": 2e8},
        {"code": "2603", "date": "2026-02-01", "close": 30, "change": 1, "trade_value": 1e9},
        {"code": "9999", "close": "NaN"}, "not a quote",
    ]})
    e = sectors.SectorEngine()
    p = e.get_stock_profile("2330")
    assert p["sector_id"] == "custom" and p["tier"] == "晶圓代工"
    assert p["direct_peers"] == ["2454"] and p["peer_basis"] == "DECLARED"
    assert p["peers_matrix"][0]["pct"] == pytest.approx(-9.0909)
    assert e.get_stock_profile("2330", include_peers=False)["peers_matrix"] == []
    r = e.analyze_sector("custom")
    assert r["members"] == 3 and r["observed"] == 2 and r["avg_pct"] == -4.55
    assert r["total_val_億"] == 3 and r["turnover_share_pct"] == 100 and r["leader"]["pct"] == 0
    assert e.analyze_sector("") is None


def test_cli_formats_gaps_and_supports_chinese_and_symbol_queries(industry, capsys):
    from main import cmd_sector
    quotes(industry, [("2330", "2026-02-02", 100, 5), ("2454", "2026-02-02", 120, 1)])
    for query in ("2330", "半導體業", "", "缺少"):
        cmd_sector(SimpleNamespace(name=query, top=2))
        output = capsys.readouterr().out
        assert ("找不到" if query == "缺少" else "半導體業") in output
        assert "None" not in output and "黑馬" not in output


@pytest.mark.parametrize("sector,code,growth,roe,expected", [
    (24, "2330", 15, 20, "foundry_leader"), (24, "2454", 50, 25, "ai_premium"),
    (24, "2454", 25, 10, "high_growth"), (24, "2454", 20, 15, "high_growth"),
    (36, "9999", 20, 15, "ai_premium"), (15, "2603", 20, 10, "cyclical"),
    (17, "2881", 25, 19, "stable"), (27, "2412", 25, 19, "stable"),
    (30, "8888", 25, 19, "it_service"), (25, "8888", 40, 16, "high_growth"),
    (26, "8888", 5, 10, "market_median"), (1, "1104", 5, 10, "market_median"),
])
def test_valuation_category_follows_normalized_sector_id(tmp_path, sector, code, growth, roe, expected):
    write(tmp_path / "stock_official_sectors.json", {code: {"sector_code": sector}})
    engine = sectors.SectorEngine(data_dir=tmp_path)
    data = engine.suggest_val_type(code + ".TW", growth=growth, roe=roe, stock_name="樣本-KY")
    assert data["val_type"] == expected
    assert data["sector_code"] == str(sector).zfill(2)
    assert data["country_risk_prem"] == .015


def test_description_distinguishes_custody_annualized_and_fiscal_eps(industry, monkeypatch):
    import core.tdcc_shareholder_engine as custody
    from core.pit_engine import PITFinancialService

    write(industry / "roe_monthly.json", {"2330": [None, ["not-month", 50], ["2025-11", 0], ["2026-02", 75], ["2026-03", 20]]})
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda code, days: (
        ["2024-02-01", "2026-01-30", "2026-02-02"], [500, 200, 150],
    ))
    monkeypatch.setattr(custody, "get_stock_tdcc_profile", lambda code, *, as_of_date: {
        "date": "2026-01-30", "total_shares": 100_000_001, "total_shareholders": 1234, "large_1000_ratio": 12,
    })
    monkeypatch.setattr(PITFinancialService, "get_pit_quarterly_eps", lambda code, day, n: [
        {"eps_ttm": None, "eps_annualized": 13, "quarter_str": "2025Q3"},
    ])
    call = descriptions.TerminalSecurityService.get_security_description
    report = call("2330.TW")
    assert report["sector"] == "半導體業" and report["symbol"] == "2330.TW"
    assert report["52w_observations"] == 2 and report["52w_high"] == 200 and report["52w_position_pct"] == 0
    assert report["tdcc_shares"] == 100_000_001_000
    assert report["custody_value_estimate_twd"] == report["tdcc_shares"] * report["current_price"]
    assert report["shares_outstanding"] is report["capital_stock_twd"] is None
    assert report["market_cap_twd"] is report["market_cap_usd"] is None
    assert report["ttm_eps"] is None and report["annualized_eps"] == 13
    assert report["roe_pct"] == report["dividend_yield_pct"] == 0 and report["roe_month"] == "2025-11"
    assert report["pe_ratio"] == 22.34 and report["multiples_date"] == "2026-02-01"
    monkeypatch.setattr(custody, "get_stock_tdcc_profile", lambda code, *, as_of_date: {"date": "2026-02-03", "total_shares": 99})
    future = call("2330")
    assert future["custody_value_estimate_twd"] is future["tdcc_date"] is future["tdcc_shares"] is None
    with db_session(str(industry / "market_data.db")) as db:
        db.execute("UPDATE market SET snapshot_date='2026-02-03'")
    future = call("2330")
    assert future["multiples_date"] is future["pe_ratio"] is future["dividend_yield_pct"] is None
    assert future["excluded_multiples_date"] == "2026-02-03"
    assert future["sector"] is future["classification_date"] is None
    assert future["later_industry"] == {"name": "半導體業", "date": "2026-02-03"}
    assert report["later_industry"] is report["excluded_multiples_date"] is None
    fund = call("0050")
    assert fund["sector"] == "ETF"
    assert fund["annualized_eps"] is fund["pe_ratio"] is fund["roe_pct"] is None


@pytest.mark.parametrize("data", [
    ([], []), (["2026-01-01"], []), (["invalid"], [10]), (["2026-01-01"], [float("nan")]),
    (["2026-01-01", "2026-01-01"], [90, 110]), (["2026-01-01"], [True]),
])
def test_description_does_not_estimate_a_range_from_corrupt_window(data):
    assert descriptions._close_window(data) == []


def test_bad_json_and_sparse_market_tables_preserve_unknowns(industry):
    for name in ("sector_tree", "stock_supply_chain", "stock_official_sectors", "roe_monthly"):
        (industry / f"{name}.json").write_text("}", encoding="utf-8")
    (industry / "institutional.db").write_bytes(b"not a database")
    e = sectors.SectorEngine()
    assert e.rank_sectors() == [] and e.official_sectors["2330"]["sector_code"] == "24"
    assert descriptions._dated_roe("2330", "2026-01-01") == (None, None)
    with db_session(str(industry / "market_data.db")) as db:
        db.execute("DROP TABLE market")
    assert descriptions._dated_multiples("2330") == {}
    assert not sectors.SectorEngine().official_sectors


@pytest.mark.parametrize("adv,dec,pct,ok", [(0, 13, 0, True), (25, 0, 100, True), (10, 10, 50, True),
                                             (100, 100, 90, False), (0, 0, 0, False), (None, 2, None, False)])
def test_breadth_denominator_and_missing_large_cap_signal(monkeypatch, adv, dec, pct, ok):
    import core.market_breadth_engine as engine

    monkeypatch.setattr(engine, "get_latest_market_breadth", lambda: {
        "adr_pct": pct, "total_advance": adv, "total_decline": dec,
        "is_tsmc_camouflage": False, "tsmc_change_pct": None, "date": "2026-01-06",
    })
    response = json.loads(terminal.get_terminal_market_breadth_route().body)
    assert (response["status"] == "success") is ok
    if ok:
        assert response["data"]["large_cap_divergence"] is None
        assert response["data"]["limit_count_scope"] == "TWSE"
        assert f"{pct:.2f}%" in response["narrative"]
