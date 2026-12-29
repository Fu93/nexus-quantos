import { describe, expect, it, vi, beforeEach } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Link, MemoryRouter } from 'react-router-dom';
import * as sch from '../api/schemas';
import { api } from '../api/client';
import {
  formatTickerDisplay,
  localizeExitReason,
  localizeFactorText,
  localizeHealthReason,
  localizeSector,
  localizeWalkforwardText,
} from '../i18n/localizeData';
import { LocaleProvider } from '../i18n/useLocale';
import { ThemeProvider } from '../theme/useTheme';
import { ToastProvider } from '../components/Toast';
import StatusBar from '../components/StatusBar';
import { useData } from '../store/DataProvider';
import NavBar from '../components/NavBar';
import CommandPalette, { OPEN_COMMAND_PALETTE_EVENT } from '../components/CommandPalette';
import ApiTokenModal from '../components/ApiTokenModal';
import Health from '../pages/Health';
import Execution from '../pages/Execution';
import Overview from '../pages/Overview';
import Signals from '../pages/Signals';
import ChartStudio from '../pages/ChartStudio';

vi.mock('../store/DataProvider', () => {
  const mockData = {
    overview: { regime: { regime: 'bull' }, exposure: 100, twse_close: 23500, twse_change: null,
      twse_source: 'TAIEX_CLOSE', twse_date: '2026-12-18' },
    signals: [],
    signalsMeta: null,
    health: {
      status: 'ok',
      data_health_status: 'ok',
      data_health: {
        status: 'ok',
        ok: true,
        degraded: false,
        stale: false,
        daily_chain: { status: 'ok' },
        fundamentals: { status: 'ok', both_covered: 12, universe_size: 12, coverage_pct: 100 },
      },
      price_cache_time: '2026-12-25 14:30',
      price_cache_count: 1200,
      ml_model_status: 'Loaded',
      ml_model_available: true,
      ml_model_provenance: {
        meta_present: true,
        cv_method: 'CombinatorialPurgedCV',
        train_start: '2025-11-26',
        train_end: '2026-12-07',
        oos_rank_ic_mean: 0.0425,
        model_sha256: 'a'.repeat(64),
        integrity_ok: true,
        age_days: 5,
        stale_warning: false,
        warning: null,
      },
      db_status: 'connected',
      pipeline_last_run: '2026-12-25',
      pipeline_status: 'completed',
      pipeline_regime: 'bull',
      pipeline_universe_size: 12,
      pipeline_signal_count: 3,
      pytest: { ok: true, running: false, passed: 1168, failed: 0, total: 1168, last_run: '2026-12-25' },
    },
    performance: null,
    execution: [],
    execStats: null,
    pipelineRuns: [],
    walkforward: null,
    factors: null,
    stratHealth: null,
    factorExposure: null,
    schedules: [
      {
        task: 'daily_pipeline',
        label: 'Daily Market Pipeline',
        state: 'Ready',
        last_run: '2026-12-25 16:30',
        next_run: '2026-12-26 16:30',
      },
    ],
    lastUpdated: new Date('2026-12-25T14:30:00Z'),
    succeededCount: 5,
    failedEndpoints: [],
  };
  return {
    useData: () => ({ data: mockData, refresh: vi.fn().mockResolvedValue({ succeededCount: 5, failedEndpoints: mockData.failedEndpoints }), ensureSlice: vi.fn() }),
    useTrustState: () => ({
      problems: [],
      ok: true,
      unknown: false,
      circuitBreakerTriggered: false,
      demoMode: { isDemo: false, asOfDate: null },
    }),
    useRealtimeMarket: () => ({ data: null }),
  };
});

vi.mock('../api/client', () => ({
  AUTH_REQUIRED_EVENT: 'quantos:auth-required',
  getApiToken: vi.fn().mockReturnValue(null),
  setApiToken: vi.fn(),
  api: {
    screenInputs: vi.fn(),
    unifiedPortfolio: vi.fn().mockResolvedValue({ status: 'DATA_UNAVAILABLE', message: 'Offline test' }),
    cryptoSignals: vi.fn().mockResolvedValue({ status: 'success', signals: [] }),
    macdCandidatesEnvelope: vi.fn().mockResolvedValue({
      status: 'success',
      meta: { as_of_date: '2026-12-24', is_stale: false, scanned_universe: 4, completed_symbols: 3, total_pending: 1, total_confirmed: 0 },
      data: [
        {
          code: '2330',
          symbol: '2330 TSMC',
          as_of_date: '2026-12-24', key_date: '2026-12-23',
          symbol_status: 'SIGNAL_PENDING', age: 1, max_age: 5, volume_ratio: 1.19999,
          key_atr: 20,
          current_close: 1050,
          key_low: 1020,
          key_high: 1060,
          entry_trigger: 1060,
          stop_price: 1000,
          atr: 22.5,
          active_strategies: ['MACD_BREAKOUT_V1'],
        },
      ],
    }),
    chartMeta: vi.fn().mockResolvedValue({
      status: 'DATA_UNAVAILABLE',
      available: false,
      code: '2330',
      days: 120,
      dark: true,
      reason: 'NO_MARKET_DATA_FOR_CHART',
    }),
    fetchChartBlob: vi.fn().mockResolvedValue(null),
    marketSpecs: vi.fn().mockResolvedValue([
      { code: 'TWSE', name: 'Taiwan Stock Exchange', currency: 'TWD' },
      { code: 'LSE', name: 'London Stock Exchange', currency: 'GBP' },
      { code: 'US', name: 'US Equities', currency: 'USD' },
      { code: 'BINANCE_PERP', name: 'Binance USDT-M Perp', currency: 'USDT' },
    ]),
    frictionQuote: vi.fn().mockResolvedValue({
      market: 'LSE',
      currency: 'GBP',
      notional: 100000,
      commission: 50,
      tax: 500,
      levy: 1,
      total_statutory_cost: 551,
      statutory_bps: 55.1,
      tick_size: 0.01,
      snapped_price: 25,
      slippage: 12.5,
      total_friction: 563.5,
      friction_bps: 56.35,
    }),
    omsAuditJournal: vi.fn().mockResolvedValue({
      chain_valid: true,
      verdict: 'VERIFIED_3_EVENTS',
      total_events: 3,
      retained_events: 3,
      fills: 2,
      rejections: 1,
      cancellations: 0,
      forced_liquidations: 0,
      head_hash: '6c5b70cd164f9126000000000000000000000000000000000000000000000000',
      recent_events: [
        {
          seq: 1,
          timestamp_utc: '2026-12-25T10:00:00Z',
          event_type: 'ORDER_FILLED',
          order_id: 'TW-OMS-1',
          symbol: '2330',
          action: 'BUY',
          quantity: 1000,
          price: 1000,
          cash_after: 8999145,
          realized_pnl_after: 0,
          entry_hash: '6c5b70cd164f9126',
        },
      ],
    }),
    optimizePortfolio: vi.fn().mockResolvedValue({ data: null }),
    execution: vi.fn().mockResolvedValue([]),
  },
  withStreamAuth: (u: string) => u,
}));

function renderEn(ui: React.ReactElement) {
  window.history.replaceState(null, '', '/?lang=en');
  return render(
    <MemoryRouter>
      <ThemeProvider>
        <LocaleProvider>
          <ToastProvider>{ui}</ToastProvider>
        </LocaleProvider>
      </ThemeProvider>
    </MemoryRouter>,
  );
}

describe('v1.2.0 Zod Schema Contracts', () => {
  it('validates HealthSchema with Purged-CV ml_model_provenance', () => {
    const parsed = sch.HealthSchema.safeParse({
      status: 'ok',
      ml_model_status: 'Loaded',
      ml_model_available: true,
      ml_model_provenance: {
        meta_present: true,
        cv_method: 'CombinatorialPurgedCV',
        oos_rank_ic_mean: 0.041,
        integrity_ok: true,
        stale_warning: false,
      },
    });
    expect(parsed.success).toBe(true);
  });

  it('validates FrictionQuote, OmsAuditJournal & PortfolioOptimizeResponse with hrp_comparison', () => {
    expect(
      sch.FrictionQuoteSchema.safeParse({
        market: 'LSE',
        currency: 'GBP',
        notional: 100000,
        commission: 50,
        tax: 500,
        levy: 1,
        total_statutory_cost: 551,
        statutory_bps: 55.1,
        tick_size: 0.01,
        snapped_price: 25,
      }).success,
    ).toBe(true);

    expect(
      sch.OmsAuditJournalSchema.safeParse({
        chain_valid: true,
        verdict: 'VERIFIED_3_EVENTS',
        total_events: 3,
        head_hash: '0'.repeat(64),
        recent_events: [],
      }).success,
    ).toBe(true);

    expect(
      sch.PortfolioOptimizeResponseSchema.safeParse({
        status: 'success',
        objective: 'HRP',
        solver: 'hrp_scipy_single',
        weights: { '2330': 0.4, '2454': 0.6 },
        cash_weight: 0.0,
        hrp_comparison: {
          weights: { '2330': 0.4, '2454': 0.6 },
          annual_volatility_pct: 28.9,
          diversification_ratio: 1.46,
          herfindahl_index: 0.52,
          effective_n: 1.923,
        },
      }).success,
    ).toBe(true);
  });
});

describe('v1.2.0 UI Surfaces & English (?lang=en) Compliance', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it('identifies partial refreshes without confirming a full sync', async () => {
    const data = useData().data;
    const previous = data.failedEndpoints;
    try {
      data.failedEndpoints = ['performance'];
      renderEn(<StatusBar />);
      fireEvent.click(screen.getByRole('button', { name: 'Refresh Data' }));
      expect(await screen.findByText('Partial refresh · performance')).toBeTruthy();
      expect(screen.queryByText('Telemetry refreshed')).toBeNull();
      expect(screen.queryByText('Synced')).toBeNull();
      expect(screen.getByText('Failed 1')).toBeTruthy();
    } finally {
      data.failedEndpoints = previous;
    }
  });

  it('renders StatusBar & NavBar with v2.2.0 version and English labels under ?lang=en', () => {
    const { container } = renderEn(
      <>
        <StatusBar />
        <NavBar />
      </>,
    );
    expect(screen.getByText('v2.2.0')).toBeTruthy();
    expect(screen.getByText(/COMMAND CENTER/i)).toBeTruthy();
    expect(screen.getByText('TWSE: Red=Up')).toBeTruthy();
    // Segmented language control displays '繁中'; everything else in chrome is English
    const textWithoutToggle = (container.textContent || '').replace('繁中', '');
    expect(textWithoutToggle).not.toMatch(/[\u4e00-\u9fff]/);
  });

  it('keeps a direct terminal route and restores focus when the mobile menu closes', () => {
    const { container } = renderEn(<NavBar />);
    const shortcut = container.querySelector('.mobile-terminal');
    expect(shortcut?.getAttribute('href')).toBe('/terminal?lang=en');
    const toggle = screen.getByRole('button', { name: 'Toggle Navigation Menu' });
    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    fireEvent.keyDown(screen.getByText('Trading Terminal'), { key: 'Escape' });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(toggle);
  });

  it('opens native <dialog> CommandPalette and dismisses on first Escape even with input text', async () => {
    const { container } = renderEn(<CommandPalette />);
    const dlg = container.querySelector('dialog.quantos-dialog');
    expect(dlg).toBeTruthy();
    act(() => {
      window.dispatchEvent(new CustomEvent(OPEN_COMMAND_PALETTE_EVENT));
    });
    const inp = await screen.findByPlaceholderText(/Search tickers/i);
    expect(screen.getByText(/2K Chart Studio/i)).toBeTruthy();
    fireEvent.change(inp, { target: { value: '2330' } });
    fireEvent.keyDown(inp, { key: 'Escape' });
    await waitFor(() => {
      expect(dlg?.hasAttribute('open')).toBe(false);
    });
  });

  it('localizes TWSE backend strings cleanly with zero CJK leaks in English mode', () => {
    const samples = [
      formatTickerDisplay('2603 長榮', true).name,
      localizeSector('半導體業', true),
      localizeExitReason('停損觸發 (開盤跳空)', true),
      localizeExitReason('持有期滿 (5天)', true),
      localizeHealthReason('短期勝率 50% (-8)', true),
      localizeWalkforwardText('窗口數不足：2 < 3', true),
      localizeFactorText('5日爆量比率', true),
      localizeFactorText('目前僅累積 74 個快照日；任一因子需累積 ≥ 5 個有效快照日', true),
    ];
    for (const s of samples) {
      expect(s.length).toBeGreaterThan(0);
      expect(s).not.toMatch(/[\u4e00-\u9fff]/);
    }
  });

  it('renders Overview, Signals MACD Radar, and ChartStudio cleanly in English (?lang=en)', async () => {
    const { container: ovContainer } = renderEn(<Overview />);
    expect(ovContainer.textContent || '').toMatch(/TAIEX BENCHMARK/i);
    expect(ovContainer.textContent || '').toContain('Historical close · 2026-12-18');
    expect(ovContainer.textContent || '').not.toMatch(/[\u4e00-\u9fff]/);

    const { container: sigContainer } = renderEn(<Signals />);
    await waitFor(() => {
      expect(screen.getByText(/MACD Key-Bar Breakout Radar/i)).toBeTruthy();
    });
    expect(sigContainer.textContent || '').not.toMatch(/[\u4e00-\u9fff]/);

    const { container: chartContainer } = renderEn(<ChartStudio />);
    await waitFor(() => {
      expect(screen.getByText(/No Historical OHLCV Data/i)).toBeTruthy();
    });
    expect(chartContainer.textContent || '').not.toMatch(/[\u4e00-\u9fff]/);
  });

  it('keeps unconfirmed MACD thresholds separate from orders and sizes only explicit scenarios', async () => {
    const view = renderEn(<Signals />);
    const article = await screen.findByRole('article', { name: '2330' });
    expect(screen.getByText('3 / 4 evaluated')).toBeTruthy();
    expect(screen.getByText('1 skipped')).toBeTruthy();
    expect(article.textContent).toContain('<1.200×');
    expect(article.textContent).toContain('Key-bar ATR (14)20.00');
    expect(article.querySelector('a[href^="/terminal"]')).toBeNull();
    expect(article.textContent).not.toContain('Stage Order');
    fireEvent.click(screen.getByText('Risk levels and sizing'));
    const cap = screen.getByLabelText('Capital cap');
    const price = screen.getByLabelText('Entry price');
    const budget = screen.getByLabelText('Loss budget');
    const output = article.querySelector('output')!;
    expect(output.textContent).toContain('all three');
    fireEvent.change(cap, { target: { value: '10000' } });
    fireEvent.change(budget, { target: { value: '500' } });
    fireEvent.change(price, { target: { value: '1060' } });
    expect(output.textContent).toContain('must exceed 1,060.00');
    fireEvent.change(price, { target: { value: '1070' } });
    expect(output.textContent).toContain('Up to 7 shares');
    expect(output.textContent).toContain('NT$490.00');
    fireEvent.change(cap, { target: { value: '1000' } });
    expect(output.textContent).toContain('Up to 0 shares');
    fireEvent.change(budget, { target: { value: '1e4' } });
    expect(output.textContent).not.toContain('Up to');
    view.unmount();
  });

  it('keeps a missing or stale radar distinct from a completed screen and supports retry', async () => {
    vi.mocked(api.macdCandidatesEnvelope).mockResolvedValueOnce({
      status: 'unavailable', data: null, meta: { reason: 'NO_SYMBOLS', scanned_universe: 0 },
    }).mockResolvedValueOnce({
      status: 'success', data: [], meta: { is_stale: true, scanned_universe: 4, completed_symbols: 4, as_of_date: '2026-05-21' },
    }).mockResolvedValueOnce({
      status: 'success', data: [], meta: { is_stale: false, scanned_universe: 4, completed_symbols: 4, as_of_date: '2026-12-24', total_pending: 0, total_confirmed: 0 },
    });
    const view = renderEn(<Signals />);
    await screen.findByText(/No local symbols/);
    fireEvent.click(screen.getByText('Retry'));
    await screen.findByText(/could not be verified/);
    fireEvent.click(screen.getByText('Retry'));
    await screen.findByText(/No pending or newly confirmed setups/);
    expect(screen.getByText('4 / 4 evaluated')).toBeTruthy();
    expect(view.container.querySelector('.macd-radar article')).toBeNull();
    view.unmount();
  });

  it('rejects impossible watchlist states before rendering a breakout', () => {
    const setup = { symbol: '2330 TSMC', code: '2330', as_of_date: '2026-12-24', key_date: '2026-12-23',
      symbol_status: 'SIGNAL_PENDING', age: 1, max_age: 5, active_strategies: ['MACD_KD_REVERSAL_V1'],
      key_low: 2095, key_high: 2140, entry_trigger: 2140, current_close: 2120,
      stop_price: 2018.22, atr: 76.78, key_atr: 76.78, volume_ratio: 0.428 };
    expect(sch.MACDCandidateSchema.safeParse(setup).success).toBe(true);
    for (const update of [{ entry_trigger: 0 }, { stop_price: 2200 }, { key_atr: 85 }, { age: 0 }, { age: 5 },
      { key_date: '2026-12-25' }, { symbol_status: 'LONG' }, { symbol_status: 'LONG', current_close: 2145 }]) {
      expect(sch.MACDCandidateSchema.safeParse({ ...setup, ...update }).success).toBe(false);
    }
    expect(sch.MACDCandidateSchema.safeParse({
      ...setup, symbol_status: 'LONG', current_close: 2145, volume_ratio: 1.2,
    }).success).toBe(true);
  });

  it('follows an in-page chart navigation and discards a late response for the old symbol', async () => {
    let resolveOld!: (value: Awaited<ReturnType<typeof api.chartMeta>>) => void;
    const pending = new Promise<Awaited<ReturnType<typeof api.chartMeta>>>((resolve) => { resolveOld = resolve; });
    const generation = '14883552bdbf44699d8d1b2026b70330';
    vi.mocked(api.chartMeta).mockResolvedValueOnce(pending).mockResolvedValueOnce({
      status: 'OK', available: true, code: '2603', days: 120, dark: true, html_available: true, generation,
    });
    vi.mocked(api.fetchChartBlob).mockClear();
    renderEn(<><Link to="/charts?symbol=2603">Other ticker</Link><ChartStudio /></>);
    await waitFor(() => expect(api.chartMeta).toHaveBeenLastCalledWith('2330', 120, expect.any(Boolean), false, 'en'));
    fireEvent.click(screen.getByText('Other ticker'));
    await waitFor(() => expect(api.fetchChartBlob).toHaveBeenCalledTimes(2));
    for (const format of ['png', 'html']) {
      expect(api.fetchChartBlob).toHaveBeenCalledWith(expect.stringContaining(`format=${format}&generation=${generation}`));
    }
    expect(screen.getByDisplayValue('2603')).toBeTruthy();
    await act(async () => resolveOld({ status: 'OK', available: true, code: '2330', days: 120, dark: true }));
    expect(api.fetchChartBlob).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByRole('button', { name: 'Redraw' }));
    await waitFor(() => expect(api.chartMeta).toHaveBeenLastCalledWith('2603', 120, expect.any(Boolean), true, 'en'));
  });

  it('surfaces bilingual 401 ApiTokenModal when quantos:auth-required fires', async () => {
    renderEn(<ApiTokenModal />);
    expect(screen.queryByRole('dialog')).toBeNull();
    act(() => {
      window.dispatchEvent(new CustomEvent('quantos:auth-required'));
    });
    await waitFor(() => {
      expect(screen.getByRole('dialog')).toBeTruthy();
      expect(screen.getByText(/API Token Authentication \(401\)/i)).toBeTruthy();
    });
  });

  it('separates filing-month equity coverage from historical totals and excludes funds', () => {
    const h = useData().data.health!;
    const old = h.data_health;
    try {
      h.data_health = sch.DataHealthSchema.parse({
        status: 'degraded', daily_chain: { status: 'ok' },
        fundamentals: {
          status: 'partial', reported_status: 'complete', local_coverage_status: 'partial',
          universe: 'demo_equities', required_filing_month: '2026-11', reason: 'FILING_COVERAGE:5/9',
          both_covered: 5, universe_size: 9, coverage_pct: 55.56, roe_covered: 6, fscore_covered: 5,
          missing_roe_codes: ['2308', '2412', '2881'], missing_fscore_codes: ['1104', '2308', '2412', '2881'],
        },
      });
      const { container } = renderEn(<Health />);
      const note = container.querySelector('#health-data-fundamentals-reason')!.textContent;
      expect(note).toContain('Demo equities · Both measures 5/9 (55.56%)');
      expect(note).toContain('Filing month 2026-11');
      expect(note).toContain('ROE 6/9 · Missing 2308, 2412, 2881');
      expect(note).toContain('Quarterly score 5/9 · Missing 1104');
      expect(note).not.toContain('FILING_COVERAGE');
    } finally {
      h.data_health = old;
    }
  });

  it('keeps unavailable tests distinct from a failed check and from CI', () => {
    const h = useData().data.health!;
    const previous = h.pytest;
    try {
      h.pytest = { running: false, ok: null, last_run: null, reason: 'TEST_SUITE_NOT_INSTALLED', passed: 0, failed: 0, total: 0 };
      const parsed = sch.HealthSchema.parse({ offline: true, pytest: h.pytest });
      expect(parsed?.pytest?.reason).toBe('TEST_SUITE_NOT_INSTALLED');
      expect(parsed?.offline).toBe(true);
      const view = renderEn(<Health />);
      expect(screen.getByText('Not run')).toBeTruthy();
      expect(screen.getByText(/require the source checkout/i)).toBeTruthy();
      expect(view.container.textContent).not.toMatch(/CI\/CD|Fail 0|\(null\)/);
      view.unmount();
      h.pytest = { ...h.pytest, ok: false, reason: null, detail: 'Collection error' };
      renderEn(<Health />);
      expect(screen.getByText('Check error')).toBeTruthy();
      expect(screen.getByText('Collection error')).toBeTruthy();
    } finally {
      h.pytest = previous;
    }
  });

  it('requires a measured limit and identifies the proxy in the regime badge', () => {
    const data = useData().data;
    const previous = data.overview!;
    try {
      data.overview = { ...previous, regime: { regime: 'caution' }, exposure: null };
      const view = renderEn(<StatusBar />);
      expect(screen.getByText('Regime unavailable')).toBeTruthy();
      expect(view.container.textContent).not.toContain('50%');
      view.unmount();
      data.overview = { ...previous, regime: { regime: 'caution' }, exposure: 35, regime_symbol: '0050' };
      renderEn(<StatusBar />);
      expect(screen.getByText('0050 proxy · Caution · 35%')).toBeTruthy();
    } finally {
      data.overview = previous;
    }
  });

  it('keeps the expanded symbol through filtering and sorting, and labels modeled inputs', async () => {
    const data = useData().data;
    const before = { signals: data.signals, signalsMeta: data.signalsMeta };
    try {
      const result = sch.SignalSchema.parse({
        stock_id: '0052', stock_name: '富邦科技', score_basis: 'MODEL_ONLY', score: 75,
        avg_turnover: 2439287986.42, turnover_basis: 'CLOSE_TIMES_SHARES',
        tech_reason: 'EMA9 > EMA21, 動態RSI=51% [SuperTrend多頭], 羅倫茲預估=1.0 (確認3/2, 共線性折數 0.80)',
      });
      expect(result.stock_id).toBe('0052');
      expect(result.turnover_basis).toBe('CLOSE_TIMES_SHARES');
      data.signals = [
        { stock_id: result.stock_id, stock_name: result.stock_name, score_basis: result.score_basis,
          score: 75, confidence_effective: 50.9, fund_score: null, valuation_position: '100',
          avg_turnover: result.avg_turnover, turnover_basis: result.turnover_basis,
          tech_reason: result.tech_reason ?? '', signal_details: { close: 56.4, tech_score: 7.5 } },
        { stock_id: '0050', confidence_effective: 49.4, valuation_position: '9',
          score_basis: 'REVENUE', fund_score: 78, avg_turnover: 7650000, turnover_basis: 'REPORTED_TURNOVER' },
      ];
      data.signalsMeta = { source: 'cache', scan_date: '2026-05-21', is_stale: true };
      const report = renderEn(<Signals />);
      const table = screen.getByRole('table', { name: 'Screen results' });
      const details = () => table.querySelector('.detail-row.expanded');
      const toggle = screen.getByRole('button', { name: 'Evidence for 0052' });
      fireEvent.click(toggle);
      expect(toggle.getAttribute('aria-expanded')).toBe('true');
      expect(details()?.id).toBe(toggle.getAttribute('aria-controls'));
      expect(details()?.textContent).toContain('NT$2,439,287,986');
      expect(details()?.textContent).toContain('Estimated from daily close');
      expect(details()?.textContent).toContain('3 confirmations, 2 required');
      expect(details()?.textContent).not.toMatch(/[\u3400-\u9FFF]/);
      expect(details()?.textContent).toContain('Model score75.0');
      expect(details()?.textContent).toContain('Fundamental ScoreN/A');
      expect(details()?.querySelector<HTMLElement>('.factor-fill')?.style.width).toBe('100%');
      const sort = screen.getByRole('button', { name: 'Symbol' });
      fireEvent.click(sort);
      fireEvent.click(sort);
      expect(sort.parentElement?.getAttribute('aria-sort')).toBe('ascending');
      expect(table.querySelector('.signal-toggle')?.textContent).toContain('0050');
      expect(details()?.textContent).toContain('Chart 0052');
      fireEvent.click(screen.getByRole('button', { name: 'Valuation' }));
      expect(table.querySelector('.signal-toggle')?.textContent).toContain('0052');
      fireEvent.change(screen.getByRole('textbox', { name: 'Search by symbol or name' }), { target: { value: 'Taiwan 50' } });
      expect(details()).toBeNull();
      fireEvent.click(screen.getByRole('button', { name: 'Evidence for 0050' }));
      expect(details()?.textContent).toContain('Revenue growth');
      expect(details()?.textContent).toContain('Reported daily amounts');
      expect(details()?.textContent).toContain('Fundamental Score78.0');
      await waitFor(() => expect(table.querySelectorAll('.signal-toggle').length).toBe(1));
      report.unmount();
    } finally {
      Object.assign(data, before);
    }
  });

  it('distinguishes missing offline scans from completed empty scans in both views', async () => {
    const data = useData().data;
    const before = { signals: data.signals, signalsMeta: data.signalsMeta };
    try {
      data.signals = null;
      data.signalsMeta = { scan_skipped: true, scan_failed: false, reason: 'OFFLINE_NO_SCAN' };
      const home = renderEn(<Overview />);
      await waitFor(() => expect(home.container.textContent).toContain('No saved scan'));
      expect(home.container.textContent).not.toContain('0 candidates selected');
      home.unmount();
      const table = renderEn(<Signals />);
      await waitFor(() => expect(table.container.textContent).toContain('Offline mode reads saved scans'));
      expect(table.container.textContent).not.toMatch(/Scan Failed|No Active Signals|OFFLINE_NO_SCAN/);
      table.unmount();
      data.signalsMeta = { scan_skipped: true, scan_failed: true, reason: 'SCAN_CACHE_UNREADABLE' };
      const broken = renderEn(<Signals />);
      await waitFor(() => expect(broken.container.textContent).toContain('Unreadable scan'));
    } finally {
      Object.assign(data, before);
    }
  });

  it('links an empty screen to the dated review without claiming that it ran today', async () => {
    const data = useData().data;
    const before = { signals: data.signals, signalsMeta: data.signalsMeta };
    try {
      data.signals = [];
      data.signalsMeta = { source: 'cache', scan_date: '2026-12-24', is_stale: false, has_screen: true };
      for (const page of [<Overview />, <Signals />]) {
        const view = renderEn(page);
        await waitFor(() => expect(view.container.textContent).toContain('0 candidates selected'));
        expect(view.container.textContent).toContain('2026-12-24');
        expect(view.container.querySelector('a[href="/decision?summary=1&lang=en"]')).toBeTruthy();
        view.unmount();
      }
    } finally {
      Object.assign(data, before);
    }
  });

  it('shows a read-only screening checklist and never copies an unverified stock symbol', async () => {
    const data = useData().data;
    const before = { overview: data.overview, health: data.health };
    const empty = { checked: 0, rejected: 0, partial: false, items: [] };
    const answer = (ready: boolean) => sch.ScreenInputsSchema.parse({
      as_of: '2026-12-24', eps_period: '2026Q3', items: [{
        code: '2330', sessions: ready ? 99 : 58, last: '2026-12-24', ready, complete: ready,
        required: { history: ready, quote: true, match: true, eps: true },
        optional: { index: true, flow: ready, revenue: true },
        risk: { benchmark: ready, regulatory: ready },
        research: { quarter: null, industry: null },
      }],
    });
    const load = vi.mocked(api.screenInputs);
    const complete = answer(true);
    complete.items[0].research = { quarter: { roe: 14.4, checks: 0 }, industry: { above: 46, total: 90 } };
    load.mockReset().mockResolvedValueOnce(answer(false)).mockResolvedValueOnce(answer(true))
      .mockResolvedValueOnce(complete).mockResolvedValueOnce(answer(true));
    try {
      data.health = { ...data.health!, price_cache_count: 0, offline: true, local_history: empty };
      data.overview = { ...data.overview!, exposure: null, twse_close: null, regime_sessions: 0 };
      const view = renderEn(<Overview />);
      expect(load).not.toHaveBeenCalled();
      fireEvent.click(screen.getByText('Check data before screening'));
      const input = screen.getByLabelText('Stock code');
      const check = screen.getByRole('button', { name: 'Check local data' });
      fireEvent.change(input, { target: { value: '0050' } });
      fireEvent.click(check);
      expect(load).not.toHaveBeenCalled();
      fireEvent.change(input, { target: { value: '2330' } });
      fireEvent.click(check);
      await screen.findByText('quantos sync --type screen --codes 2330');
      expect(view.container.textContent).toContain('History · 58 sessions');
      expect(view.container.textContent).toContain('65 TAIEX sessions');
      expect(view.container.textContent).toContain('pause new paper positions');
      expect(view.container.querySelectorAll('.screen-inputs .missing')).toHaveLength(4);
      expect(view.container.textContent).not.toContain('quantos scan --offline');
      fireEvent.click(check);
      await screen.findByText('quantos scan --offline --codes 2330');
      expect(view.container.textContent).toContain('replaces the saved list');
      expect(view.container.textContent).not.toContain('quantos sync --type screen');
      fireEvent.click(screen.getByText('Additional research · 0 / 2'));
      expect(screen.getByText('quantos sync --type quality --codes 2330').closest('details')?.open).toBe(true);
      expect(screen.getByText('quantos sync --type sectors').closest('details')?.open).toBe(true);
      fireEvent.click(check);
      await screen.findByText('Additional research · 2 / 2');
      expect(view.container.textContent).toContain('Quarterly checks 0 / 9');
      expect(view.container.textContent).toContain('14.400%');
      expect(view.container.textContent).toContain('46 / 90 · 51.1%');
      expect(view.container.textContent).not.toContain('quantos sync --type quality');
      expect(view.container.textContent).not.toContain('quantos sync --type sectors');
      fireEvent.change(input, { target: { value: '2454' } });
      fireEvent.click(check);
      await screen.findByText('Check the stock code and local data.');
      expect(view.container.textContent).not.toContain('quantos scan --offline');
      view.unmount();
    } finally {
      Object.assign(data, before);
    }
  });

  it('takes an empty workspace from the import commands to a priced chart with no fake NAV', async () => {
    const data = useData().data;
    const h = data.health!;
    const before = { overview: data.overview, health: data.health, performance: data.performance };
    const empty = { checked: 0, rejected: 0, partial: false, items: [] };
    const copy = vi.fn().mockResolvedValue(undefined);
    const prior = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: copy }, configurable: true });
    try {
      data.health = { ...h, price_cache_count: 0, offline: true, local_history: empty };
      data.overview = { ...data.overview!, exposure: null, twse_close: null, regime_sessions: 0 };
      const view = renderEn(<Overview />);
      expect(screen.getByText('Open your first Taiwan stock chart')).toBeTruthy();
      const cmd = 'quantos sync --type history --codes 2330,0050';
      fireEvent.click(screen.getByRole('button', { name: 'Copy ' + cmd }));
      expect(copy).toHaveBeenCalledWith(cmd);
      expect(screen.getByText('quantos sync --type index')).toBeTruthy();
      expect(screen.getByText('quantos demo --port 8502')).toBeTruthy();
      expect(view.container.querySelector('.hero-ledger-block')).toBeNull();
      await screen.findByText('Copied');
      view.unmount();
      const item = {
        code: '2330', name: '台積電', market: 'TWSE', sessions: 58, first: '2026-11-23',
        as_of: '2026-12-24', closes: [2065, 2120],
      };
      data.health = { ...data.health, local_history: sch.LocalHistorySchema.parse({ ...empty, checked: 1, items: [item] }) };
      const current = renderEn(<Overview />);
      const link = screen.getByRole('link', { name: 'Open 2330 chart' });
      expect(link.getAttribute('href')).toBe('/terminal?symbol=2330&lang=en');
      expect(link.textContent).toContain('2,120.00');
      expect(link.textContent).toContain('+2.66%');
      expect(current.container.textContent).not.toMatch(/[\u4e00-\u9fff]/);
      current.unmount();
      const unavailable = sch.HealthSchema.parse({
        db_status: 'connected', local_history: { ...empty, items: [{ ...item, closes: [0] }] },
      });
      expect(unavailable?.local_history).toBeNull();
      expect(unavailable?.db_status).toBe('connected');
    } finally {
      Object.assign(data, before);
      if (prior) Object.defineProperty(navigator, 'clipboard', prior);
      else Reflect.deleteProperty(navigator, 'clipboard');
    }
  });

  it('renders ML Provenance card and Registered Schedules table in Health under ?lang=en', () => {
    const { container } = renderEn(<Health />);
    expect(screen.getByText(/ML Model Provenance/i)).toBeTruthy();
    expect(screen.getByText('PROVENANCE_OK')).toBeTruthy();
    expect(screen.getByText(/CombinatorialPurgedCV/i)).toBeTruthy();
    expect(screen.getByText('Daily Market Pipeline')).toBeTruthy();
    expect(container.textContent || '').not.toMatch(/[\u4e00-\u9fff]/);
  });

  it('renders BL/HRP Lab, Global MarketSpec Friction (LSE SDRT) & OMS SHA-256 Audit Journal in Execution under ?lang=en', async () => {
    const { container } = renderEn(<Execution />);
    expect(screen.getByText(/Allocation lab/i)).toBeTruthy();
    expect((screen.getByLabelText('Max sector weight') as HTMLInputElement).value).toBe('0.45');
    fireEvent.click(screen.getByRole('button', { name: 'LSE' }));
    expect(api.frictionQuote).toHaveBeenLastCalledWith(expect.objectContaining({ market: 'LSE', price: 25 }));
    await waitFor(() => {
      expect(screen.getByText('CHAIN_VALID')).toBeTruthy();
      expect(screen.getByText(/55\.10 bps/)).toBeTruthy();
    });
    expect(container.textContent || '').not.toMatch(/[\u4e00-\u9fff]/);
  });

  it('reports common and individual closing samples without rendering weights', async () => {
    vi.mocked(api.optimizePortfolio).mockResolvedValueOnce({
      data: null, coverage: {
        status: 'DATA_UNAVAILABLE', reason: 'INSUFFICIENT_SHARED_CLOSES',
        required_closes: 30, common_closes: 2, per_symbol: { '2330': 2, '2454': 38 },
      },
    });
    const { container } = renderEn(<Execution />);
    const symbols = screen.getByLabelText('Optimizer symbols');
    fireEvent.change(symbols, { target: { value: '2330,2454' } });
    fireEvent.click(screen.getByRole('button', { name: 'Compare weights' }));
    expect(await screen.findByText(/Only 2 shared closes/)).toBeTruthy();
    expect(screen.getByText(/2330 \(2\) · 2454 \(38\)/)).toBeTruthy();
    expect(container.querySelector('.allocation-results')).toBeNull();
    fireEvent.change(symbols, { target: { value: '2603, 2454' } });
    expect(screen.queryByText(/Only 2 shared closes/)).toBeNull();
  });

  it('shows sector and name limits separately and invalidates any stale solution', async () => {
    vi.mocked(api.optimizePortfolio).mockResolvedValueOnce({
      data: {
        status: 'success', objective: 'HRP', weights: { '2330': 0.225, '2454': 0.225 },
        cash_weight: 0.55, max_sector_weight_limit: 0.45, max_single_weight_limit: 0.3,
        hrp_comparison: { weights: { '2330': 0.3, '2454': 0.3 }, cash_weight: 0.40, effective_n: 2.94 },
      },
    });
    renderEn(<Execution />);
    const symbols = screen.getByLabelText('Optimizer symbols');
    fireEvent.change(symbols, { target: { value: '2330,2454' } });
    fireEvent.change(screen.getByLabelText('Optimizer objective'), { target: { value: 'HRP' } });
    fireEvent.click(screen.getByRole('button', { name: 'Compare weights' }));
    expect(await screen.findByText('55.00%')).toBeTruthy();
    expect(screen.getByText('40.00%')).toBeTruthy();
    expect(screen.getByText('2.94')).toBeTruthy();
    expect(api.optimizePortfolio).toHaveBeenLastCalledWith({
      objective: 'HRP', symbols: ['2330', '2454'], max_sector_weight: 0.45, max_single_weight: 0.3,
    });
    fireEvent.change(symbols, { target: { value: '2330,2330' } });
    expect(screen.queryByText('55.00%')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Compare weights' }));
    expect(screen.getByRole('alert').textContent).toContain('distinct');
  });
});
