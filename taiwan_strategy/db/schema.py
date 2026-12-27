"""
資料庫 Schema 定義
===================
定義 v5.0 所有資料表的結構，統一集中管理。
"""

TABLE_SCHEMAS = {
    # === 股票基本資訊 ===
    "stocks": """
        CREATE TABLE IF NOT EXISTS stocks (
            stock_id TEXT PRIMARY KEY,
            stock_name TEXT,
            market TEXT,
            industry_category TEXT,
            listing_date TEXT,
            is_active INTEGER DEFAULT 1
        )
    """,

    # === 每日價格 ===
    "daily_prices": """
        CREATE TABLE IF NOT EXISTS daily_prices (
            stock_id TEXT,
            date TEXT,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            volume REAL,
            turnover_value REAL,
            PRIMARY KEY (stock_id, date)
        )
    """,

    # === 因子快照 (每次掃描儲存) ===
    "factor_snapshots": """
        CREATE TABLE IF NOT EXISTS factor_snapshots (
            stock_id TEXT,
            date TEXT,
            close REAL,
            rsi REAL,
            adx REAL,
            atr_percentile REAL,
            ema_trend TEXT,
            weekly_trend TEXT,
            rev_yoy REAL,
            eps_q REAL,
            gross_margin REAL,
            debt_ratio REAL,
            foreign_net_positive INTEGER,
            pe_percentile REAL,
            pb_percentile REAL,
            rs_20d REAL,
            rs_60d REAL,
            fundamental_score REAL,
            confidence REAL,
            confidence_effective REAL,
            regime TEXT,
            strategy_version TEXT,
            params_version TEXT,
            data_completeness REAL,
            roa REAL,
            roe REAL,
            dupont_npm REAL,
            dupont_ato REAL,
            dupont_em REAL,
            dso REAL,
            dio REAL,
            dpo REAL,
            ccc REAL,
            ocf_to_ni REAL,
            ocf_to_assets REAL,
            lorentzian_pred REAL,
            PRIMARY KEY (stock_id, date)
        )
    """,

    # === 訊號記錄 ===
    "signals": """
        CREATE TABLE IF NOT EXISTS signals (
            signal_id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_id TEXT,
            signal_date TEXT,
            period TEXT,
            direction INTEGER,
            fundamental_score REAL,
            confidence REAL,
            confidence_effective REAL,
            entry_price REAL,
            stop_multiplier REAL,
            max_hold_days INTEGER,
            regime_at_entry TEXT,
            valuation_position TEXT,
            weekly_trend TEXT,
            strategy_version TEXT,
            params_version TEXT,
            as_of_date TEXT
        )
    """,

    # === 持倉記錄 ===
    "positions": """
        CREATE TABLE IF NOT EXISTS positions (
            position_id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_id TEXT,
            entry_date TEXT,
            entry_price REAL,
            quantity INTEGER,
            position_value REAL,
            risk_budget REAL,
            stop_price REAL,
            trailing_stop_price REAL,
            status TEXT,
            exit_date TEXT,
            exit_price REAL,
            pnl_pct REAL,
            exit_reason TEXT
        )
    """,

    # === Pipeline 執行記錄 ===
    "pipeline_runs": """
        CREATE TABLE IF NOT EXISTS pipeline_runs (
            run_id TEXT PRIMARY KEY,
            run_date TEXT,
            started_at TEXT,
            finished_at TEXT,
            status TEXT,
            stage TEXT,
            universe_size INTEGER,
            regime TEXT,
            signal_count INTEGER,
            blocked_count INTEGER,
            data_completeness REAL,
            error_message TEXT
        )
    """,

    # === 回測記錄 ===
    "backtest_runs": """
        CREATE TABLE IF NOT EXISTS backtest_runs (
            backtest_id TEXT PRIMARY KEY,
            strategy_version TEXT,
            params_version TEXT,
            universe TEXT,
            start_date TEXT,
            end_date TEXT,
            entry_mode TEXT,
            fee_rate REAL,
            slippage REAL,
            max_positions INTEGER,
            industry_limit REAL,
            total_trades INTEGER,
            win_rate REAL,
            profit_factor REAL,
            total_pnl_pct REAL,
            max_drawdown_pct REAL,
            sharpe REAL,
            calmar REAL,
            created_at TEXT
        )
    """,

    # === 舊版相容表 (從 v4.5) ===
    "finance_cache": """
        CREATE TABLE IF NOT EXISTS finance_cache (
            stock_id TEXT,
            date TEXT,
            rev_yoy REAL,
            eps_q REAL,
            eps_qq REAL,
            gross REAL,
            debt REAL,
            updated_date TEXT,
            PRIMARY KEY (stock_id, date)
        )
    """,

    "revenue_cache": """
        CREATE TABLE IF NOT EXISTS revenue_cache (
            stock_id TEXT,
            date TEXT,
            rev_yoy REAL,
            updated_date TEXT,
            PRIMARY KEY (stock_id, date)
        )
    """,

    "holders_cache": """
        CREATE TABLE IF NOT EXISTS holders_cache (
            stock_id TEXT,
            date TEXT,
            foreign_net_positive REAL,
            updated_date TEXT,
            PRIMARY KEY (stock_id, date)
        )
    """,

    "valuation_cache": """
        CREATE TABLE IF NOT EXISTS valuation_cache (
            stock_id TEXT PRIMARY KEY,
            latest_pe REAL,
            pct REAL,
            position TEXT,
            latest_pb REAL,
            pb_pct REAL,
            pb_position TEXT,
            updated_date TEXT
        )
    """,

    "trade_records": """
        CREATE TABLE IF NOT EXISTS trade_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT,
            stock_id TEXT,
            name TEXT,
            industry TEXT,
            fund_score REAL,
            confidence REAL,
            confidence_effective REAL,
            short INTEGER,
            mid INTEGER,
            long INTEGER,
            entry_price REAL,
            atr_at_entry REAL,
            stop_multiplier REAL,
            max_hold_days INTEGER,
            valuation_position TEXT,
            weekly_trend_at_entry TEXT,
            concentration_warning INTEGER,
            regime_at_entry TEXT,
            exit_date TEXT,
            exit_price REAL,
            pnl_pct REAL,
            exit_reason TEXT,
            quantity INTEGER,
            position_value REAL,
            risk_budget REAL,
            lgbm_conf REAL,
            xgb_conf REAL,
            lz_pred REAL
        )
    """,

    "paper_card_orders": """
        CREATE TABLE IF NOT EXISTS paper_card_orders (
            id INTEGER PRIMARY KEY,
            session TEXT NOT NULL,
            entry_day TEXT NOT NULL,
            stock_id TEXT NOT NULL,
            card_json TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('PENDING','CANCELLED','NOT_FILLED','FILLED')),
            reason TEXT,
            quantity INTEGER NOT NULL CHECK(quantity > 0),
            reserved_value REAL NOT NULL CHECK(reserved_value > 0),
            reserved_cash REAL NOT NULL CHECK(reserved_cash >= reserved_value),
            risk_at_stop REAL NOT NULL CHECK(risk_at_stop > 0),
            stop REAL NOT NULL CHECK(stop > 0),
            target REAL NOT NULL CHECK(target > stop),
            regime TEXT NOT NULL,
            max_sessions INTEGER NOT NULL CHECK(max_sessions > 0),
            trade_id INTEGER UNIQUE REFERENCES trade_records(id)
        )
    """,

    "paper_exit_legs": """
        CREATE TABLE IF NOT EXISTS paper_exit_legs (
            trade_id INTEGER NOT NULL REFERENCES trade_records(id),
            sequence INTEGER NOT NULL CHECK(sequence > 0),
            date TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK(quantity > 0),
            price REAL NOT NULL CHECK(price > 0),
            reason TEXT NOT NULL,
            PRIMARY KEY (trade_id, sequence)
        )
    """,

    "paper_account": """
        CREATE TABLE IF NOT EXISTS paper_account (
            id INTEGER PRIMARY KEY CHECK(id = 1),
            opened TEXT NOT NULL,
            initial_cash REAL NOT NULL CHECK(initial_cash > 0)
        )
    """,

    "portfolio_equity": """
        CREATE TABLE IF NOT EXISTS portfolio_equity (
            date TEXT PRIMARY KEY,
            cash REAL,
            market_value REAL,
            total_equity REAL,
            drawdown_pct REAL
        )
    """,
}


def get_schema(table_name: str) -> str:
    """回傳指定表的 CREATE 語句"""
    return TABLE_SCHEMAS.get(table_name, "")


SCHEMA_VERSION = "v5.0"