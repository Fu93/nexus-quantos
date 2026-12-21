# -*- coding: utf-8 -*-
"""
tests/test_terminal_margin_data_unavailable.py
================================================================================
2026-10-21 P0 (live audit): switching the terminal to 00631L made
GET /api/terminal/margin_profile/00631L return HTTP 500. The frontend loaders at
the time did `if (!res.ok) return;`, so the MARGIN tile kept 2330's numbers
(MMR 196.7%, price $2405, $2037.28) under the new symbol badge.

Cause: the route turned "no verifiable OHLCV for this listed symbol" into a 500,
i.e. a transport failure with no machine-readable reason. Every other terminal
route documents that state as 200 `DATA_UNAVAILABLE` (see
api/services/terminal_symbol_guard.py).

This file pins the backend half of the contract: identified symbol + missing
market data is DATA_UNAVAILABLE, never 500, and never a fabricated ladder.
"""
import pytest
from fastapi.testclient import TestClient

from app import app


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def test_missing_ohlcv_is_data_unavailable_not_500(client, monkeypatch):
    """00631L: the exact audit repro (three-tier data router raises)."""
    from core.data_router import DataRouter

    def _boom(self, code):
        raise RuntimeError(f"三級資料路由皆不可用 ({code})")

    monkeypatch.setattr(DataRouter, "get_ohlcv", _boom)

    r = client.get("/api/terminal/margin_profile/00631L")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "DATA_UNAVAILABLE"
    assert body["available"] is False
    assert body["reason"] == "MARGIN_DATA_UNAVAILABLE"
    assert body["code"] == "00631L"
    # A refusal payload must not look like a computed ladder.
    assert "ladder" not in body
    assert "mmr_pct" not in body
    assert "current_price" not in body


def test_unknown_margin_symbol_is_still_a_symbol_refusal(client):
    """The path gate keeps precedence: 9999 is not a data outage, it is unknown."""
    r = client.get("/api/terminal/margin_profile/9999")
    assert r.status_code == 404
    body = r.json()
    assert body["reason"] == "SYMBOL_NOT_IDENTIFIED"
    assert "ladder" not in body
