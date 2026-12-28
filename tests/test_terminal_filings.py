"""Taipei filing chronology, feed completeness and offline behavior."""
import io
import json
from urllib.error import URLError

import pytest

from api.routers import terminal
from api.services import terminal_filings as filings
from core import realtime_twse


@pytest.fixture
def sources(monkeypatch):
    rows = {
        "TWSE": [{"公司代號": "2330", "公司名稱": "公司", "主旨 ": "營收公告",
                  "發言日期": "1151225", "發言時間": "91108", "說明": "原文"}],
        "TPEx": [{"SecuritiesCompanyCode": "3489", "CompanyName": "公司", "Date": "1151226",
                  "發言日期": "1151225", "發言時間": "70004", "主旨": "董事會公告"}],
    }
    visits = []

    def read(req, timeout):
        assert 0 < timeout <= 5
        market = next(k for k, uri in filings.FEEDS.items() if uri == req.full_url)
        visits.append(market)
        data = rows[market]
        if isinstance(data, Exception):
            raise data
        return io.BytesIO(json.dumps(data).encode("utf-8"))

    monkeypatch.setattr(filings, "urlopen", read)
    monkeypatch.setattr(filings, "_CACHE", {})
    monkeypatch.setattr(terminal, "FROZEN_DEMO", False)
    return rows, visits


def read(code=None, limit=25):
    return json.loads(terminal.get_terminal_mops_news_route(code, limit).body)


def test_both_official_feeds_are_sorted_before_filtering_and_limiting(sources):
    rows, visits = sources
    rows["TPEx"].append({"Code": "8069", "主旨": "處置事項", "發言日期": "2026-12-25", "Time": "10:11:23"})
    all_news = read(limit=2)
    assert visits == ["TWSE", "TPEx"]
    assert all_news["status"] == "success" and all_news["total"] == 3
    assert all_news["as_of"].endswith("+08:00")
    assert [r["code"] for r in all_news["items"]] == ["8069", "2330"]
    assert all_news["items"][1]["content"] == "原文"
    assert all_news["items"][1]["time"] == "09:11:08"
    issuer = read("3489.TWO", 1)["items"][0]
    assert issuer["market"] == "TPEx" and issuer["date"] == "2026-12-25"
    assert issuer["report_date"] == "2026-12-26" and issuer["category"] == "董事會決議"
    assert read("2330.TW")["items"][0]["category"] == "營收公告"
    assert read("1234")["status"] == "not_found"
    assert visits == ["TWSE", "TPEx"]


def test_partial_outage_and_invalid_payload_are_not_empty_feeds(sources):
    rows, _ = sources
    rows["TWSE"] = URLError("offline")
    report = read("2330")
    assert report["status"] == "partial" and report["missing_markets"] == ["TWSE"]
    assert set(report["fetched_at"]) == {"TPEx"} and report["items"] == []
    filings._CACHE.clear()
    rows["TPEx"] = [{"Code": "3489", "主旨": "主旨", "發言日期": "1150230"}]
    failed = read()
    assert failed["status"] == "unavailable" and failed["as_of"] is None
    assert not failed["items"]


def test_timeout_does_not_make_old_data_current(sources):
    rows, visits = sources
    assert len(read()["items"]) == 2
    for market, (_, stamp, items) in list(filings._CACHE.items()):
        filings._CACHE[market] = (filings.time.monotonic() - 181, stamp, items)
        rows[market] = TimeoutError()
    assert read()["items"] == [] and len(visits) == 4


def test_no_realtime_calls_or_cached_news_on_frozen_desk(sources, monkeypatch):
    from api.services import terminal_lakehouse_service as lakehouse

    _, visits = sources
    read()
    monkeypatch.setattr(terminal, "FROZEN_DEMO", True)
    monkeypatch.setattr(realtime_twse, "FROZEN_DEMO", True)
    monkeypatch.setattr(realtime_twse, "_cached_quote", lambda *a: pytest.fail("Unexpected live quote"))
    result = read()
    assert result["items"] == [] and result["status"] == "not_in_snapshot"
    assert result["as_of"] is None and visits == ["TWSE", "TPEx"]
    assert realtime_twse.get_realtime_index() is realtime_twse.get_realtime_tpex() is None
    monkeypatch.setattr(lakehouse, "FROZEN_DEMO", True)
    monkeypatch.setattr(lakehouse.TerminalLakehouseService, "_shm_ring_buffer", object())
    assert lakehouse.TerminalLakehouseService.get_shm_ring_buffer() is None
    book = json.loads(terminal.get_terminal_orderbook_route("2330").body)
    assert book["status"] == "DATA_UNAVAILABLE" and book["frozen"] and not book["available"]
    assert book["bids"] == book["asks"] == book["recent_trades"] == []


def test_valid_empty_is_distinct_from_missing_and_invalid_limit(sources):
    rows, visits = sources
    rows["TWSE"] = rows["TPEx"] = []
    for limit in (0, -1, 501):
        with pytest.raises(terminal.HTTPException) as err:
            read(limit=limit)
        assert err.value.status_code == 422
    assert not visits
    assert read()["status"] == "empty"
    assert read()["items"] == [] and visits == ["TWSE", "TPEx"]


def test_reading_diagnostics_never_creates_a_publisher_or_ring(monkeypatch):
    from api.services.terminal_lakehouse_service import TerminalLakehouseService
    from core.streaming_ipc_gateway import StreamingIPCGateway

    monkeypatch.setattr(terminal, "FROZEN_DEMO", False)
    monkeypatch.setattr(StreamingIPCGateway, "_INSTANCE", None)
    monkeypatch.setattr(TerminalLakehouseService, "_shm_ring_buffer", None)
    monkeypatch.setattr(StreamingIPCGateway, "get_instance", lambda: pytest.fail("Started a publisher"))
    monkeypatch.setattr(TerminalLakehouseService, "get_shm_ring_buffer", lambda: pytest.fail("Created a ring"))
    result = json.loads(terminal.get_terminal_gateway_metrics_route().body)
    assert result == {"status": "UNAVAILABLE", "metrics": None}
    assert TerminalLakehouseService.get_shm_metrics()["status"] == "UNAVAILABLE"
    gateway = StreamingIPCGateway(use_zmq=False, buffer_capacity=32, enable_shm=False)
    try:
        monkeypatch.setattr(StreamingIPCGateway, "_INSTANCE", gateway)
        metrics = json.loads(terminal.get_terminal_gateway_metrics_route().body)
        assert metrics["status"] == "success" and metrics["metrics"]["total_published"] == 0
        monkeypatch.setattr(terminal, "FROZEN_DEMO", True)
        assert json.loads(terminal.get_terminal_gateway_metrics_route().body)["metrics"] is None
    finally:
        gateway.close()
