"""Do not turn missing fields, adjusted prices or projection metadata into raw executions."""
from copy import deepcopy
from datetime import datetime, timezone
from io import BytesIO
import json
import math

import pytest

from core import data_router as dr
from pipelines import tw_technical as technical

DAYS = ["2026-01-05", "2026-01-06", "2026-01-07"]
DATA = dict(dates=DAYS, o=[100, 99, 103], h=[101, 102, 104], l=[99, 99, 102],
            c=[101, 101, 103], v=[7, 5, 4])
COLUMNS = ("dates", "o", "h", "l", "c", "v")


def columns(data):
    return tuple(data[k] for k in COLUMNS)


def clean(data):
    return dr.DataSanitizer.sanitize_ohlcv(*columns(data))


@pytest.fixture
def router(tmp_path, monkeypatch):
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    monkeypatch.setattr(dr, "FROZEN_DEMO", False)
    monkeypatch.setattr(dr, "TW_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(dr.DataRouter, "_instance", None)

    def unexpected(*args, **kwargs):
        pytest.fail("Offline requests must not consult a provider or a helper process")
    monkeypatch.setattr(dr.urllib.request, "urlopen", unexpected)
    monkeypatch.setattr(technical._subprocess, "run", unexpected)
    return dr.DataRouter()


def put(tmp_path, data, name="2330_TW.json"):
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize("field", ["o", "h", "l", "c", "v"])
@pytest.mark.parametrize("value", [None, math.nan, math.inf, -1, True, False, ""])
def test_drops_only_the_unobserved_or_corrupt_session(field, value):
    data = deepcopy(DATA)
    data[field][1] = value
    result = clean(data)
    assert result == tuple([DATA[key][0], DATA[key][2]] for key in COLUMNS)


@pytest.mark.parametrize("field,value", [("h", 100), ("l", 100), ("o", 105), ("c", 103),
                                         ("c", 0), ("h", 0), ("v", 4.25), ("v", 2**53)])
def test_never_expand_price_ranges_or_round_share_counts(field, value):
    data = deepcopy(DATA)
    data[field][1] = value
    assert clean(data)[0] == DAYS[::2]


@pytest.mark.parametrize("changes", [
    {"dates": DAYS[::-1]}, {"dates": [DAYS[0], DAYS[0], DAYS[2]]}, {"c": [10, 100]},
    {"dates": ["2026-02-30", *DAYS[1:]]}, {"v": None}, {"l": "999"}, {"dates": ["unknown", *DAYS[1:]]},
])
def test_ambiguous_positions_reject_the_batch(changes):
    assert clean({**DATA, **changes}) == ([], [], [], [], [], [])


def test_preserve_fine_prices_and_real_zero_volume():
    values = {**DATA, "o": ["100.1234", 99, 103], "v": ["7", 0, 4]}
    assert clean(values)[1][0] == 100.1234 and clean(values)[-1][1] == 0


@pytest.mark.parametrize("dates,closes", [
    (DAYS[::2], [50.5, 51.5]), (DAYS, [None, 50.5, 51.5]), (DAYS, [50.5, 0, 51.5]),
    (DAYS, [50.5, True, 51.5]), (DAYS, [50.5, math.inf, 51.5]), (DAYS, [50.5, 51.5]),
    (DAYS[::-1], [51.5, 50, 50.5]), ([DAYS[0], DAYS[0], DAYS[-1]], [50, 50.5, 51.5]),
])
def test_never_splice_adjusted_and_raw_tracks(router, tmp_path, monkeypatch, dates, closes):
    put(tmp_path, DATA)
    monkeypatch.setattr(router, "get_ohlcv_adj", lambda *a, **kw: (dates, closes))
    result = technical.fetch_ohlcv_dual("2330")
    assert result["adj_available"] is False
    for key in ("o", "h", "l", "c", "adj_factors"):
        assert result[key] == [None] * 3
    assert result["price"] == 103 and result["raw_c"] == DATA["c"]


def test_adjustments_use_exact_date_keys_and_preserve_board(router, tmp_path):
    put(tmp_path, {**DATA, "adj_factors": [0.5, 0.5, 1]}, "6116_TW.json")
    put(tmp_path, {**DATA, "adj_factors": [0.9, 0.9, 1]}, "6116_TWO.json")
    assert technical.fetch_ohlcv_adj("6116.TW") == (DAYS, [50.5, 50.5, 103])
    assert technical.fetch_ohlcv_adj("6116.TWO")[1] == pytest.approx([90.9, 90.9, 103])
    dual = technical.fetch_ohlcv_dual("6116.TW")
    assert dual["adj_available"] and dual["adj_factors"] == [0.5, 0.5, 1]
    assert dual["c"] == [50.5, 50.5, 103] and dual["o"] == [50, 49.5, 103]
    assert dual["raw_c"] == DATA["c"] and dual["raw_o"] == DATA["o"]


@pytest.mark.parametrize("factors", [[], [1], [1, 1, 1, 1], [1, None, 1], [1, 0, 1], [1, math.inf, 1]])
def test_misaligned_cache_factors_are_unavailable(router, tmp_path, factors):
    put(tmp_path, {**DATA, "adj_factors": factors})
    with pytest.raises(RuntimeError, match="UNAVAILABLE"):
        technical.fetch_ohlcv_adj("2330")
    assert not technical.fetch_ohlcv_dual("2330")["adj_available"]
    assert technical.fetch_ohlcv("2330") == columns(DATA)


@pytest.mark.parametrize("mode", ["QUANTOS_FROZEN_DEMO", "QUANTOS_OFFLINE"])
def test_offline_means_no_network_or_uv_even_on_failure(router, monkeypatch, mode):
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.setenv(mode, "1")
    for func in (technical.fetch_ohlcv, technical.fetch_ohlcv_adj, technical.fetch_ohlcv_dual,
                 technical._yf_fallback, router._fetch_secondary_with_backoff):
        with pytest.raises(RuntimeError):
            func("2330.TW", "1y")

def test_split_adjustment_is_scoped_to_the_archived_replay(router, tmp_path, monkeypatch):
    from scripts.seed_demo_snapshot import stage_inputs
    stage_inputs(tmp_path, bars_only=True)
    monkeypatch.setattr(dr, "TW_CACHE_DIR", str(tmp_path / "data/tw_cache"))
    monkeypatch.setattr(dr, "FROZEN_DEMO", True)
    path = tmp_path / "data/tw_cache/0052_TW.json"
    source = json.loads(path.read_text())
    assert source["price_basis"] == "post_split_units"
    dates, *_, close, volume = router.get_ohlcv("0052")
    assert dates == source["dates"] and close == source["c"] and volume == source["v"]
    source["adj_factors"] = [1.0] * len(dates)
    path.write_text(json.dumps(source))
    assert not router.get_ohlcv_dual("0052")["adj_available"]
    monkeypatch.setattr(dr, "FROZEN_DEMO", False)
    with pytest.raises(RuntimeError):
        router.get_ohlcv("0052")


@pytest.mark.parametrize("key", ["v", "o", "l", "h"])
def test_cache_readers_do_not_substitute_a_close_or_fill_volume(router, tmp_path, key):
    put(tmp_path, {k: v for k, v in DATA.items() if k != key})
    assert router._fetch_primary("2330", False) is None
    assert router._fetch_tertiary("2330", ".TW") is None
    with pytest.raises(RuntimeError):
        router.get_ohlcv("2330")


def test_successful_response_only_writes_validated_observations(router, tmp_path, monkeypatch):
    data = {**DATA, "h": [101, None, 104]}
    written = []
    monkeypatch.setenv("QUANTOS_OFFLINE", "0")
    monkeypatch.setattr(router, "_fetch_secondary_with_backoff", lambda *args: columns(data))
    monkeypatch.setattr(router, "_update_local_cache_async", lambda code, board, *bars: written.append(bars))
    result = router.get_ohlcv("2330.TW")
    assert written == [result] and result == clean(data)
    assert result[0] == DAYS[::2]
    bad = {**DATA, "c": [math.nan]*3}
    monkeypatch.setattr(router, "_fetch_secondary_with_backoff", lambda *args: columns(bad))
    with pytest.raises(RuntimeError):
        router.get_ohlcv("2330.TW")
    assert len(written) == 1


def test_cache_does_not_lose_rows_basis_or_verified_adjustments(router, tmp_path):
    code = "2330"
    assert router.write_local_cache(code, ".TW", *columns(DATA))
    path = tmp_path / "2330_TW.json"
    stored = json.loads(path.read_text())
    assert stored["volume_basis"] == "provider" and stored["volume_unit"] == "shares"
    assert stored["price_basis"] == "raw"
    for row in (tuple(col[1:] for col in columns(DATA)), columns({**DATA, "o": [99, None, 103]})):
        assert not router.write_local_cache(code, ".TW", *row)
        assert json.loads(path.read_text()) == stored
    for extra in ({"volume_basis": "exchange"}, {"adj_factors": [0.4, 0.5, 0.5]}):
        source = {**DATA, **extra}
        put(tmp_path, source)
        assert not router.write_local_cache(code, ".TW", *columns(DATA))
        assert json.loads(path.read_text()) == source


def response_for(data, *, symbol="2330.TW", adjusted=None):
    record = {
        "timestamp": [int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp()) for d in DAYS],
        "meta": {"symbol": symbol, "regularMarketPrice": 888.0},
        "indicators": {
            "quote": [{k: data[k[0]] for k in ("open", "high", "low", "close", "volume")}],
            "adjclose": [{"adjclose": adjusted}],
        },
    }
    return BytesIO(json.dumps({"chart": {"result": [record]}}).encode())


def test_provider_metadata_cannot_create_a_close_or_overwrite_a_complete_day(router, monkeypatch):
    monkeypatch.setenv("QUANTOS_OFFLINE", "0")
    monkeypatch.setattr(router, "_update_local_cache_async", lambda *args: None)
    monkeypatch.setattr(dr.urllib.request, "urlopen", lambda *a, **k: response_for(DATA))
    monkeypatch.setattr(dr, "_last_bar_is_forming", lambda days: False)
    assert router.get_ohlcv("2330.TW") == columns(DATA)
    missing = {**DATA, "c": [101, 101, None]}
    monkeypatch.setattr(dr.urllib.request, "urlopen", lambda *a, **k: response_for(missing))
    assert router.get_ohlcv("2330.TW")[0] == DAYS[:2]
    monkeypatch.setattr(dr, "_last_bar_is_forming", lambda days: True)
    monkeypatch.setattr(dr.urllib.request, "urlopen", lambda *a, **k: response_for(DATA))
    assert router.get_ohlcv("2330.TW") == tuple(col[:-1] for col in columns(DATA))


@pytest.mark.parametrize("adj,symbol", [
    ([50, None, 52], "2330.TW"), ([None, 52, 52], "2330.TW"), ([50, 51, 52], "2454.TW"),
])
def test_online_adjustment_does_not_fill_gaps_or_switch_symbols(router, monkeypatch, tmp_path, adj, symbol):
    monkeypatch.setenv("QUANTOS_OFFLINE", "0")
    monkeypatch.setattr(dr.urllib.request, "urlopen", lambda *a, **k: response_for(DATA, adjusted=adj, symbol=symbol))
    with pytest.raises(RuntimeError, match="ADJ_FACTORS"):
        router.get_ohlcv_adj("2330.TW")
    put(tmp_path, {**DATA, "adj_factors": [1, 1, 1]})
    assert router.get_ohlcv_adj("2330.TW") == (DAYS, DATA["c"])


def test_price_and_adjustment_routing_agree_on_market_and_day(router, monkeypatch):
    monkeypatch.setenv("QUANTOS_OFFLINE", "0")
    received = []

    def remote(request, **kwargs):
        received.append(request.full_url.split("/chart/")[1].split("?")[0])
        return response_for(DATA, symbol="00632R.TW", adjusted=[50.5, 50.5, 103])
    monkeypatch.setattr(router, "_update_local_cache_async", lambda *args: None)
    monkeypatch.setattr(dr.urllib.request, "urlopen", remote)
    dual = router.get_ohlcv_dual("00632R")
    assert received == ["00632R.TW"] * 2
    assert dual["adj_factors"] == [0.5, 0.5, 1.0]
    assert dr._chart_dates({"timestamp": [1704128400]}, "2330.TW") == ["2024-01-02"]
    with pytest.raises(ValueError):
        router.get_ohlcv("2330.TW/2454")


@pytest.mark.parametrize("bad", [
    {"symbol": "2454"}, {"sym": "2330.TWO"}, {"board": "TPEX"}, {"code": "TWII"},
    {"code": None}, {"sym": "2330.TW", "symbol": "2454.TW"}, {"board": "bad"}, {"adj_factor": .5},
])
def test_ticker_on_file_must_match_even_for_adjustments_and_rewrites(router, tmp_path, bad):
    from core.data_provider import UnifiedDataProvider

    assert UnifiedDataProvider._validated_history({**DATA, **bad}, "2330", ".TW") is None
    path = put(tmp_path, {**DATA, **bad})
    before = path.read_bytes()
    with pytest.raises(RuntimeError):
        router.get_ohlcv("2330.TW")
    assert not router.write_local_cache("2330", ".TW", *columns(DATA))
    assert path.read_bytes() == before
    put(tmp_path, {**DATA, **bad, "adj_factors": [1, 1, 1]})
    with pytest.raises(RuntimeError):
        router.get_ohlcv_adj("2330.TW")


def test_unknown_venue_and_non_raw_history_cannot_be_overwritten(router, tmp_path):
    with pytest.raises(ValueError):
        router.write_local_cache("2330", ".NASDAQ", *columns(DATA))
    assert not list(tmp_path.iterdir())
    for bad in [{"adjusted": True}, {"price_basis": "split"}, {"volume_unit": "lots"}]:
        path = put(tmp_path, {**DATA, **bad})
        original = path.read_bytes()
        assert not router.write_local_cache("2330", ".TW", *columns(DATA))
        assert path.read_bytes() == original


def test_identity_written_and_checked_for_equities_and_indices(router, tmp_path):
    for ticker, venue, filename, symbol in (
        ("2330", ".TW", "2330_TW.json", "2330.TW"),
        ("6488", ".TWO", "6488_TWO.json", "6488.TWO"),
        ("^TWII", "", "TWII_index.json", "^TWII"),
        ("TWOII", "", "TWOII_index.json", "^TWOII"),
    ):
        assert router.write_local_cache(ticker, venue, *columns(DATA))
        saved = json.loads((tmp_path / filename).read_text())
        assert saved["sym"] == symbol and router.get_ohlcv(symbol) == columns(DATA)
    put(tmp_path, {**DATA, "sym": "^TWII"}, "TWOII_index.json")
    with pytest.raises(RuntimeError):
        router.get_ohlcv("^TWOII")


def test_provider_revision_between_raw_and_adjusted_reads_rejects_adjustment(router, monkeypatch):
    monkeypatch.setenv("QUANTOS_OFFLINE", "0")
    monkeypatch.setattr(router, "_update_local_cache_async", lambda *args: None)
    replies = iter([response_for(DATA), response_for({**DATA, "c": [101, 100, 103]}, adjusted=[50, 50, 103])])
    monkeypatch.setattr(dr.urllib.request, "urlopen", lambda *a, **k: next(replies))
    result = router.get_ohlcv_dual("2330.TW")
    assert result["raw_c"] == DATA["c"] and not result["adj_available"]
    assert result["adj_factors"] == [None] * len(DAYS)


def test_replaced_cache_cannot_change_the_raw_track_between_reads(router, monkeypatch, tmp_path):
    put(tmp_path, {**DATA, "adj_factors": [1, 1, 1]})
    original = router.get_ohlcv

    def before_update(*args, **kwargs):
        before = original(*args, **kwargs)
        put(tmp_path, {**DATA, "c": [100, 101, 103], "adj_factors": [.5, .5, 1]})
        return before

    monkeypatch.setattr(router, "get_ohlcv", before_update)
    result = router.get_ohlcv_dual("2330")
    assert not result["adj_available"] and result["raw_c"] == DATA["c"]


def test_ambiguous_underlying_history_cannot_be_used_as_observed_prices(router, tmp_path):
    adjusted = {**DATA, "raw_c": DATA["c"], "c": [50.5, 50.5, 103], "adj_factors": [.5, .5, 1]}
    put(tmp_path, adjusted)
    with pytest.raises(RuntimeError):
        router.get_ohlcv("2330")
    put(tmp_path, {**adjusted, **{"raw_" + key: DATA[key] for key in "ohl"}})
    dual = router.get_ohlcv_dual("2330")
    assert dual["adj_available"] and dual["raw_c"] == DATA["c"]
    assert dual["c"] == adjusted["c"]
