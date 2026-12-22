# -*- coding: utf-8 -*-
"""AUDIT 殘餘假數據項負面測試 (A-10~A-13, A-15, A-21, A-22).

這些測試刻意在「資料缺失」時斷言輸出為明確不可用，而不是中性分數 / 0% / 5 檔硬編碼。
"""
import os
import sqlite3


def _make_inst_db(path, tdcc_rows, quote_rows):
    """建立最小 institutional.db（tdcc_distribution + daily_quotes）。"""
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE tdcc_distribution ("
        "date TEXT, stock_id TEXT, total_shares INTEGER, "
        "PRIMARY KEY (date, stock_id))"
    )
    conn.execute(
        "CREATE TABLE daily_quotes ("
        "code TEXT, date TEXT, close REAL, PRIMARY KEY (code, date))"
    )
    conn.executemany(
        "INSERT INTO tdcc_distribution (date, stock_id, total_shares) VALUES (?, ?, ?)",
        tdcc_rows,
    )
    conn.executemany(
        "INSERT INTO daily_quotes (code, date, close) VALUES (?, ?, ?)",
        quote_rows,
    )
    conn.commit()
    conn.close()


def test_mega_cap_symbols_come_from_real_market_cap_not_a_hardcoded_list(tmp_path):
    """A-13: 權值股排序必須由真實市值（TDCC 股數 × 收盤價）決定。"""
    from core.market_breadth_engine import get_mega_cap_contribution

    db = tmp_path / "inst.db"
    # 市值：2330 = 2,000,000 張 × 1000 × 100 = 2000 億；2454 = 1,000,000 × 1000 × 500 = 5000 億
    #       2317 =   500,000 × 1000 ×  50 =  250 億
    tdcc = [
        ("2026-09-24", "2330", 2_000_000),
        ("2026-09-24", "2454", 1_000_000),
        ("2026-09-24", "2317", 500_000),
        ("2026-09-24", "0050", 9_999_999),  # ETF：代碼 0 開頭，不得進個股權值排名
    ]
    quotes = [
        ("2330", "2026-10-02", 100.0), ("2330", "2026-10-05", 103.0),
        ("2454", "2026-10-02", 480.0), ("2454", "2026-10-05", 500.0),
        ("2317", "2026-10-02", 49.0),  ("2317", "2026-10-05", 50.0),
        ("0050", "2026-10-02", 115.0), ("0050", "2026-10-05", 116.0),
    ]
    _make_inst_db(db, tdcc, quotes)

    res = get_mega_cap_contribution(db_path=str(db), top_n=3)

    assert res["available"] is True
    assert res["mega_cap_symbols"] == ["2454", "2330", "2317"]
    assert "0050" not in res["mega_cap_symbols"]
    assert res["detail"]["2454"] == round((500.0 - 480.0) / 480.0 * 100.0, 2)
    assert res["tsmc_chg"] == round((103.0 - 100.0) / 100.0 * 100.0, 2)


def test_mega_cap_missing_db_is_unavailable_not_zero_percent(tmp_path):
    """A-13: 沒有 TDCC/行情時必須回不可用，不得把 0.0 當漲跌幅。"""
    from core.market_breadth_engine import get_mega_cap_contribution, get_tsmc_latest_change

    db = tmp_path / "empty.db"
    sqlite3.connect(str(db)).close()

    res = get_mega_cap_contribution(db_path=str(db))

    assert res["available"] is False
    assert res["reason"]
    assert res["tsmc_chg"] is None
    assert res["avg_mega_chg"] is None
    assert res["detail"] == {}
    assert get_tsmc_latest_change(db_path=str(db)) is None


def test_mega_cap_single_quote_is_excluded_not_zero_change(tmp_path):
    """A-13: 只有一筆收盤價的個股不得記為 0% 漲跌。"""
    from core.market_breadth_engine import get_mega_cap_contribution

    db = tmp_path / "inst.db"
    # 使用無本地快取的代碼，避免 DataProvider 備援真的補到歷史而讓本測試失真。
    codes = ("2330", "9991", "9992", "9993", "9994")
    tdcc = [("2026-09-24", code, 1_000_000) for code in codes]
    quotes = []
    for code in codes[:-1]:
        quotes += [(code, "2026-10-02", 100.0), (code, "2026-10-05", 101.0)]
    quotes.append(("9994", "2026-10-05", 200.0))  # 僅一筆，無法算漲跌
    _make_inst_db(db, tdcc, quotes)

    res = get_mega_cap_contribution(db_path=str(db), top_n=5)

    assert "9994" in res["insufficient_history"]
    assert "9994" not in res["detail"]


def test_staged_entry_without_atr_flags_unavailable_and_does_not_fake_volatility():
    """A-11: 缺 ATR 時不得用進場區寬度冒充波動度。"""
    from core.signals import DecisionCard, MarketRegime, MarketType
    from core.staged_entry import apply_staged_entry

    def _card(raw_data):
        return DecisionCard(
            symbol="2330 台積電",
            market=MarketType.TW_STOCK,
            regime=MarketRegime.RANGE,
            action="回踩進場",
            confidence=50.0,
            price=105.0,
            entry_range=(100.0, 110.0),
            stop_loss=96.0,
            take_profit=121.0,
            rr_ratio=None,
            raw_data=raw_data,
        )

    no_atr = apply_staged_entry(_card({}))
    assert no_atr.staged_entry["atr"] is None
    assert no_atr.staged_entry["atr_source"] == "UNAVAILABLE"
    assert no_atr.staged_entry["tier1"]["target_price"] == 110.0

    with_atr = apply_staged_entry(_card({"atr": 20.0}))
    assert with_atr.staged_entry["atr"] == 20.0
    assert with_atr.staged_entry["atr_source"] == "card.raw_data"
    assert with_atr.staged_entry["tier1"]["target_price"] == 109.0


def test_synth_decision_insufficient_history_returns_no_score():
    """A-10: 資料不足時不得以 50 分中性值合成一個看起來正常的總分。"""
    import synth_decision as sd

    res = sd.synthesize([1.0] * 10, [1.0] * 10, [1.0] * 10, [1.0] * 10, [1000] * 10, code="TEST")

    assert res["score"] is None
    assert res["score_available"] is False
    assert res["is_complete"] is False
    assert len(res["unavailable"]) == 6
    assert all(score is None for _, score, _ in res["detail"])


def test_macro_params_marks_static_anchor_and_benchmark_date(monkeypatch, tmp_path):
    """A-21: 靜態錨點可接受，但輸出必須帶基準日與「是否仍為靜態」旗標。"""
    import core.macro_params as mp

    monkeypatch.delenv("MACRO_RF", raising=False)
    monkeypatch.delenv("MACRO_ERP", raising=False)
    monkeypatch.delenv("MACRO_PE_CURRENT", raising=False)
    monkeypatch.setattr(mp, "OVERRIDES_FILE", str(tmp_path / "none.json"))
    monkeypatch.setattr(mp, "PE_STATE_FILE", str(tmp_path / "none_pe.json"))
    # 模組層常數在 import 時可能已被外部環境覆寫；本測試只驗證「錨點」語意。
    monkeypatch.setattr(mp, "RISK_FREE_RATE", 0.016)
    monkeypatch.setattr(mp, "ERP_TW", 0.055)

    params = mp.get_macro_params()

    assert params["anchor_date"] == mp.LAST_UPDATED
    assert params["is_static_anchor"] is True
    assert params["rf_source"] == "anchor"


def test_legacy_vip_html_removed_and_zero_external_cdn():
    """Legacy vip.html 已整併入 React SPA (Execution)，前端不得殘留未鎖定 CDN。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    assert not os.path.exists(os.path.join(root, "frontend", "vip.html"))
    with open(os.path.join(root, "frontend", "terminal.html"), "r", encoding="utf-8") as f:
        html = f.read()
    assert "unpkg.com" not in html
    assert "cdn.jsdelivr.net" not in html
