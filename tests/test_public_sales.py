"""A time-and-sales page is a replaceable snapshot, never a stream cursor."""
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

from api.routers import market
from core import taiwan_board as board
from core import taiwan_sales as sales
from test_taiwan_stream import request

NOW = datetime(2026, 12, 24, 15, 0, tzinfo=ZoneInfo("Asia/Taipei"))


def page(*times):
    header = ''.join(f'<td>{s}</td>' for s in "時間 買進 賣出 成交價 漲跌 單量".split())
    data = ''.join(f'<tr><td>{t}</td><td></td><td></td><td>11.25</td><td></td><td>7</td></tr>' for t in times)
    return (f'<div id="SubMain" title="2330 Name"></div><td class="day L">2026/12/24 14:30:00</td>'
            f'<tr>{header}</tr><div id="TickHeight">{data}</div>').encode()


def doc(**kwargs):
    row = dict(ex="tse", ch="2330.tw", c="2330", d="20261224", t="13:33:00",
               v="18", z="-", tv="-", l="11", h="12",
               trade=dict(t="13:33:00", v=8, z="11.25"))
    row.update(kwargs)
    return dict(rtcode="0000", msgArray=[row])


def test_keep_identical_prints_drop_fixed_price():
    data = sales.parse_window(page("14:30:00", "13:33:00", "11:10:00", "11:10:00"), "2330", NOW)
    assert [r["time"] for r in data["rows"]] == ["13:33:00", "11:10:00", "11:10:00"]
    assert data["rows"][1] == data["rows"][2]
    assert sales.mis_match(doc(), "2330", "TSE", NOW)["lots"] == 8
    assert sales.mis_match(doc(trade=dict(t="11:10:00", v=1, z="11.3")), "2330", "TSE", NOW)["time"] == "11:10:00"


@pytest.mark.parametrize("raw", [
    page("14:30:00"), page("13:31:00"), page("11:00:00", "11:01:00"),
    page("11:00:00").replace(b"2330", b"2331"), page("11:00:00").replace(b"/24", b"/23"),
    page("11:00:00").replace(b">7<", b">0<"), page("11:00:00").replace("單量".encode(), b"total"),
    page(*["11:00:00"] * 301),
])
def test_bad_window(raw):
    with pytest.raises(ValueError):
        sales.parse_window(raw, "2330", NOW)


@pytest.mark.parametrize("overrides", [dict(ex="otc"), dict(c="2331"), dict(ch="2331.tw"),
    dict(v="7"), dict(h="10"), dict(d="20261223"), dict(trade=None),
    dict(z="11.25", tv="9"), dict(t="13:30:00"), dict(t="13:32:00")])
def test_wrong_match(overrides):
    assert sales.mis_match(doc(**overrides), "2330", "TSE", NOW) is None


def test_local_window_and_cooldown(monkeypatch):
    monkeypatch.setattr(board, "FROZEN_DEMO", False)
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.setattr(sales, "sales", sales.Sales())
    monkeypatch.setattr(sales, "market_now", lambda: NOW)
    monkeypatch.setattr(sales, "download", lambda *a, **kw: doc())
    calls = []
    monkeypatch.setattr(sales, "_fetch", lambda code: calls.append(code) or page("13:33:00"))
    monkeypatch.setattr(market, "_taiwan_universe", lambda: (None, None, [], {"2330": {"board": "TSE"}}))
    for _ in range(2):
        response = market.taiwan_sales(request(), "2330")
        assert json.loads(response.body)["comparison"] == "different"
        assert response.headers["Cache-Control"] == "no-store"
    with pytest.raises(ValueError, match="COOLDOWN"):
        sales.sales.read("2603", "TSE")
    with pytest.raises(HTTPException) as bad:
        market.taiwan_sales(request(), "2331")
    assert bad.value.status_code == 422
    with pytest.raises(HTTPException) as denied:
        market.taiwan_sales(request(origin="https://other.example"), "2330")
    assert denied.value.status_code == 403
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    with pytest.raises(HTTPException):
        market.taiwan_sales(request(), "2330")
    assert calls == ["2330"]


def test_market_observations_separate_daily_shares_from_regular_lots():
    from scripts.audit_mis_matches import observations

    def status(price, volume, *docs):
        items = {"2330": dict(board="TSE", price=price, volume=volume)}
        row, = observations(items, NOW.date(), docs, NOW)
        return row["status"]

    assert status(11.25, 18004, doc()) == "close_matched"
    assert status(11.25, 17999, doc()) == "different"
    assert status(11.26, 18000, doc()) == "different"
    assert status(11.25, 18000, doc(), doc()) == "unverified"
    assert status(None, 0) == "unverified"
    assert status(None, 251, doc(v="0", trade=None)) == "no_regular_match"


def test_independent_mis_fallback(monkeypatch):
    monkeypatch.setattr(sales, "offline", lambda: False)
    monkeypatch.setattr(sales, "market_now", lambda: NOW)
    monkeypatch.setattr(sales, "_fetch", lambda code: page("10:00:00", "10:00:01"))
    monkeypatch.setattr(sales, "download", lambda *a, **kw: doc())
    data = sales.Sales().read("2330", "TSE")
    assert data["rows"] == [] and data["source"] == "MIS" and data["mis"]["lots"] == 8
    monkeypatch.setattr(sales, "download", lambda *a, **kw: doc(trade=None, v="0"))
    data = sales.Sales().read("2330", "TSE")
    assert data["noRegularMatch"] and not data["mis"] and not data["rows"]
    with pytest.raises(ValueError):
        sales.Sales().read("2331", "TSE")
