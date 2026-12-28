"""Ranked branch reports can describe published observations but cannot identify owners."""
from datetime import datetime
import io
from pathlib import Path
import shutil
import sqlite3

import pytest

from core import broker_branch_pipeline as pipeline, broker_chip, institutional_flows
from core.db_helper import db_session

REPORT_DAY = "2026-12-18"


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(institutional_flows, "market_now", lambda: datetime(2026, 12, 22, 18))
    path = tmp_path / "market_data.db"
    return pipeline.BrokerBranchPipeline(path), path


def ranking(day="2026/12/18", count=30):
    rows = [f"最後更新日：{day}"]
    for i in range(count):
        net = 101 - i // 2
        buy, sell = (net + 20, 20) if i % 2 == 0 else (20, net + 20)
        parts = "".join(f'<TD class="t3n1">{v}</TD>' for v in [buy, sell, net, "0.50%"])
        rows.append(f'<TD><a href="?BHID=1111">分點{i}</a></TD>{parts}')
    return "\n".join(rows)


def save(engine, day=REPORT_DAY):
    parsed = pipeline._parse_html("2330", ranking(day.replace("-", "/")), day)
    engine._save_to_db("2330", day, parsed.top_buyers, parsed.top_sellers)
    return parsed


def test_reads_preserve_zero_and_partial_depth_without_client_inferences(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[1] / "examples/demo_snapshot/market_data_demo.db"
    destination = tmp_path / "market_data.db"
    shutil.copyfile(source, destination)
    monkeypatch.setattr(institutional_flows, "market_now", lambda: datetime(2026, 12, 22, 18))
    engine = pipeline.BrokerBranchPipeline(destination)
    example = engine.fetch_branch_details("2881A.tw")
    assert example.has_data and not example.full_lists
    assert (len(example.top_buyers), len(example.top_sellers)) == (8, 7)
    assert example.net_top15_diff == example.concentration_top15_pct == 0
    assert example.buy_top15_sum == example.sell_top15_sum == 10
    assert example.top_buyers[1].name == "凱基-台北"
    report = engine.fetch_branch_details("2330", {"1470": {"type": "SCALPER", "name": "example"}})
    assert report.has_data and report.full_lists
    assert report.net_top15_diff == 2550 and report.concentration_top15_pct == 5.07
    assert report.top_buyers[0].net_lots == 4219
    assert report.top_sellers[0].net_lots == -8713
    for item in [*report.top_buyers, *report.top_sellers, *example.top_buyers]:
        assert item.is_foreign is item.scalper_tag is item.whale_type is item.faction_desc is None
        assert item.lock_purity_pct is item.turnover_lots is None
    assert not report.top_foreign_buyers and not report.scalper_actions and not report.swing_whales
    assert not broker_chip.BrokerChipEngine.get_scalper_directory()


def test_observed_high_volume_is_not_a_broker_classification(cache):
    engine, path = cache
    save(engine)
    chip = broker_chip.BrokerChipEngine(path.parent)
    values = [100.0] * 4 + [110.0]
    c = chip.analyze_chips("2330", values, values, values, values, [1000] * 4 + [11000],
                           dates=["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", REPORT_DAY])
    assert c.price_volume_spike >= 28 and c.score_price_volume == 0
    assert c.is_scalper_dominant is c.scalper_penetration_pct is c.score_scalper is None
    assert not c.scalper_warning and "價量" in c.price_volume_note
    assert not c.scalper_actions and c.full_branch_lists
    assert c.chip_score is None


def test_cutoff_excludes_newer_rankings_even_if_forced_and_gap_keeps_original_rank(cache, monkeypatch):
    engine, path = cache
    save(engine)
    save(engine, "2026-12-21")
    with db_session(path) as db:
        db.execute("DELETE FROM broker_branch_daily WHERE trade_date=? AND rank=2 AND direction='BUY'", (REPORT_DAY,))
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.setattr(pipeline.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("no implicit download"))
    assert not engine.fetch_branch_details("2330", force_live=True, as_of_date="2026-12-17").has_data
    older = engine.fetch_branch_details("2330.TW", as_of_date=REPORT_DAY)
    assert older.update_date == REPORT_DAY and not older.full_lists
    assert older.top_buyers[1].rank == 3 and older.top_sellers[1].rank == 2
    assert engine.fetch_branch_details("2330").update_date == "2026-12-21"
    assert not engine.fetch_branch_details("0050").has_data


@pytest.mark.parametrize("mutation", [
    "UPDATE broker_branch_daily SET buy_lots=buy_lots+1",
    "UPDATE broker_branch_daily SET buy_lots=-1",
    "UPDATE broker_branch_daily SET net_lots=1.5",
    "UPDATE broker_branch_daily SET net_lots=NULL",
    "UPDATE broker_branch_daily SET ratio_pct=NULL",
    "UPDATE broker_branch_daily SET ratio_pct=101",
    "UPDATE broker_branch_daily SET ratio_pct=10",
    "UPDATE broker_branch_daily SET direction='OTHER' WHERE direction='BUY'",
    "UPDATE broker_branch_daily SET direction='SELL' WHERE direction='BUY' AND rank=1",
    "UPDATE broker_branch_daily SET rank=17 WHERE rank=3",
    "UPDATE broker_branch_daily SET trade_date='2026-12-19'",
    "UPDATE broker_branch_daily SET trade_date='2026-12-32'",
    "UPDATE broker_branch_daily SET broker_id=NULL",
    "UPDATE broker_branch_daily SET broker_name='same'",
    "DELETE FROM broker_branch_daily WHERE direction='BUY'",
    "UPDATE broker_branch_daily SET broker_name='' WHERE rank=15",
])
def test_bad_composition_never_constructs_a_concentration(cache, mutation):
    engine, path = cache
    save(engine)
    with db_session(path) as db:
        if "SET direction='SELL'" in mutation:
            db.execute("DELETE FROM broker_branch_daily WHERE rank=1 AND direction='SELL'")
        db.execute(mutation)
    report = engine.fetch_branch_details("2330")
    assert not report.has_data and not report.top_buyers and not report.top_sellers
    assert report.net_top15_diff is report.concentration_top15_pct is None


@pytest.mark.parametrize("env", ["QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"])
def test_offline_never_loads_a_remote_ranking_even_on_refresh(cache, monkeypatch, env):
    engine, _ = cache
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.setenv(env, "1")
    monkeypatch.setattr(pipeline.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("unexpected download"))
    assert not engine.fetch_branch_details("2330", force_live=True).has_data


@pytest.mark.parametrize("variant", ["bad_date", "no_date", "future", "partial", "lots", "net", "duplicate", "count"])
def test_uncertain_html_is_never_assigned_today(variant):
    html = ranking()
    if variant == "no_date":
        html = html.split("\n", 1)[1]
    if variant == "bad_date":
        html = ranking("2026/11/31")
    if variant == "future":
        html = ranking("2026/12/21")
    if variant == "partial":
        html = ranking(count=29)
    if variant == "lots":
        html = html.replace(">121<", ">12,1<")
    if variant == "net":
        html = html.replace(">121<", ">112<")
    if variant == "duplicate":
        html = html.replace(">分點1<", ">分點0<")
    if variant == "count":
        html = ranking(count=32)
    with pytest.raises(ValueError):
        pipeline._parse_html("2330", html, REPORT_DAY)


def test_dated_replacement_is_atomic_and_never_leaves_old_tail_ranks(cache):
    engine, path = cache
    saved = save(engine)
    with db_session(path) as db:
        db.execute("""CREATE TRIGGER reject_one BEFORE INSERT ON broker_branch_daily
                      WHEN NEW.direction='SELL' BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        engine._save_to_db("2330", REPORT_DAY, saved.top_buyers[:3], saved.top_sellers[:5])
    assert engine.fetch_branch_details("2330") == saved
    with db_session(path) as db:
        db.execute("DROP TRIGGER reject_one")
    engine._save_to_db("2330", REPORT_DAY, saved.top_buyers[:3], saved.top_sellers[:5])
    shorter = engine.fetch_branch_details("2330")
    assert len(shorter.top_buyers) == 3 and len(shorter.top_sellers) == 5 and not shorter.full_lists
    with pytest.raises(ValueError):
        engine._save_to_db("2330", "2026-12-23", saved.top_buyers, saved.top_sellers)
    with pytest.raises(ValueError):
        engine._save_to_db("2330", REPORT_DAY, [saved.top_buyers[1]] * 2, saved.top_sellers)
    assert engine.fetch_branch_details("2330") == shorter


@pytest.mark.parametrize("encoding", ["utf-8", "cp950"])
def test_fixture_only_refresh_never_backdates_or_loses_prior_edition(cache, monkeypatch, encoding):
    engine, _ = cache
    monkeypatch.setattr(pipeline, "FROZEN_DEMO", False)
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    body = ranking().encode(encoding)
    monkeypatch.setattr(pipeline.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(body))
    saved = engine.fetch_branch_details("2330", force_live=True)
    assert saved.has_data and saved.full_lists
    assert saved == engine.fetch_branch_details("2330")
    for body in (b"x" * 2000001, b"html", ranking("2026/12/17").encode(encoding)):
        assert engine.fetch_branch_details("2330", force_live=True) == saved
    assert not engine.fetch_branch_details("../bad", force_live=True).has_data


def test_external_labels_are_opt_in_metadata_only(tmp_path):
    path = tmp_path / "names.json"
    assert broker_chip.load_broker_directory(str(path)) == {}
    labels = {"1111": {"display_name": "Archived branch"}}
    assert broker_chip.save_broker_directory(labels, str(path))
    previous = broker_chip._runtime_directory
    try:
        assert broker_chip.reload_broker_directory(str(path)) == labels
        assert not broker_chip.BrokerChipEngine.get_scalper_directory()
        path.write_text("invalid json")
        assert broker_chip.reload_broker_directory(str(path)) == {}
    finally:
        broker_chip._runtime_directory = previous


def test_session_rankings_bind_symbol_range_rows_and_archive(cache, monkeypatch):
    from types import SimpleNamespace
    from core import taiwan_board

    engine, path = cache
    monkeypatch.setattr(taiwan_board, "offline", lambda: False)
    monkeypatch.setattr(pipeline, "FROZEN_DEMO", False)
    lines = ranking().replace("?BHID", "?a=2330&b=1234&BHID").splitlines()
    raw = lines[0] + " 單位：張 var getYMD1 = '2026/12/18'; var getYMD2 = '2026/12/18';"
    raw += "".join("<tr>" + lines[i] + lines[i+1] + "</tr>" for i in range(1, 30, 2))
    raw = raw.replace("t3n1", "t3n1_rev", 8)
    for bad in (raw.replace("2330", "2317", 1), raw.replace("</tr>", "", 1),
                raw.replace("2026/12/18", "2026/12/17"), raw.replace("張", "股")):
        with pytest.raises(ValueError):
            pipeline._dated_ranking("2330", bad, REPORT_DAY)
    calls = []

    def get(url, **options):
        assert options["allow_redirects"] is False and "headers" not in options
        calls.append(url)
        return SimpleNamespace(status_code=302 if len(calls) == 1 else 200, content=raw.encode("cp950"))

    monkeypatch.setattr(pipeline.requests, "get", get)
    assert engine.sync_ranking("2330", REPORT_DAY).full_lists
    assert engine.sync_ranking("2330", REPORT_DAY).full_lists
    assert len(calls) == 2
    assert not pipeline.ranking_history("2330", "2026-12-17", path)
    saved = pipeline.ranking_history("2330", REPORT_DAY, path)
    assert saved[0]["sellers"][0] == ["分點1", -101]
    monkeypatch.setattr(taiwan_board, "offline", lambda: True)
    with pytest.raises(ValueError):
        engine.sync_ranking("2317", REPORT_DAY)
    assert len(calls) == 2
