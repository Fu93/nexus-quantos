# Daily observations for isolated API tests

These two test inputs supplement the frozen demo. They end on 2026-12-21 and never enter a demo backtest or a user's cache.

- [00878](https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY?date=20261101&stockNo=00878&response=json) contains 36 traded sessions from November and December 2026. The source is the TWSE STOCK_DAY report for each month, parsed by `scripts.audit_demo_bars.parse_month`. Volume is in shares.
- The [TAIEX daily ranges](https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST?date=20260601&response=json) cover June through December 2026. `core.taiex_history.update` joined 139 sessions to [FMTQIK](https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date=20260601&response=json) by date and checked the closing level. Volume denotes shares across the market. The index itself is not a tradable security.

The final closes are NT$28.27 and 39,520.69 index points. `observed_terminal_prices` copies the test inputs into a temporary directory and inherits the socket restrictions from `frozen_omni_market`.
