"""Command-line scan outcomes are distinguishable, inspectable and scoped."""
from argparse import Namespace
import json
from pathlib import Path
import subprocess
import sys

import pytest

import main
from core import card_publication as pub, funnel_screener as fs
from pipelines import funnel_cli
from test_funnel_decisions import pick
from test_scan_handoff import DAY, sample


@pytest.fixture
def args(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "PWD", str(tmp_path))
    output = tmp_path / "研究 匯出" / "本次.json"
    return Namespace(codes="2330, 2330", top=1, view="both", mode="funnel", export=str(output), force=True)


@pytest.fixture
def scan(args, monkeypatch, tmp_path):
    monkeypatch.setattr(funnel_cli, "last_closed_session", lambda: DAY)
    monkeypatch.setattr(fs, "last_closed_session", lambda: DAY)
    monkeypatch.setattr(fs, "FROZEN_DEMO", False)
    monkeypatch.setattr("core.regulatory_guardrail.check_regulatory_risk", lambda *a, **kw: {"status": "NORMAL"})
    monkeypatch.setattr("core.concentration_guard.get_stock_sector", lambda code: "Industry")
    instance = fs.InstitutionalFunnelScreener(str(tmp_path))
    monkeypatch.setattr(funnel_cli, "InstitutionalFunnelScreener", lambda **kwargs: instance)
    instance.eps_data = {"2330": [["2026Q3", 2.05]]}
    monkeypatch.setattr(instance, "tier1_full_market_universe", lambda: {"2330": pick(), "2454": pick("2454")})
    monkeypatch.setattr(instance, "tier3_alpha_momentum_trigger", lambda items, **kw: items)
    monkeypatch.setattr(instance, "_analyze", lambda item: sample(item.code))
    monkeypatch.setattr("tools.build_decision_dashboard.build_snapshot", lambda snapshot: False)
    return instance


@pytest.mark.parametrize("view", ["novice", "pro", "both"])
def test_view_affects_presentation_only(scan, args, tmp_path, capsys, view):
    args.view = view
    rows = main.cmd_scan(args)
    output = capsys.readouterr().out
    assert ("模擬停損" in output) == (view in ("novice", "both"))
    assert ("MA60" in output) == (view in ("pro", "both"))
    assert args.codes == "2330" and "2454" not in output
    assert len(rows) == 1 and rows[0]["track_type"] == "ACTIVE"
    observed = pub.CardSnapshot.read(tmp_path / "reports")
    assert observed.source == Path(args.export).read_bytes()
    assert observed.cards[0]["decision_card"]["raw_data"]["funnel"]["eps"] == 2.05


def test_blocked_report_has_no_executable_advice(scan, args, monkeypatch, capsys):
    def hold(item):
        result = sample()
        result.raw_data["plan"]["entry_allowed"] = False
        return result
    monkeypatch.setattr(scan, "_analyze", hold)
    row, = main.cmd_scan(args)
    output = capsys.readouterr().out
    assert "預算 0%" in output and "模擬區間" not in output and "10~20" not in output
    assert row["track_type"] != "ACTIVE" and row["portfolio_weight_pct"] is None
    assert row["decision_card"]["entry_range"] is None


@pytest.mark.parametrize("mode", ["missing", "midnight", "provider", "damaged_quote", "time_guard", "no_fallback"])
def test_failed_scan_does_not_fall_back_to_an_unrequested_pipeline(scan, args, mode, tmp_path, monkeypatch):
    import ops

    prior = pub.CardSnapshot.publish(tmp_path / "reports", [{"code": "2454"}])
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("implicit fallback"))
    if mode == "missing":
        args.codes = "2317"
    elif mode == "midnight":
        days = iter([DAY, "2026-12-22"])
        monkeypatch.setattr(funnel_cli, "last_closed_session", lambda: next(days))
    elif mode == "provider":
        monkeypatch.setattr(scan, "_analyze", lambda *a: None)
    elif mode == "damaged_quote":
        monkeypatch.setattr(scan, "tier1_full_market_universe", lambda: {"2330": pick(data_date="")})
    elif mode == "time_guard":
        monkeypatch.setattr(ops, "check_time", lambda *a: 1/0)
    else:
        monkeypatch.setattr(scan, "run_funnel", lambda *a, **kw: 1/0)
    with pytest.raises(SystemExit) as caught:
        main.cmd_scan(args)
    assert caught.value.code == 1 and prior._current()
    assert not Path(args.export).exists()


def test_valid_empty_result_replaces_the_previous_selection(scan, args, tmp_path):
    pub.CardSnapshot.publish(tmp_path / "reports", [{"code": "2454"}])
    scan.eps_data["2330"] = [["2026Q3", 0]]
    assert main.cmd_scan(args) == []
    assert json.loads(Path(args.export).read_bytes()) == []
    published = pub.CardSnapshot.read(tmp_path / "reports")
    assert published.cards == []
    assert published.review()["counts"] == [1, 0, 0, 0]
    assert published.review()["as_of"] == DAY
    assert published.review()["excluded"]["2330"]["eps"] == 0
    assert "EPS 不為正" in (published.directory / pub.DASHBOARD).read_text(encoding="utf-8")


@pytest.mark.parametrize("bad", ["", "2330,", "2330,xyz", "0050", "2330/../../bad", "2382.TW"])
def test_bad_code_list_cannot_initiate_global_sync_or_default_selection(args, bad, monkeypatch):
    import core.market_data_sync

    monkeypatch.setenv("QUANTOS_OFFLINE", "0")
    monkeypatch.setattr(core.market_data_sync.MarketDataSync, "auto_sync_if_needed",
                        lambda *a: pytest.fail("bad input reached sync"))
    monkeypatch.setattr(sys, "argv", ["quantos", "scan", "--codes", bad, "--force"])
    with pytest.raises(SystemExit) as caught:
        main.main()
    assert caught.value.code == 2


def test_standalone_preserves_structured_report_without_implicitly_publishing(scan, args, tmp_path):
    args.watchdog = False
    funnel_cli.execute(args, tmp_path / "reports", standalone=True)
    result = json.loads(Path(args.export).read_bytes())
    assert result["as_of"] == DAY and result["stats"]["tier1"] == 1 and result["stats"]["active"] == 1
    assert result["top_picks"][0]["confidence"] == 83.5
    assert not (tmp_path / "reports" / pub.SOURCE).exists()
    args.watchdog = True
    with pytest.raises(ValueError, match="離線模式"):
        funnel_cli.execute(args, tmp_path / "reports", standalone=True)


def test_legacy_receives_flags_and_child_failure_is_observable(args, monkeypatch):
    seen = []
    args.mode, args.view = "legacy", "novice"
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: seen.append(cmd) or Namespace(returncode=7))
    with pytest.raises(SystemExit) as caught:
        main.cmd_scan(args)
    assert caught.value.code == 7 and len(seen) == 1
    assert seen[0][2:] == ["--top", "1", "--view", "novice", "--codes", "2330", "--force", "--export", args.export]
