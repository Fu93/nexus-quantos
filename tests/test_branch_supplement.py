import hashlib
import json
import zipfile

import pytest

from core import exchange_quotes, taiwan_board as board
from core import taiwan_branch_archive as archive
from core import taiwan_branch_supplement as extra

DAY = "2026-12-24"
CODE = "00415A"
BAR = dict(date=DAY, price=10, volume=2000, board="TSE")
LOTS = [["北", 2, 0], ["南", 0, 2]]


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setenv("QUANTOS_MARKET_DIR", str(tmp_path))
    monkeypatch.setattr(board, "FROZEN_DEMO", False)
    for flag in ("QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"):
        monkeypatch.delenv(flag, raising=False)
    for module in (archive, exchange_quotes):
        monkeypatch.setattr(module, "quote_day", lambda: DAY)
    with zipfile.ZipFile(tmp_path / "history-v1.zip", "w") as z:
        z.writestr(CODE, json.dumps({DAY: ["TSE", 10, 10, 10, 10, 2000]}))
    raw = extra.encode(CODE, DAY, extra.BOTH, "TSE", 2000, LOTS)
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(extra, "manifest", lambda: {CODE: {DAY: [extra.BOTH, digest]}})
    calls = []
    monkeypatch.setattr(extra, "_fetch", lambda url: calls.append(url) or b"sample")
    monkeypatch.setattr(extra, "direct", lambda raw, code, day, other: LOTS if other else [])
    return calls


def test_pinned_supplement(source, tmp_path):
    assert extra.sync()["saved"] == 1
    assert extra.sync()["reused"] == 1
    assert source == [extra.address(host, CODE, DAY) for host in extra.HOSTS]
    assert archive.covered(DAY, {CODE: BAR}) == {CODE}
    history = {"bars": [BAR]}
    assert archive.reports(CODE, history, set())[0]["rows"] == LOTS
    assert not archive.reports(CODE, history, {DAY})
    for changed in (dict(volume=3000), dict(board="OTC"), dict(price=None)):
        assert not extra.checked(tmp_path, CODE, DAY, {**BAR, **changed})
    (tmp_path / extra.DIRECTORY / f"{CODE}-{DAY}.json").write_bytes(b"[]")
    assert not archive.covered(DAY, {CODE: BAR})
    assert not archive.reports(CODE, history, set())


def test_reject_changed_or_throttled(source, tmp_path, monkeypatch):
    monkeypatch.setattr(extra, "direct", lambda *args: LOTS[::-1])
    assert extra.sync()["failed"] == 1
    assert not extra.checked(tmp_path, CODE, DAY, BAR)

    def limited(url):
        raise PermissionError

    monkeypatch.setattr(extra, "_fetch", limited)
    assert extra.sync()["rateLimited"]
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    with pytest.raises(ValueError):
        extra.sync()


def test_published_pair():
    fields = "stock_code,trade_date,date,side,rank,broker_id,broker_name,buy_vol,sell_vol,net_vol,pct"
    rows = [f"0052,{DAY},12/24,{side},{i},{side}{i},Branch{side}{i},{amount},1"
            for side, amount in [("buy", "2,0,2"), ("sell", "0,2,-2")] for i in range(1, 16)]
    raw = "\n".join([fields] + rows).encode()
    assert len(extra.daily(raw, DAY, {"0052"})["0052"]) == 30
    assert not extra.daily(raw.rsplit(b"\n", 1)[0], DAY, {"0052"})
    assert not extra.daily(raw.replace(b"12/24", b"12/23"), DAY, {"0052"})
    assert not extra.daily(raw.replace(b"0,2,-2", b"0,2,-1"), DAY, {"0052"})
