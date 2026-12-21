# -*- coding: utf-8 -*-
"""
tests/test_risk_pipeline_integration.py
整合測試：風控預算閉環、日常自動化管線新鮮度與委託送單零股精確度
"""
import pytest
from core.risk_budget import RiskBudgetEngine, PortfolioRiskBudgetGuard
from core.oms.router import PaperBrokerClient
from api.routers.terminal import TerminalOrderRequest, terminal_order_route

_PARK_SYMBOLS = ("1301", "1303", "1326", "2002", "2409", "2603")


def _park_cash(client: PaperBrokerClient, amount_twd: float, price: float = 100.0) -> None:
    """把現金停泊在多檔現貨，建立「現金不足、但單一標的曝險仍合規」的情境。

    台股 20% 單一標的上限以帳戶淨值計，故低現金與高淨值只能靠已持有現貨並存；
    每檔金額平均分攤，確保任一停泊部位都遠低於 20% 上限，不靠放寬風控。
    """
    per_symbol = amount_twd / len(_PARK_SYMBOLS)
    for sym in _PARK_SYMBOLS:
        shares = int(per_symbol // price)
        res = client.submit_order(symbol=sym, action="BUY", price=price, shares=shares)
        assert res["status"] == "FILLED", f"fixture parking failed for {sym}: {res}"


def test_risk_budget_odd_lot_precision():
    """驗證 RiskBudgetEngine 精確零股計算與 0.5% 風險預算"""
    # 帳戶淨值 1,000,000，進場價 1000，停損 980 (每股風險 20 元)
    # 0.5% 風險預算 = 5,000 元 -> 建議股數 = 5000 / 20 = 250 股
    plan = RiskBudgetEngine.calculate_position(
        capital=1_000_000.0,
        entry_price=1000.0,
        stop_price=980.0,
        risk_pct=0.005,
        max_position_pct=0.30,
        allow_odd_lot=True
    )
    assert plan.shares == 250
    assert plan.risk_amount == pytest.approx(5000.0)
    assert plan.invest_amount == pytest.approx(250_000.0)
    assert plan.is_odd_lot is True
    assert plan.is_blocked is False


def test_portfolio_exposure_guard():
    """驗證 50% 帳戶總曝險守衛不會被超額穿透"""
    # 帳戶 1,000,000，既有持倉 400,000 (40%)
    # 欲進場 200 股 @ 1000 元 = 200,000 元 -> 總額 600,000 (60%) > 50%
    # 可用曝險額度 = 500,000 - 400,000 = 100,000 元 -> 調整為 100 股
    res = PortfolioRiskBudgetGuard.evaluate_new_entry(
        account_equity=1_000_000.0,
        current_invested_capital=400_000.0,
        target_shares=200,
        entry_price=1000.0,
        max_total_exposure_pct=0.50
    )
    assert res.allowed is True
    assert res.adjusted_shares == 100
    assert res.projected_exposure_pct == pytest.approx(50.0)


def test_terminal_order_shares_forwarding():
    """驗證 Terminal 下單 API 精確透傳 shares 至 Broker Client"""
    client = PaperBrokerClient(initial_cash=2_000_000.0)
    req = TerminalOrderRequest(
        code="2330",
        action="BUY",
        price=1000.0,
        lots=0,
        shares=125, # 盤中零股 125 股
        order_type="LMT"
    )
    res = client.submit_order(
        code=req.code,
        action=req.action,
        price=req.price,
        lots=req.lots,
        shares=req.shares,
        order_type=req.order_type
    )
    assert res.get("status") in ["SUCCESS", "FILLED"]
    assert res.get("quantity") == 125
    assert res.get("filled_quantity") == 125


def test_short_selling_round_lot_and_margin_gate():
    """驗證台股放空微觀結構：法定禁止零股放空與 90% 保證金鎖定"""
    # 1. 驗證零股放空被風控閘門直接攔截
    # 資本 3.6M：500 股 @1000 = 50 萬 (13.9% 淨值) 先通過 20% 單票上限，
    #   才會走到零股法規檢查；1M 資本會讓它先被 POSITION_LIMIT_EXCEEDED 攔下，測不到 ODD_LOT。
    client = PaperBrokerClient(initial_cash=3_600_000.0)
    res_odd = client.submit_order(
        symbol="2330",
        action="SHORT_SELL",
        price=1000.0,
        shares=500, # 非 1000 股整張
        order_type="LMT"
    )
    assert res_odd.get("status") == "REJECTED"
    assert "ODD_LOT_SHORT_PROHIBITED" in res_odd.get("error_reason", "")

    # 2. 驗證整張放空 (1,000 股 @ 1000 元 = 100 萬 Notional)
    # 需 90% 保證金 (90 萬) + 稅費。若現金僅 50 萬應因保證金不足被拒。
    #   淨值須 > 500 萬才能讓 100 萬名目通過 20% 單票上限，故資本 5.4M 並停泊 4.9M，
    #   留下約 49.6 萬現金；此時保證金檢查 (903,855 > 496,211) 才是實際攔截原因。
    poor_client = PaperBrokerClient(initial_cash=5_400_000.0)
    _park_cash(poor_client, 4_900_000.0)
    res_poor = poor_client.submit_order(
        symbol="2330",
        action="SHORT_SELL",
        price=1000.0,
        shares=1000,
        order_type="LMT"
    )
    assert res_poor.get("status") == "REJECTED"
    assert "INSUFFICIENT_MARGIN" in res_poor.get("error_reason", "")

    # 3. 驗證現金充足時成功放空並扣除 90 萬保證金 + 證交稅
    #   淨值需 > 500 萬才能讓 100 萬名目通過 20% 單票上限；資本 5.1M 並停泊 3.1M 後
    #   可用現金約 199.8 萬，放空後現金約 109.4 萬 (仍 < 110 萬，證明保證金確實被扣)。
    rich_client = PaperBrokerClient(initial_cash=5_100_000.0)
    _park_cash(rich_client, 3_100_000.0)
    cash_before_short = rich_client.cash
    res_ok = rich_client.submit_order(
        symbol="2330",
        action="SHORT_SELL",
        price=1000.0,
        shares=1000,
        order_type="LMT"
    )
    assert res_ok.get("status") == "FILLED"
    pos = rich_client.positions.get("2330")
    assert pos is not None
    assert pos["side"] == "SHORT"
    assert pos["margin_deposit"] == 900_000.0
    # 現金應扣除保證金 90 萬 + 證交稅 3,000 + 佣金
    assert rich_client.cash < 1_100_000.0

    # 4. 驗證買進回補 (BUY_TO_COVER) 釋放保證金並結算空頭損益
    # 股價跌至 950 元回補 -> 獲利 (1000 - 950) * 1000 = 50,000 元 (扣回補手續費)
    res_cover = rich_client.submit_order(
        symbol="2330",
        action="BUY_TO_COVER",
        price=950.0,
        shares=1000,
        order_type="LMT"
    )
    assert res_cover.get("status") == "FILLED"
    assert "2330" not in rich_client.positions # 部位平倉消除
    # 淨已實現損益 = 價差 50,000 - 開倉證交稅 3,000 - 開倉手續費 855 - 回補手續費 812.25 = 45,332.75
    assert 45_000.0 < rich_client.realized_pnl_twd < 46_000.0
    assert abs((rich_client.cash - cash_before_short) - rich_client.realized_pnl_twd) < 0.05
    # 初始 200 萬 + 淨損益 (扣兩次交易稅費)
    assert rich_client.cash > 2_040_000.0


def test_realtime_entry_trigger_listener():
    """
    驗證 P2 盤中候選標的突破即時自動委託 (RealtimeEntryTriggerListener):
    1. 未穿透攻擊價時不擊發
    2. 過期報價 (>10s) 熔斷防禦
    3. 穿透攻擊價且量能達標時，自動組裝 Order 送交 OMS 並標記 is_triggered
    4. 高頻連環 Tick 防重入
    """
    from core.oms.defense_listener import RealtimeEntryTriggerListener
    from core.oms.router import PaperBrokerClient
    import time

    # 設置 3,000,000 元，20% 單票上限為 600,000 元，可完全容納 500 股 2330 (約 50.25 萬)
    client = PaperBrokerClient(initial_cash=3_000_000.0)
    listener = RealtimeEntryTriggerListener(broker_client=client)


    # 1. 註冊候選突破標的: 2330 突破 1005.0 買進 500 股
    cand = listener.register_candidate(
        symbol="2330",
        entry_trigger=1005.0,
        stop_price=990.0,
        suggested_shares=500,
        min_volume_pace=1.2
    )
    assert cand.symbol == "2330"
    assert not cand.is_triggered

    # 2. 未突破 (現價 1000.0) -> 不應擊發
    res_sub = listener.process_tick({
        "symbol": "2330",
        "price": 1000.0,
        "ask1": 1001.0,
        "vol_pace": 1.5,
        "timestamp_ns": time.time_ns()
    })
    assert res_sub is None
    assert not cand.is_triggered

    # 3. 突破但報價過期 (延遲 15 秒) -> 熔斷不擊發
    stale_ts = time.time_ns() - int(15 * 1e9)
    res_stale = listener.process_tick({
        "symbol": "2330",
        "price": 1006.0,
        "ask1": 1006.0,
        "vol_pace": 1.5,
        "timestamp_ns": stale_ts
    })
    assert res_stale is None
    assert not cand.is_triggered

    # 4. 突破但量能不足 (vol_pace 0.8 < 1.2) -> 不擊發
    res_low_vol = listener.process_tick({
        "symbol": "2330",
        "price": 1006.0,
        "ask1": 1006.0,
        "vol_pace": 0.8,
        "timestamp_ns": time.time_ns()
    })
    assert res_low_vol is None
    assert not cand.is_triggered

    # 5. 突破且量能達標 (現價 1006.0 >= 1005.0, vol_pace 1.3) -> 擊發買單
    res_fire = listener.process_tick({
        "symbol": "2330",
        "price": 1006.0,
        "ask1": 1006.0,
        "vol_pace": 1.3,
        "timestamp_ns": time.time_ns()
    })
    assert res_fire is not None
    assert res_fire["symbol"] == "2330"
    assert res_fire["shares"] == 500
    assert cand.is_triggered is True
    assert cand.order_id is not None
    assert "2330" in client.positions
    assert client.positions["2330"]["shares"] == 500

    # 6. 連續再次收到突破 Tick -> 防重入不重複下單
    res_duplicate = listener.process_tick({
        "symbol": "2330",
        "price": 1008.0,
        "ask1": 1008.0,
        "vol_pace": 2.0,
        "timestamp_ns": time.time_ns()
    })
    assert res_duplicate is None
    # 依然是 500 股，未被重複送單
    assert client.positions["2330"]["shares"] == 500

    telemetry = listener.get_telemetry()
    assert telemetry["total_entries_fired"] == 1
    assert telemetry["pending_count"] == 0
    assert telemetry["triggered_count"] == 1


def test_concurrent_capital_allocator_batch_race():
    """
    驗證 ConcurrentCapitalAllocator 多標的並發資金競態分配器：
    1. 高品質標的 (高 Rank IC, 高勝率) 獲得優先分配權 (Highest Quality First)
    2. 總曝險 50% 上限守衛
    3. 次優標的獲得動態降規部位分配 (Graceful Scaling)
    4. 平庸低分標的在資金/曝險滿額時被阻擋，防止資金逆向選擇
    5. 放空標的在剩餘額度不足 1000 股整張時禁止放空
    """
    from core.oms.capital_allocator import ConcurrentCapitalAllocator, AllocationCandidate
    from core.oms.order import OrderAction

    allocator = ConcurrentCapitalAllocator(
        max_total_exposure_pct=0.50,
        max_single_position_pct=0.20
    )

    # 帳戶總資產 1,000,000，50% 總曝險上限 = 500,000
    # 可用現金 500,000，目前已用曝險 0
    total_equity = 1_000_000.0
    cash = 500_000.0
    invested = 0.0

    # 4 筆候選進場標的，每檔原需求約 200,000 元 (20% 單票上限)
    cands = [
        # 標的 A: 平庸標的 (Rank IC 低, 勝率 50%)
        AllocationCandidate(
            symbol="A_MED",
            action=OrderAction.BUY,
            price=100.0,
            shares=2000, # 需求 200,000
            rank_ic=0.02,
            win_rate=0.50,
            reward_risk=1.5
        ),
        # 標的 B: 頂級標的 (Rank IC 0.28, 勝率 80%)
        AllocationCandidate(
            symbol="B_TOP",
            action=OrderAction.BUY,
            price=200.0,
            shares=1000, # 需求 200,000
            rank_ic=0.28,
            win_rate=0.80,
            reward_risk=3.0
        ),
        # 標的 C: 優質標的 (Rank IC 0.18, 勝率 70%)
        AllocationCandidate(
            symbol="C_GOOD",
            action=OrderAction.BUY,
            price=100.0,
            shares=2000, # 需求 200,000
            rank_ic=0.18,
            win_rate=0.70,
            reward_risk=2.5
        ),
        # 標的 D: 劣質標的 (Rank IC 0.0, 勝率 40%) - 股價 100.0，剩餘 72.93 元無法買入 1 股 (需 120 元)
        AllocationCandidate(
            symbol="D_POOR",
            action=OrderAction.BUY,
            price=100.0,
            shares=2000, # 需求 200,000
            rank_ic=0.00,
            win_rate=0.40,
            reward_risk=1.2
        )

    ]

    decisions = allocator.allocate_batch(
        candidates=cands,
        total_equity=total_equity,
        available_cash=cash,
        current_invested_capital=invested,
        allow_partial_scaling=True
    )

    dec_map = {d.symbol: d for d in decisions}

    # B_TOP 評分最高，排名 #1，獲得 100% 滿額 1,000 股 (200,000 元)
    assert dec_map["B_TOP"].priority_rank == 1
    assert dec_map["B_TOP"].allowed is True
    assert dec_map["B_TOP"].allocated_shares == 1000

    # C_GOOD 評分第二，排名 #2，獲得 100% 滿額 2,000 股 (200,000 元)
    assert dec_map["C_GOOD"].priority_rank == 2
    assert dec_map["C_GOOD"].allowed is True
    assert dec_map["C_GOOD"].allocated_shares == 2000

    # 此時累計分配 400,000，且已扣除前兩筆手續費 (約 342 元)，剩餘現金約 99,658 元
    # A_MED 排名 #3，原申請 2,000 股 (200,000 元)，被動態降規為 995 股 (含手續費共 99,585 元)
    assert dec_map["A_MED"].priority_rank == 3
    assert dec_map["A_MED"].allowed is True
    assert dec_map["A_MED"].allocated_shares == 995 # 降規配額 (精確現金守恆)
    assert dec_map["A_MED"].is_partially_scaled is True

    # D_POOR 排名 #4，總曝險 500,000 已全數耗盡，被阻擋
    assert dec_map["D_POOR"].priority_rank == 4
    assert dec_map["D_POOR"].allowed is False
    assert dec_map["D_POOR"].allocated_shares == 0
    assert "REJECT_CAPITAL_PREEMPTION" in dec_map["D_POOR"].rejection_reason


def test_realtime_entry_batch_race_preemption():
    """
    驗證 RealtimeEntryTriggerListener.process_batch_ticks 在開盤瞬間突發穿價時：
    1. 批次收集候選並依 Rank IC / 勝率排序擊發
    2. 資金不足時防止低分標的搶先送單
    """
    from core.oms.defense_listener import RealtimeEntryTriggerListener
    from core.oms.router import PaperBrokerClient
    import time

    # 資金 1,050,000 元，單票 20% 上限 21 萬，可容納 2330/2454 各 200 股 (~20.1 萬)。
    # 總曝險 50% 上限 52.5 萬 < 三檔合計 ~60.6 萬，故低分 1101 必須被降規，
    # 高分的 2330/2454 先取得滿額 (競態排程仍被實際觸發)。
    client = PaperBrokerClient(initial_cash=1_050_000.0)
    listener = RealtimeEntryTriggerListener(broker_client=client)

    # 掛載 3 檔標的
    listener.register_candidate(
        symbol="1101",
        entry_trigger=40.0,
        stop_price=38.0,
        suggested_shares=5000, # 20 萬
        rank_ic=0.01,
        win_rate=0.48
    )
    listener.register_candidate(
        symbol="2330",
        entry_trigger=1000.0,
        stop_price=980.0,
        suggested_shares=200, # 20 萬
        rank_ic=0.25,
        win_rate=0.78
    )
    listener.register_candidate(
        symbol="2454",
        entry_trigger=1000.0,
        stop_price=980.0,
        suggested_shares=200, # 20 萬
        rank_ic=0.20,
        win_rate=0.72
    )

    # 開盤瞬間 3 檔同時穿價
    ticks = [
        {"symbol": "1101", "price": 40.5, "ask1": 40.5, "vol_pace": 1.5, "timestamp_ns": time.time_ns()},
        {"symbol": "2330", "price": 1005.0, "ask1": 1005.0, "vol_pace": 1.5, "timestamp_ns": time.time_ns()},
        {"symbol": "2454", "price": 1005.0, "ask1": 1005.0, "vol_pace": 1.5, "timestamp_ns": time.time_ns()}
    ]

    records = listener.process_batch_ticks(ticks)

    # 成功擊發的標的必須包含高品質 2330 與 2454
    fired_syms = [r["symbol"] for r in records]
    assert "2330" in fired_syms
    assert "2454" in fired_syms
    # 2330 與 2454 優先獲得 200 股滿額配額
    assert client.positions["2330"]["shares"] == 200
    assert client.positions["2454"]["shares"] == 200

    # 1101 (Rank IC 最低) 被動態降規或排擠
    telemetry = listener.get_telemetry()
    assert telemetry["total_entries_fired"] >= 2



def test_router_submit_batch_orders_allocation():
    """
    驗證 PaperBrokerClient.submit_batch_orders 批次下單時之動態資金競態排程
    """
    from core.oms.router import PaperBrokerClient

    # 資本 1.05M：200 股 @1000 = 20 萬 ≤ 21 萬 (20% 單票上限)，最高分才可能成交；
    #   總曝險 50% = 52.5 萬 < 三筆合計 55 萬，第三名會被降規 (競態分配仍被觸發)。
    client = PaperBrokerClient(initial_cash=1_050_000.0)

    orders = [
        {"code": "2330", "action": "BUY", "price": 1000.0, "shares": 200, "rank_ic": 0.30, "win_rate": 0.80},
        {"code": "2317", "action": "BUY", "price": 150.0, "shares": 1000, "rank_ic": 0.05, "win_rate": 0.52},
        {"code": "2454", "action": "BUY", "price": 1000.0, "shares": 200, "rank_ic": 0.25, "win_rate": 0.75}
    ]

    results = client.submit_batch_orders(orders)
    assert len(results) == 3

    # 最高分 2330 必定為 rank 1
    top_order = next(r for r in results if r["symbol"] == "2330")
    assert top_order["priority_rank"] == 1
    assert top_order["status"] == "FILLED"


