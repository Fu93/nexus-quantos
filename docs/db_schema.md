# Nexus QuantOS SQLite Database Schema Reference (量化系統 SQLite 資料庫結構綱要手冊)

> **Overview (EN):** Authoritative DDL specification for all SQLite WAL databases used across Nexus QuantOS (`strategy.db` at repo root or `QUANTOS_STRATEGY_DB_PATH`, plus operational & market-data stores under `data/*.db`). All runtime connections are routed through `core/db_helper.py` (WAL mode, busy timeout, retry, read-only URI enforcement — zero raw `sqlite3.connect` calls).
>
> **總覽（繁中）：** 嚴格核對倉庫內所有正式 SQLite 資料表與視圖之結構綱要，供架構審計、數據工程與線上排障速查。

---

## 資料庫總覽 (Database Overview)

| 資料庫檔名 | 表格清單 (Tables) | 核心職責 | 更新頻率 |
|---|---|---|---|
| `strategy.db` (repo root / `QUANTOS_STRATEGY_DB_PATH`) | `stocks`, `daily_prices`, `factor_snapshots`, `signals`, `positions`, `pipeline_runs`, `backtest_runs`, `finance_cache`, `revenue_cache`, `holders_cache`, `valuation_cache`, `trade_records`, `portfolio_equity` | 核心策略訊號、T+1 回測/紙上交易帳本、持倉與因子快照 (共 13 表，由 `taiwan_strategy/db/schema.py` 定義；另有同目錄唯讀加速鏡像 `strategy_factor.duckdb`) | 盤後/回測 |
| `data/circuit_breaker.db` | `trade_pnl`, `breaker_events`, `breaker_mutes` | 帳戶級三道硬斷路器 (L1 單筆 5% / L2 日損 8% / L3 週損 12%) 實時損益帳本與熔斷紀錄 (`core/circuit_breaker.py`) | 盤中/交易即時 |
| `crypto_sig_hist.db` | `hist_scorestudy`, `hist_sig` | 加密策略歷史評分與訊號歸檔 | 盤中/盤後 |
| `crypto_signals.db` | `crypto_break_events`, `crypto_ethbtc_research`, `crypto_sig` | 本地量化數據存儲 | 盤中/盤後 |
| `institutional.db` | `daily_quotes`, `monthly_revenue`, `eps_quarterly`, `dividends`, `institutional_daily`, `sync_log`, `margin_daily`, `market_breadth_daily`, `market_breadth_unavailable`, `regulatory_status`, `taifex_macro_daily`, `taifex_options_daily`, `tdcc_distribution` | TWSE/TPEx/TAIFEX 法人、融券/借券、市場寬度、月營收、季 EPS、期權 OI 與集保大戶分佈 (13 表) | 盤後/週更 |
| `market_data.db` | `broker_branch_daily`, `institutional_daily`, `market` | 本地量化數據存儲 | 盤中/盤後 |
| `research_trend_end.db` | `pool_snapshot`, `trend_end_samples` | 本地量化數據存儲 | 盤中/盤後 |
| `run_history.db` | `run_history` | 本地量化數據存儲 | 盤中/盤後 |
| `signals.db` | `signals` | 本地量化數據存儲 | 盤中/盤後 |
| `universe.db` | `pool` | 本地量化數據存儲 | 盤中/盤後 |

---

## 詳細資料表綱要 (Table DDL Specifications)

### `strategy.db` (Repository Root or `QUANTOS_STRATEGY_DB_PATH`)

Core operational SQLite WAL database defined authoritatively in `taiwan_strategy/db/schema.py` (`SCHEMA_VERSION = "v5.0"`, 13 tables):
- Core Strategy & Execution: `stocks`, `daily_prices`, `factor_snapshots`, `signals`, `positions`, `pipeline_runs`, `backtest_runs`, `trade_records`, `portfolio_equity`
- Fundamental & Valuation Caches: `finance_cache`, `revenue_cache`, `holders_cache`, `valuation_cache`
- Read-only analytical DuckDB mirror: `strategy_factor.duckdb` (`taiwan_strategy/db/duckdb_store.py`, mirrors `factor_snapshots` for cross-sectional IC/IR scans).

### `data/circuit_breaker.db`

Account-level fail-closed circuit breaker ledger (`core/circuit_breaker.py`):

```sql
CREATE TABLE IF NOT EXISTS trade_pnl (
    id INTEGER PRIMARY KEY,
    timestamp TEXT,
    symbol TEXT,
    pnl_usdt REAL,
    pnl_pct REAL,
    equity REAL,
    trade_type TEXT,
    dedup_key TEXT
);

CREATE TABLE IF NOT EXISTS breaker_events (
    id INTEGER PRIMARY KEY,
    timestamp TEXT,
    level TEXT,
    trigger_value REAL,
    threshold REAL,
    action TEXT
);

CREATE TABLE IF NOT EXISTS breaker_mutes (
    level TEXT PRIMARY KEY,
    until_ts TEXT,
    note TEXT
);
```

### `crypto_sig_hist.db`

#### 資料表：`hist_scorestudy`

```sql
CREATE TABLE hist_scorestudy (
        ts TEXT,symbol TEXT,source TEXT,direction TEXT,regime TEXT,
        score REAL,short_score REAL,main_dir TEXT,
        entry_low REAL,entry_high REAL,stop REAL,target REAL,
        result TEXT,ret_pct REAL,rsi REAL,adx REAL,vote REAL,struct REAL,
        rsi4 REAL,vote4 REAL,longshort REAL,funding REAL,oi REAL, rule_ver TEXT DEFAULT 'sl1.5');
```

#### 資料表：`hist_sig`

```sql
CREATE TABLE hist_sig (
        ts TEXT,symbol TEXT,source TEXT,direction TEXT,regime TEXT,
        entry_low REAL,entry_high REAL,stop REAL,target REAL,
        result TEXT,ret_pct REAL,rsi REAL,adx REAL,vote REAL,struct REAL);
```

### `crypto_signals.db`

#### 資料表：`crypto_break_events`

```sql
CREATE TABLE crypto_break_events (
            ts TEXT, symbol TEXT, etype TEXT, UNIQUE(ts,symbol,etype));
```

#### 資料表：`crypto_ethbtc_research`

```sql
CREATE TABLE crypto_ethbtc_research(
  ts TEXT,
  symbol TEXT,
  score REAL,
  price REAL,
  entry_low REAL,
  entry_high REAL,
  liq_long REAL,
  liq_short REAL,
  funding REAL,
  regime TEXT,
  struct REAL,
  direction TEXT,
  stop,
  target,
  side_score,
  gen_ver TEXT,
  rsi REAL,
  adx REAL,
  vote REAL,
  longshort REAL,
  oi_chg REAL,
  rsi4 REAL,
  vote4 REAL
);
```

#### 資料表：`crypto_sig`

```sql
CREATE TABLE crypto_sig (
            ts TEXT, symbol TEXT, score REAL, price REAL, entry_low REAL,
            entry_high REAL, liq_long REAL, liq_short REAL, funding REAL, regime TEXT, struct REAL, direction TEXT, stop, target, side_score, gen_ver TEXT DEFAULT NULL, rsi REAL, adx REAL, vote REAL, longshort REAL, oi_chg REAL, rsi4 REAL, vote4 REAL, struct_confirm REAL, struct_reversal REAL, confirm_warn REAL);
```

### `institutional.db`

#### Table / 資料表：`daily_quotes` (`core/market_data_sync.py`)

```sql
CREATE TABLE IF NOT EXISTS daily_quotes (
    code TEXT NOT NULL,
    date TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    volume INTEGER,
    PRIMARY KEY (code, date)
);
```

#### Table / 資料表：`monthly_revenue` (`core/market_data_sync.py`)

```sql
CREATE TABLE IF NOT EXISTS monthly_revenue (
    code TEXT NOT NULL,
    year_month TEXT NOT NULL,
    revenue REAL,
    mom_pct REAL,
    yoy_pct REAL,
    PRIMARY KEY (code, year_month)
);
```

#### Table / 資料表：`eps_quarterly` (`core/market_data_sync.py`)

```sql
CREATE TABLE IF NOT EXISTS eps_quarterly (
    code TEXT NOT NULL,
    year INTEGER NOT NULL,
    season INTEGER NOT NULL,
    eps REAL,
    op_income REAL,
    non_op_income REAL,
    pre_tax_income REAL,
    eps_annualized REAL,
    PRIMARY KEY (code, year, season)
);
```

#### Table / 資料表：`dividends` (`core/market_data_sync.py`)

```sql
CREATE TABLE IF NOT EXISTS dividends (
    code TEXT NOT NULL,
    year INTEGER NOT NULL,
    cash_dividend REAL,
    stock_dividend REAL,
    record_date TEXT,
    ex_date TEXT,
    PRIMARY KEY (code, year)
);
```

#### Table / 資料表：`sync_log` (`core/market_data_sync.py`)

```sql
CREATE TABLE IF NOT EXISTS sync_log (
    task TEXT NOT NULL,
    last_sync TEXT NOT NULL,
    PRIMARY KEY (task)
);
```

#### 資料表：`institutional_daily`

```sql
CREATE TABLE institutional_daily (
                    trade_date TEXT,
                    code TEXT,
                    foreign_net INTEGER,
                    trust_net INTEGER,
                    dealer_net INTEGER,
                    total_net INTEGER,
                    fetched_at TEXT,
                    PRIMARY KEY (trade_date, code)
                );
```

#### 資料表：`margin_daily`

```sql
CREATE TABLE margin_daily (
            date TEXT NOT NULL,
            stock_id TEXT NOT NULL,
            stock_name TEXT,
            margin_buy INTEGER DEFAULT 0,
            margin_sell INTEGER DEFAULT 0,
            margin_cash_repay INTEGER DEFAULT 0,
            margin_balance INTEGER DEFAULT 0,
            margin_diff INTEGER DEFAULT 0,
            margin_limit INTEGER DEFAULT 0,
            margin_utilization REAL DEFAULT 0.0,
            short_buy INTEGER DEFAULT 0,
            short_sell INTEGER DEFAULT 0,
            short_stock_repay INTEGER DEFAULT 0,
            short_balance INTEGER DEFAULT 0,
            short_diff INTEGER DEFAULT 0,
            short_limit INTEGER DEFAULT 0,
            short_utilization REAL DEFAULT 0.0,
            short_margin_ratio REAL DEFAULT 0.0,
            sbl_balance INTEGER DEFAULT 0,
            sbl_diff INTEGER DEFAULT 0,
            sbl_sell INTEGER DEFAULT 0,
            market TEXT,
            updated_at TEXT, note TEXT DEFAULT '', sbl_limit INTEGER DEFAULT 0,
            PRIMARY KEY (date, stock_id)
        );
```

#### 資料表：`market_breadth_daily`

```sql
CREATE TABLE market_breadth_daily (
            date TEXT PRIMARY KEY,
            twse_advance INTEGER DEFAULT 0,
            twse_decline INTEGER DEFAULT 0,
            twse_flat INTEGER DEFAULT 0,
            twse_limit_up INTEGER DEFAULT 0,
            twse_limit_down INTEGER DEFAULT 0,
            tpex_advance INTEGER DEFAULT 0,
            tpex_decline INTEGER DEFAULT 0,
            tpex_flat INTEGER DEFAULT 0,
            total_advance INTEGER DEFAULT 0,
            total_decline INTEGER DEFAULT 0,
            adr_pct REAL DEFAULT 50.0,
            tsmc_change_pct REAL DEFAULT 0.0,
            is_tsmc_camouflage INTEGER DEFAULT 0,
            breadth_regime TEXT DEFAULT 'BREADTH_NEUTRAL',
            risk_multiplier REAL DEFAULT 1.0,
            updated_at TEXT
        );
```

#### 資料表：`regulatory_status`

```sql
CREATE TABLE regulatory_status (
            date TEXT NOT NULL,
            stock_id TEXT NOT NULL,
            stock_name TEXT,
            status TEXT NOT NULL, -- 'DISPOSITION', 'WARNING', 'NORMAL'
            disposition_type TEXT, -- '5_MIN', '20_MIN', 'WARNING'
            period TEXT,
            reason TEXT,
            market TEXT,
            updated_at TEXT,
            PRIMARY KEY (date, stock_id)
        );
```

#### 資料表：`taifex_macro_daily`

```sql
CREATE TABLE taifex_macro_daily (
            date TEXT PRIMARY KEY,
            foreign_tx_net_oi INTEGER DEFAULT 0,
            foreign_tx_long_oi INTEGER DEFAULT 0,
            foreign_tx_short_oi INTEGER DEFAULT 0,
            foreign_tx_daily_diff INTEGER DEFAULT 0,
            foreign_mtx_net_oi INTEGER DEFAULT 0,
            itrust_tx_net_oi INTEGER DEFAULT 0,
            dealer_tx_net_oi INTEGER DEFAULT 0,
            pc_ratio REAL DEFAULT 100.0,
            put_oi INTEGER DEFAULT 0,
            call_oi INTEGER DEFAULT 0,
            macro_bias TEXT DEFAULT 'NEUTRAL',
            macro_risk_multiplier REAL DEFAULT 1.0,
            updated_at TEXT
        );
```

#### Table / 資料表：`market_breadth_unavailable` (`core/market_breadth_engine.py`)

```sql
CREATE TABLE IF NOT EXISTS market_breadth_unavailable (
    date TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    detail TEXT,
    attempted_at TEXT
);
```

#### Table / 資料表：`taifex_options_daily` (`core/taifex_options_sync.py`)

```sql
CREATE TABLE IF NOT EXISTS taifex_options_daily (
    trade_date TEXT,
    contract_month TEXT,
    expiry_date TEXT,
    strike REAL,
    option_type TEXT,
    close_price REAL,
    settlement_price REAL,
    volume INTEGER,
    open_interest INTEGER,
    fetched_at TEXT,
    PRIMARY KEY (trade_date, contract_month, strike, option_type)
);
```

#### 資料表：`tdcc_distribution`

```sql
CREATE TABLE tdcc_distribution (
            date TEXT,
            stock_id TEXT,
            total_shareholders INTEGER DEFAULT 0,
            total_shares INTEGER DEFAULT 0,
            large_1000_ratio REAL DEFAULT 0.0,
            large_1000_people INTEGER DEFAULT 0,
            large_400_ratio REAL DEFAULT 0.0,
            large_400_people INTEGER DEFAULT 0,
            retail_10_ratio REAL DEFAULT 0.0,
            retail_10_people INTEGER DEFAULT 0,
            retail_50_ratio REAL DEFAULT 0.0,
            retail_50_people INTEGER DEFAULT 0,
            avg_shares_per_person REAL DEFAULT 0.0,
            updated_at TEXT,
            PRIMARY KEY (date, stock_id)
        );
```

### `market_data.db`

#### 資料表：`broker_branch_daily`

```sql
CREATE TABLE broker_branch_daily (
                    trade_date TEXT,
                    code TEXT,
                    direction TEXT,
                    rank INTEGER,
                    broker_id TEXT,
                    broker_name TEXT,
                    buy_lots INTEGER,
                    sell_lots INTEGER,
                    net_lots INTEGER,
                    ratio_pct REAL,
                    fetched_at TEXT,
                    PRIMARY KEY (trade_date, code, direction, rank)
                );
```

#### 資料表：`institutional_daily`

```sql
CREATE TABLE institutional_daily (
        trade_date TEXT,
        code TEXT,
        foreign_net INTEGER,
        trust_net INTEGER,
        dealer_net INTEGER,
        total_net INTEGER,
        fetched_at TEXT,
        PRIMARY KEY (trade_date, code)
    );
```

#### 資料表：`market`

```sql
CREATE TABLE market (
        code TEXT PRIMARY KEY, board TEXT, pe REAL, yield REAL, pb REAL,
        industry TEXT, inst_total REAL, fetched_at TEXT);
```

### `research_trend_end.db`

#### 資料表：`pool_snapshot`

```sql
CREATE TABLE pool_snapshot (
        snap_date TEXT, ticker TEXT, code TEXT, tval REAL, tier TEXT);
```

#### 資料表：`trend_end_samples`

```sql
CREATE TABLE trend_end_samples (
        ticker TEXT, trigger_date TEXT, trigger_close REAL,
        cr_position TEXT, cr_pattern TEXT, cr_strength REAL,
        volume_ok INTEGER, tval REAL, tier TEXT, src TEXT,
        ret_5d REAL, ret_5d_ts TEXT);
```

### `run_history.db`

#### 資料表：`run_history`

```sql
CREATE TABLE run_history (
            date TEXT, time TEXT, name TEXT, regime TEXT, initial INT,
            stage1 INT, stage2 INT, final INT, duration_s REAL,
            top TEXT, note TEXT);
```

### `signals.db`

#### 資料表：`signals`

```sql
CREATE TABLE signals (
        record_date TEXT, code TEXT, sym TEXT, score REAL,
        entry_low REAL, entry_high REAL, stop REAL, target1 REAL,
        close REAL, regime TEXT);
```

### `universe.db`

#### 資料表：`pool`

```sql
CREATE TABLE pool (code TEXT PRIMARY KEY, name TEXT, board TEXT,
                   close REAL, change REAL, trade_value REAL, tier TEXT);
```
