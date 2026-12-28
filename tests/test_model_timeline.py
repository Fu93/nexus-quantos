"""A model, a quote and a financial snapshot each have an availability date."""
import hashlib
import json

import pandas as pd
import pytest

from core.db_helper import db_session
from taiwan_strategy.ml import alpha_model


def test_warmup_can_precede_factors_but_invalid_schema_still_warns(tmp_path, caplog):
    from taiwan_strategy import facade

    path = tmp_path / "new.db"
    with db_session(path) as db:
        db.execute("CREATE TABLE unrelated (id)")
    assert facade._session_factors(path, "2026-03-02") == {}
    assert "No factor snapshot" not in caplog.text
    with db_session(path) as db:
        db.execute("CREATE TABLE factor_snapshots (stock_id)")
    assert facade._session_factors(path, "2026-03-02") == {}
    assert "No factor snapshot for 2026-03-02 (OperationalError)" in caplog.text


def test_snapshot_cache_cannot_cross_workspaces_or_dates(tmp_path, monkeypatch):
    from taiwan_strategy import facade

    day = "2026-03-02"
    first, second = (tmp_path / name for name in ("first.db", "second.db"))
    assert facade._session_factors(first, day) == {} and not first.exists()
    with db_session(first) as db:
        db.execute("CREATE TABLE factor_snapshots (date, stock_id, eps_q)")
        db.executemany("INSERT INTO factor_snapshots VALUES (?,?,?)",
                       [(day, "2330", 3.2), ("2026-04-01", "2330", 5.6)])
    with db_session(second) as db:
        db.execute("CREATE TABLE unrelated (id)")
    monkeypatch.setattr(facade, "STRATEGY_DB_PATH", first)
    assert facade._session_factors(first, day)["2330"]["eps_q"] == 3.2
    assert facade._session_factors(second, day) == {}
    assert facade._session_factors(first, "2026-03-03") == {}
    with db_session(second) as db:
        db.execute("CREATE TABLE factor_snapshots (date, stock_id, eps_q)")
        db.execute("INSERT INTO factor_snapshots VALUES (?,?,?)", (day, "2330", 1.4))
    assert facade._session_factors(second, day)["2330"]["eps_q"] == 1.4
    assert facade._session_factors(first, day)["2330"]["eps_q"] == 3.2


def test_historical_fits_require_complete_labels_and_an_earlier_taipei_date():
    predictor = alpha_model.XGBoostAlphaModel()
    assert not predictor.available_for_session("2026-02-02")
    predictor.model = object()
    predictor.provenance = {"integrity_ok": True, "trained_at_utc": "2026-02-02T16:30:00Z"}
    assert not predictor.available_for_session("2026-02-04")
    predictor.provenance["label_end"] = "2026-01-30"
    assert not predictor.available_for_session("2026-02-03")
    assert predictor.available_for_session("2026-02-04")
    predictor.provenance["label_end"] = "2026-02-09"
    assert not predictor.available_for_session("2026-02-10")
    predictor.provenance["trained_at_utc"] = "2026-02-11T12:00:00"
    assert not predictor.available_for_session("2026-02-12")


def test_changed_artifact_disables_inference_even_after_successful_load(monkeypatch, tmp_path):
    model_path = tmp_path / "example.json"
    model_path.write_text('{"test":1}', encoding="utf-8")
    info = tmp_path / "metadata.json"
    info.write_text(json.dumps({
        "model_sha256": hashlib.sha256(model_path.read_bytes()).hexdigest(),
        "trained_at_utc": "2025-12-18T09:01:02Z",
        "label_end": "2025-12-16",
    }), encoding="utf-8")
    monkeypatch.setattr(alpha_model, "MODEL_PATH", model_path)
    monkeypatch.setattr(alpha_model, "MODEL_META_PATH", info)
    monkeypatch.setattr(alpha_model, "_CAPABILITY_CACHE", {"key": None, "result": None})

    class Model:
        def load_model(self, path):
            assert path == str(model_path)

    class Library:
        XGBRegressor = Model

    monkeypatch.setattr(alpha_model, "xgb", Library)
    predictor = alpha_model.XGBoostAlphaModel()
    assert predictor.load() and predictor.available_for_session("2026-02-02")
    assert alpha_model.model_capability()["available"]
    info.write_text(json.dumps({"model_sha256": "0" * 64}), encoding="utf-8")
    assert not alpha_model.model_capability()["available"]
    assert not predictor.load() and predictor.model is None
    assert predictor.predict({"ret_5d": 0.0}) is None


@pytest.mark.parametrize("prediction", [float("nan"), float("inf"), -float("inf"), 0.0])
def test_no_implicit_neutral_score_from_missing_features_or_bad_output(prediction):
    predictor = alpha_model.XGBoostAlphaModel()

    class Model:
        def predict(self, frame: pd.DataFrame):
            assert frame["ret_5d"].iloc[0] == 0
            assert frame["fin_score"].isna().all()
            return [prediction]

    predictor.model = Model()
    assert predictor.predict({}) is None
    assert predictor.predict({"fin_score": None, "ret_5d": float("inf")}) is None
    value = predictor.predict({"ret_5d": 0.0})
    assert value == 50.0 if prediction == 0.0 else value is None
