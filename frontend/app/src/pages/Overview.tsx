import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type { EChartsOption, SeriesOption } from 'echarts';
import { useData, useRealtimeMarket, useTrustState } from '../store/DataProvider';
import { api } from '../api/client';
import { marketObservation } from '../api/market';
import type { OmsAuditJournalData } from '../api/types';
import DemoPath from '../components/DemoPath';
import LocalWorkspace from '../components/LocalWorkspace';
import { BacktestSummary, FlatPeriod } from '../components/DecisionReview';
import { downloadCsv } from '../api/ledger';
import { equityCsv, equityWindow, flatSince, longOnlyAllocation } from '../api/equity';
import CountUp from '../components/CountUp';
import EChart from '../components/EChart';
import { useTheme, getChartThemeColors } from '../theme/useTheme';
import { useLocale } from '../i18n/useLocale';
import { formatTickerDisplay, localizeDecayReason } from '../i18n/localizeData';
import {
  IconAlertTriangle,
  IconArrowUpRight,
  IconCheckCircle,
  IconShield,
} from '../components/Icons';

function formatPriceCell(val: number | null | undefined): string {
  if (val == null || !Number.isFinite(val)) return '—';
  return val.toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
}

function parseReturnNumber(slipPct: string | null | undefined): number | null {
  if (!slipPct || slipPct === 'OPEN' || slipPct === '未平倉') return null;
  const n = Number(String(slipPct).replace('%', '').replace('+', '').trim());
  return Number.isFinite(n) ? n : null;
}

function formatSideHorizon(
  direction: number | undefined,
  period: string | undefined,
  isEn: boolean,
): { isLong: boolean; label: string } {
  const isLong = direction !== -1;
  if (isEn) {
    const s = isLong ? 'L' : 'S';
    const h = period === 'long' ? 'L' : period === 'mid' ? 'M' : period === 'short' ? 'S' : '';
    return { isLong, label: h ? `${s}·${h}` : s };
  }
  const s = isLong ? '多' : '空';
  const h = period === 'long' ? '長' : period === 'mid' ? '中' : period === 'short' ? '短' : '';
  return { isLong, label: h ? `${s}·${h}` : s };
}

function formatVolumeBillion(val: string | number | null | undefined, t: (zh: string, en: string) => string): string {
  if (val == null || val === '') return t('成交額未知', 'Turnover unavailable');
  const num = typeof val === 'number' ? val : Number(String(val).replace(/,/g, '').trim());
  if (!Number.isFinite(num) || num <= 0) return t('成交額未知', 'Turnover unavailable');
  const billionsTwd = num / 10;
  return t(`成交 ${num.toLocaleString('zh-TW', { maximumFractionDigits: 2 })} 億`, `NT$${billionsTwd.toFixed(1)}B Vol`);
}

/**
 * Bespoke Swiss Quant Ledger x Graphite Instrument Executive Overview.
 * - Zero carditis: edge-to-edge hairlines, re-based window chart with Defense Cap shading.
 * - Strict semantic channel separation (Market Crimson/Jade vs Defense Amber vs Alert Vermilion vs Nominal Steel Blue).
 * - Above-the-fold layout at 1440x900 including 4-column Infra & Data Integrity Strip.
 */
export default function Overview() {
  const { data } = useData();
  const { ok, unknown, problems, demoMode } = useTrustState();
  const rt = useRealtimeMarket(!demoMode.isDemo && !unknown && !data.health?.offline);
  const navigate = useNavigate();
  const filings = data.health?.data_health?.fundamentals;
  const domains = data.health?.data_health?.daily_chain?.domains?.length;
  const { theme } = useTheme();
  const { isEn, t } = useLocale();
  const colors = useMemo(() => getChartThemeColors(theme), [theme]);

  const [rangeDays, setRangeDays] = useState<30 | 60 | 120>(120);
  const [auditJournal, setAuditJournal] = useState<OmsAuditJournalData | null>(null);

  useEffect(() => {
    let mounted = true;
    api
      .omsAuditJournal(5)
      .then((res) => {
        if (mounted && res) setAuditJournal(res);
      })
      .catch(() => {});
    return () => {
      mounted = false;
    };
  }, []);

  const quote = marketObservation(data.overview, rt.data, demoMode.isDemo);
  const { price: twseClose, change: twseChange } = quote;
  const marketCaption = quote.source === 'TWSE_MIS'
    ? ['MIS', quote.date, formatVolumeBillion(quote.amount, t)].filter(Boolean).join(' · ')
    : quote.source === 'TAIEX_CLOSE'
      ? [t('歷史收盤', 'Historical close'), quote.date].filter(Boolean).join(' · ')
      : quote.date ?? t('指數資料不足', 'Index unavailable');

  const exposure = data.overview?.exposure ?? null;
  const signals = data.signals;
  const knownConfs = (signals ?? [])
    .map((s) => s.confidence_effective ?? s.confidence)
    .filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
  const avgConf =
    knownConfs.length > 0
      ? knownConfs.reduce((acc, v) => acc + v, 0) / knownConfs.length
      : null;

  const dm = data.factors?.decay_monitor;
  const loading = !data.overview && rt.data === undefined && !data.failedEndpoints.includes('overview');
  const latestRun = data.pipelineRuns && data.pipelineRuns.length > 0 ? data.pipelineRuns[0] : null;
  const review = demoMode.isDemo ? data.performance?.review : undefined;
  const scan = review?.sessions.at(-1);

  const curve = useMemo(() => {
    const performance = data.performance;
    return performance?.benchmark_valid === false
      ? [] : equityWindow(performance?.equity_curve ?? [], rangeDays);
  }, [data.performance, rangeDays]);

  const exportCurve = () => {
    if (!curve.length) return;
    downloadCsv(`quantos-${curve[0].date}-${curve[curve.length - 1].date}.csv`, equityCsv(curve, data.performance?.run_id));
  };

  const latestPoint = curve.length > 0 ? curve[curve.length - 1] : null;
  const flatStart = flatSince(curve);
  const allocation = demoMode.isDemo ? longOnlyAllocation(curve) : null;
  const stratNavPct = latestPoint?.strategy != null ? latestPoint.strategy : null;
  const bmPct = latestPoint?.benchmark != null ? latestPoint.benchmark : null;
  const excessReturn =
    stratNavPct != null && bmPct != null ? stratNavPct - bmPct : null;

  const equityOpt = useMemo<EChartsOption | null>(() => {
    if (!curve || curve.length === 0) return null;
    const dates = curve.map((c) => c.date);
    const benchmarks = curve.map((c) => c.benchmark);
    const hasStrat = curve.some((c) => c.strategy !== null && c.strategy !== undefined);
    const strategies = hasStrat ? curve.map((c) => (c.strategy != null ? c.strategy : null)) : [];

    const bmName = t('TAIEX 累積報酬', 'TAIEX return');
    const stName = t('策略逐日淨值', 'Marked-to-market NAV');
    const flatLabel = t('收盤空倉', 'No positions at close');

    const series: SeriesOption[] = [
      {
        name: bmName,
        type: 'line',
        data: benchmarks,
        smooth: false,
        symbol: 'none',
        itemStyle: { color: colors.benchmarkLine },
        lineStyle: { color: colors.benchmarkLine, width: 1.5, type: 'solid' },
        areaStyle: {
          color: {
            type: 'linear',
            x: 0,
            y: 0,
            x2: 0,
            y2: 1,
            colorStops: [
              { offset: 0, color: theme === 'light' ? 'rgba(196, 48, 48, 0.08)' : 'rgba(240, 106, 106, 0.12)' },
              { offset: 1, color: 'rgba(196, 48, 48, 0.0)' },
            ],
          },
        },
        endLabel: {
          show: true,
          formatter: (p: { value?: unknown }) =>
            p.value != null ? `${Number(p.value) >= 0 ? '+' : ''}${Number(p.value).toFixed(1)}%` : '',
          color: colors.benchmarkLine,
          fontFamily: 'IBM Plex Mono, monospace',
          fontSize: 10.5,
          fontWeight: 600,
          distance: 6,
        },
        markLine: {
          silent: true,
          symbol: 'none',
          lineStyle: { color: colors.zeroLine, type: 'solid', width: 1 },
          label: { show: false },
          data: [{ yAxis: 0 }],
        },
      },
    ];

    if (hasStrat) {
      series.push({
        name: stName,
        type: 'line',
        data: strategies,
        smooth: false,
        symbol: 'none',
        itemStyle: { color: colors.primaryLine },
        lineStyle: { color: colors.primaryLine, width: 2.2 },
        endLabel: {
          show: true,
          formatter: (p: { value?: unknown }) =>
            p.value != null ? `${Number(p.value) >= 0 ? '+' : ''}${Number(p.value).toFixed(2)}%` : '',
          color: colors.primaryLine,
          fontFamily: 'IBM Plex Mono, monospace',
          fontSize: 10.5,
          fontWeight: 600,
          distance: 6,
        },
        ...(flatStart
          ? {
              markArea: {
                silent: true,
                itemStyle: { color: colors.defenseArea },
                label: {
                  show: true,
                  position: 'insideTopRight',
                  color: colors.defenseText,
                  fontFamily: 'IBM Plex Mono, monospace',
                  fontSize: 9.5,
                  fontWeight: 600,
                  padding: [4, 6, 0, 0],
                },
                data: [[{ name: flatLabel, xAxis: flatStart }, { xAxis: dates[dates.length - 1] }]],
              },
            }
          : {}),
      });
    }

    return {
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'line', lineStyle: { color: colors.zeroLine, width: 1, type: 'dashed' } },
        backgroundColor: colors.tooltipBg,
        borderColor: colors.tooltipBorder,
        borderWidth: 1,
        textStyle: { color: colors.tooltipText, fontSize: 11.5, fontFamily: 'IBM Plex Mono, monospace' },
        valueFormatter: (val: unknown) =>
          val != null ? `${Number(val) >= 0 ? '+' : ''}${Number(val).toFixed(2)}%` : '--',
      },
      legend: {
        data: hasStrat ? [stName, bmName] : [bmName],
        textStyle: { color: colors.legendText, fontSize: 11, fontFamily: 'IBM Plex Sans, sans-serif' },
        top: 0,
        left: 0,
        icon: 'rect',
        itemWidth: 12,
        itemHeight: 2.5,
      },
      grid: { left: 40, right: 56, top: 28, bottom: 22 },
      xAxis: {
        type: 'category',
        data: dates,
        boundaryGap: false,
        axisLabel: { color: colors.axisLabel, fontSize: 10, fontFamily: 'IBM Plex Mono, monospace' },
        axisLine: { lineStyle: { color: colors.splitLine } },
        axisTick: { show: false },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: colors.axisLabel, fontSize: 10, fontFamily: 'IBM Plex Mono, monospace', formatter: '{value}%' },
        splitLine: { lineStyle: { color: colors.splitLine } },
      },
      series,
    };
  }, [curve, colors, theme, t, flatStart]);

  const drawdown = useMemo(() => {
    let peak = 1;
    let worst = 0;
    for (const pt of curve) {
      if (pt.strategy == null) return null;
      const nav = 1 + pt.strategy / 100;
      peak = Math.max(peak, nav);
      worst = Math.min(worst, (nav / peak - 1) * 100);
    }
    return curve.length ? worst : null;
  }, [curve]);

  const sizeFactor =
    data.stratHealth?.has_closed_data ? (data.stratHealth.position_size_factor ?? null) : null;
  const netExposure =
    exposure != null && sizeFactor != null
      ? Math.round(exposure * sizeFactor)
      : null;

  const execRows = (data.execution ?? []).slice(0, 5);
  const local = !demoMode.isDemo && !unknown && data.health?.local_history;
  const firstRun = local && !latestRun && !signals?.length && !execRows.length &&
    !data.health?.price_cache_count && data.performance?.basis !== 'portfolio_mtm';
  const benchmarkOnly = data.performance?.basis === 'benchmark_only';
  const hasSample = !!local && local.items.length > 0;
  const maxAbsRet = Math.max(
    1,
    ...execRows.map((r) => Math.abs(parseReturnNumber(r.slip_pct) ?? 0)),
  );

  return (
    <div className="editorial-split">
      {/* ── LEFT / MAIN ANALYTICAL CANVAS ── */}
      <div className="editorial-main">
        <h1 className="visually-hidden">
          {t('Nexus QuantOS 戰情總覽', 'Nexus QuantOS Executive Overview')}
        </h1>

        <DemoPath step="overview" />

        {firstRun && local && <LocalWorkspace history={local} problems={problems} />}
        {!firstRun && hasSample && local && <details className="local-more">
          <summary>{t('查看本機日線', 'Inspect imported prices')}</summary>
          <LocalWorkspace history={local} problems={[]} />
        </details>}

        {!ok && !demoMode.isDemo && !firstRun && (
          <div className="inline-alert-row">
            <IconAlertTriangle size={14} style={{ color: 'var(--sys-alert)', flexShrink: 0 }} />
            <span>
              <b>{unknown ? t('系統狀態未知', 'Status Unknown') : t('系統需注意', 'Attention Required')}:</b>{' '}
              {problems.join(' · ')}
            </span>
          </div>
        )}

        {/* 1. Unified Hero Ledger Metrics + Interactive Re-Based Chart */}
        {(!firstRun || curve.length > 0 || twseClose != null) && <section className="hero-ledger-block" aria-label={t('大盤基準與淨值表現', 'Benchmark and marked-to-market NAV')}>
          <div className="hero-ledger-head">
            <div className="hero-primary-metric">
              <div className="eyebrow">{t('TAIEX 加權指數基準', 'TAIEX BENCHMARK')}</div>
              <div className="hero-figure-row">
                <span className="hero-figure">
                  {loading ? (
                    <span className="skel-line skeleton" style={{ display: 'inline-block', width: 140, height: 30 }} />
                  ) : (
                    <CountUp value={twseClose} decimals={2} />
                  )}
                </span>
                {!loading && twseChange != null && (
                  <span className={`kpi-delta ${twseChange >= 0 ? 'up' : 'down'}`}>
                    {twseChange >= 0 ? '+' : ''}
                    {twseChange.toFixed(2)}%
                  </span>
                )}
              </div>
              <div className="hero-caption">
                <span className="mono">{marketCaption}</span>
                {excessReturn != null && (
                  <>
                    <span aria-hidden="true">·</span>
                    <span>
                      {t(`超額報酬`, `Excess return`)}{' '}
                      <strong
                        className="mono"
                        style={{ color: excessReturn >= 0 ? 'var(--gain)' : 'var(--loss)' }}
                      >
                        {excessReturn >= 0 ? '+' : ''}
                        {excessReturn.toFixed(2)} {t('百分點', 'pp')}
                      </strong>
                    </span>
                  </>
                )}
              </div>
            </div>

            <div className="hero-inline-stats">
              {!benchmarkOnly && <div className="inline-stat">
                <span className="k">{t(`策略報酬 (${curve.length || rangeDays}D)`, `Strategy (${curve.length || rangeDays}D)`)}</span>
                <span className="v mono">
                  {stratNavPct != null ? `${stratNavPct >= 0 ? '+' : ''}${stratNavPct.toFixed(2)}%` : '—'}
                </span>
              </div>}
              <div className="inline-stat">
                <span className="k">{t('加權報酬', 'TAIEX return')}</span>
                <span className="v mono">{bmPct != null ? `${bmPct >= 0 ? '+' : ''}${bmPct.toFixed(2)}%` : '—'}</span>
              </div>
              {!benchmarkOnly && <div className="inline-stat">
                <span className="k">{t('最大回撤', 'Max drawdown')}</span>
                <span className="v mono">{drawdown != null ? `${drawdown.toFixed(2)}%` : '—'}</span>
              </div>}
            </div>

            <div className="segmented-ctrl" role="group" aria-label={t('淨值區間', 'Chart Timeframe')}>
              {([30, 60, 120] as const).map((d) => (
                <button
                  key={d}
                  type="button"
                  className={`seg-btn mono${rangeDays === d ? ' active' : ''}`}
                  aria-pressed={rangeDays === d}
                  onClick={() => setRangeDays(d)}
                >
                  {d}D
                </button>
              ))}
            </div>
          </div>

          <div className="hero-chart-canvas">
            {equityOpt ? (
              <EChart option={equityOpt} height={252} />
            ) : (
              <div className="chart-empty" style={{ height: 252 }}>
                {t(
                  '尚無可核對的收盤價與逐日權益。',
                  'No comparable closing prices and daily equity yet.',
                )}
              </div>
            )}
          </div>
          {curve.length > 0 && (
            <div className="curve-foot">
              <span>
                {curve[0].date} – {latestPoint?.date} · {curve.length} {benchmarkOnly ? t('個交易日', 'sessions') : t('個共同交易日', 'common sessions')}
                {data.performance?.basis === 'benchmark_only' && t(' · 缺少每日權益，僅顯示基準', ' · No daily equity, benchmark only')}
              </span>
              {allocation && (
                <span className="curve-allocation">
                  {t(`收盤空倉 ${allocation.empty} 天 · 平均持股比重 ${allocation.averagePct.toFixed(2)}%`,
                    `${allocation.empty} closes in cash · Avg. invested ${allocation.averagePct.toFixed(2)}%`)}
                </span>
              )}
              <button type="button" onClick={exportCurve}>{t('匯出逐日 CSV', 'Export daily CSV')} ↓</button>
            </div>
          )}
          {demoMode.isDemo && flatStart && latestPoint && data.performance?.review && (
            <FlatPeriod review={data.performance.review} start={flatStart} end={latestPoint.date} />
          )}
        </section>}

        {/* 2. Clean Tabular T+1 Execution Ledger (Side·Horizon + Split Entry/Exit + Inline Return Bar) */}
        {!firstRun && <section className="hairline-section" aria-label={t('最近 T+1 執行紀錄', 'Recent T+1 Executions')}>
          <div className="hairline-section-head">
            <div>
              <h2>{demoMode.isDemo ? t('歷史回測交易', 'Historical backtest trades') : t('近期交易紀錄', 'Recent trades')}</h2>
              <p className="hairline-sub">
                {t('次一交易日開盤成交，停損與停利同日觸發時先計停損', 'Next-session open fills. Stops take priority when both levels are hit.')}
              </p>
            </div>
            <button type="button" className="text-link-btn" onClick={() => navigate('/execution')}>
              {t('完整執行帳本', 'Execution Ledger')} <IconArrowUpRight size={13} />
            </button>
          </div>

          {execRows.length > 0 ? (
            <div className="clean-table-wrap">
              <table className="editorial-table">
                <thead>
                  <tr>
                    <th scope="col">{t('標的', 'Instrument')}</th>
                    <th scope="col">{t('方向', 'Side')}</th>
                    <th scope="col">{t('持有區間', 'Holding Window')}</th>
                    <th scope="col" style={{ textAlign: 'right' }}>{t('進場價', 'Entry')}</th>
                    <th scope="col" style={{ textAlign: 'right' }}>{t('出場價', 'Exit')}</th>
                    <th scope="col" style={{ textAlign: 'right' }}>{t('淨報酬', 'Net Return')}</th>
                    <th scope="col" style={{ textAlign: 'right' }}>{t('圖表', 'Inspect')}</th>
                  </tr>
                </thead>
                <tbody>
                  {execRows.map((rec, idx) => {
                    const disp = formatTickerDisplay(rec.stock_id, isEn);
                    const sh = formatSideHorizon(rec.direction, rec.period, isEn);
                    const retNum = parseReturnNumber(rec.slip_pct);
                    const barPct = retNum != null ? Math.min(100, Math.round((Math.abs(retNum) / maxAbsRet) * 100)) : 0;
                    const colorVar =
                      rec.slip_type === 'gain'
                        ? 'var(--gain)'
                        : rec.slip_type === 'crit'
                          ? 'var(--sys-alert)'
                          : rec.slip_type === 'pending'
                            ? 'var(--regime-defense)'
                            : 'var(--loss)';
                    const exitShort = rec.exit_date ? rec.exit_date.slice(5, 10) : null;
                    return (
                      <tr key={`${rec.stock_id}-${rec.date}-${rec.exit_date ?? ''}-${idx}`} title={rec.reason || undefined}>
                        <td>
                          <span className="ticker">{disp.code}</span>
                          {disp.name && <span className="ticker-inline-name">{disp.name}</span>}
                        </td>
                        <td>
                          <span className={`badge ${sh.isLong ? 'long' : 'short'}`}>{sh.label}</span>
                        </td>
                        <td className="mono" style={{ color: 'var(--text-mid)' }}>
                          {rec.date}
                          {exitShort ? ` → ${exitShort}` : ''}
                        </td>
                        <td className="mono" style={{ textAlign: 'right' }}>{formatPriceCell(rec.price)}</td>
                        <td className="mono" style={{ textAlign: 'right' }}>{formatPriceCell(rec.exec_price)}</td>
                        <td className="mono" style={{ textAlign: 'right', fontWeight: 600, color: colorVar }}>
                          <span className="ret-cell">
                            {retNum != null && (
                              <span className="ret-bar-track" aria-hidden="true">
                                <span
                                  className="ret-bar-fill"
                                  style={{ width: `${Math.max(8, barPct)}%`, background: colorVar }}
                                />
                              </span>
                            )}
                            <span>{rec.slip_pct === 'OPEN' ? t('未平倉', 'Open') : rec.slip_pct}</span>
                          </span>
                        </td>
                        <td style={{ textAlign: 'right' }}>
                          <button
                            type="button"
                            className="row-ghost-btn"
                            onClick={() => navigate(`/charts?symbol=${encodeURIComponent(disp.code)}`)}
                          >
                            2K <IconArrowUpRight size={11} />
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="empty-inline">{t('近期尚無 T+1 執行紀錄。', 'No recent T+1 executions.')}</div>
          )}
        </section>}

        {demoMode.isDemo ? (
          <>
            {review && <BacktestSummary review={review} />}
            {filings?.universe === 'demo_equities' && !!filings.universe_size && filings.both_covered != null && (
              <button className="text-link-btn filing-link" type="button"
                onClick={() => navigate(`/ops?lang=${isEn ? 'en' : 'zh-TW'}#filing-coverage`)}>
                {filings.roe_covered === filings.universe_size && filings.missing_fscore_codes?.length === 1 &&
                 filings.missing_fscore_codes[0] === '2881' ? t(
                  `申報月份 ${filings.required_filing_month} · ROE ${filings.roe_covered}/${filings.universe_size} · 一般企業財務檢查 ${filings.fscore_covered}/${filings.universe_size - 1} · 金控另列`,
                  `${filings.required_filing_month} filings · ROE ${filings.roe_covered}/${filings.universe_size} · Nonfinancial checks ${filings.fscore_covered}/${filings.universe_size - 1} · Holdings separate`
                ) : t(`申報月份 ${filings.required_filing_month} · ROE 與財務分數齊備 ${filings.both_covered}/${filings.universe_size} 檔 · 查看明細`,
                   `${filings.required_filing_month} filings · ROE and quarterly score for ${filings.both_covered}/${filings.universe_size} equities · Inspect coverage`)}
                <IconArrowUpRight size={13} />
              </button>
            )}
          </>
        ) : (
          !firstRun && <section className="infra-strip" aria-label={t('官方資料鏈與管線健康度', 'Infrastructure & Data Chain')}>
            <div className="infra-cell">
              <span className="k">{t('官方資料鏈', 'Official Data Chain')}</span>
              <span
                className="v mono"
                style={{
                  color: data.health?.data_health?.daily_chain?.status === 'ok' ? 'var(--sys-nominal)' : 'var(--regime-defense)',
                }}
              >
                {data.health?.data_health?.daily_chain?.status === 'ok'
                  ? domains ? t(`${domains} 個來源正常`, `${domains} sources OK`) : t('檢查正常', 'Checks OK')
                  : data.health?.data_health?.daily_chain?.status ?? '—'}
              </span>
            </div>
            <div className="infra-cell">
              <span className="k">{t('基本面 PIT 覆蓋', 'Fundamentals PIT')}</span>
              <span className="v mono">
                {data.health?.data_health?.fundamentals?.coverage_pct != null
                  ? `${data.health.data_health.fundamentals.coverage_pct}% (${data.health.data_health.fundamentals.both_covered}/${data.health.data_health.fundamentals.universe_size})`
                  : '—'}
              </span>
            </div>
            <div className="infra-cell">
              <span className="k">{t('Purged-CV ML / 排程', 'ML Engine & Jobs')}</span>
              <span
                className="v mono"
                style={{ color: data.health?.ml_model_status === 'Loaded' ? 'var(--sys-nominal)' : 'var(--regime-defense)' }}
              >
                {data.health?.ml_model_status ?? '—'}
                {data.schedules && data.schedules.length > 0
                  ? ` · ${data.schedules.length} ${t('排程', 'jobs')}`
                  : ''}
              </span>
            </div>
            <div className="infra-cell">
              <span className="k">{t('最近掃描管線', 'Latest Pipeline')}</span>
              <span className="v mono">
                {latestRun ? `${latestRun.run_date} · ${latestRun.universe_size} syms` : '—'}
              </span>
            </div>
          </section>
        )}
      </div>

      {/* ── RIGHT QUANT INSPECTOR RAIL (Zero BI Dials · Zero Duplicate Shortcuts) ── */}
      <aside className="editorial-rail" aria-label={t('風控閘門、即時訊號與稽核完整性', 'Risk Gate, Active Signals & Audit Integrity')}>
        {/* Rail Block 1: Risk Gate Multiplication Matrix */}
        <div className="rail-section">
          <div className="rail-head">
            <strong>{t('動態風控曝險閘門', 'Risk Gate Equation')}</strong>
            <span>{data.stratHealth?.has_closed_data ? `DD: ${data.stratHealth.drawdown_state || 'NORMAL'}` : 'STANDBY'}</span>
          </div>

          <div className="risk-equation" aria-label={t('淨曝險乘算公式', 'Net Exposure Equation')}>
            <div className="risk-eq-cell">
              <span className="risk-eq-k">{data.overview?.regime_symbol === '0050' ? t('0050 代理', '0050 proxy') : t('環境上限', 'Regime')}</span>
              <span className="risk-eq-v" style={{ color: exposure === 0 ? 'var(--regime-defense)' : 'var(--text-bright)' }}>
                {exposure != null ? `${exposure}%` : '—'}
              </span>
            </div>
            <span className="risk-eq-op" aria-hidden="true">×</span>
            <div className="risk-eq-cell">
              <span className="risk-eq-k">{t('健康係數', 'Sizing')}</span>
              <span className="risk-eq-v" style={{ color: dm?.is_triggered ? 'var(--sys-alert)' : 'var(--text-bright)' }}>
                {sizeFactor != null ? `${sizeFactor}x` : '—'}
              </span>
            </div>
            <span className="risk-eq-op" aria-hidden="true">=</span>
            <div className="risk-eq-cell is-net">
              <span className="risk-eq-k">{t('調整上限', 'Adj. cap')}</span>
              <span className="risk-eq-v" style={{ color: netExposure === 0 ? 'var(--regime-defense)' : 'var(--brand)' }}>
                {netExposure != null ? `${netExposure}%` : '—'}
              </span>
            </div>
          </div>

          {exposure == null && data.overview && (
            <div className="empty-inline">
              {t(`已取得 ${data.overview.regime_sessions ?? 0} 個交易日，判斷市場狀態至少需 60 日。`,
                 `${data.overview.regime_sessions ?? 0} sessions available. A regime requires at least 60.`)}
            </div>
          )}
          {exposure != null && <div className="regime-rail-3" role="status" aria-label={t('大盤三段曝險刻度', 'Regime Exposure Scale')}>
            <span className={exposure === 0 ? 'is-active-defense' : ''}>{t('空頭 0%', 'BEAR 0%')}</span>
            <span className={exposure === 50 ? 'is-active-mid' : ''}>{t('警戒 50%', 'CAUTION 50%')}</span>
            <span className={exposure === 100 ? 'is-active-bull' : ''}>{t('多頭 100%', 'BULL 100%')}</span>
          </div>}

          <div
            className={`risk-diag-box${
              dm?.is_triggered === true ? ' is-triggered' : dm?.is_triggered === false ? ' is-nominal' : ''
            }`}
          >
            <span
              className="risk-diag-title"
              style={{
                color:
                  dm?.is_triggered === true
                    ? 'var(--sys-alert)'
                    : dm?.is_triggered === false
                      ? 'var(--sys-nominal)'
                      : 'var(--text-mid)',
              }}
            >
              {dm?.is_triggered === true ? (
                <>
                  <IconAlertTriangle size={12} /> {t('衰減防護 · 已觸發', 'DECAY GUARD · TRIGGERED')}
                </>
              ) : dm?.is_triggered === false ? (
                <>
                  <IconCheckCircle size={12} /> {t('衰減防護 · 正常運作', 'DECAY GUARD · NOMINAL')}
                </>
              ) : (
                t('衰減防護 · 待評估', 'DECAY GUARD · STANDBY')
              )}
            </span>
            {dm?.reason && (
              <span className="risk-diag-reason">
                {review && t('全週期合併參考 · ', 'All horizons · ')}{localizeDecayReason(dm.reason, isEn)}
                {review && <div>{t('回測開倉依各週期分別檢查。', 'Backtest entries are checked per horizon.')}</div>}
              </span>
            )}
          </div>
        </div>

        {/* Rail Block 2: Borderless Hairline Active Signals */}
        <div className="rail-section">
          <div className="rail-head">
            <strong>
              {demoMode.isDemo ? t('歷史候選訊號', 'Historical candidates') : t('選股結果', 'Stock screen')}
              {signals && signals.length > 0 ? ` (${signals.length})` : ''}
            </strong>
            <button type="button" className="text-link-btn" onClick={() => navigate('/signals')}>
              {t('全部', 'All')} <IconArrowUpRight size={11.5} />
            </button>
          </div>

          {signals == null ? (
            <div className="empty-inline">
              {data.signalsMeta?.scan_skipped
                ? (data.signalsMeta.scan_failed ? t('無法讀取掃描紀錄。', 'Saved scan unreadable.') : t('尚無掃描紀錄。', 'No saved scan.'))
                : data.failedEndpoints.includes('signals')
                  ? t('無法取得掃描結果。', 'Scan unavailable.')
                  : t('載入訊號中…', 'Loading signals…')}
            </div>
          ) : signals.length > 0 ? (
            <div className="watchlist-stack">
              {signals.slice(0, 5).map((s, idx) => {
                const disp = formatTickerDisplay(s.stock_id, isEn);
                const conf = s.confidence_effective ?? s.confidence;
                const du = (s.direction || '').toUpperCase();
                const isLong = du === 'LONG' || (!du && s.short === 1);
                const isShort = du === 'SHORT' || (!du && s.short === -1);
                const dir = isShort ? t('空', 'SHORT') : isLong ? t('多', 'LONG') : '—';
                const pct = conf != null ? Math.max(0, Math.min(100, conf)) : 0;
                return (
                  <button
                    key={`${s.stock_id}-${idx}`}
                    type="button"
                    className="watchlist-row"
                    onClick={() => navigate(`/charts?symbol=${encodeURIComponent(disp.code)}`)}
                  >
                    <div className="wl-left">
                      <div className="wl-top">
                        <span className="ticker">{disp.code}</span>
                        <span className={`badge${isLong ? ' long' : isShort ? ' short' : ''}`}>{dir}</span>
                      </div>
                      <span className="wl-name">{disp.name || t('台股標的', 'TWSE Equity')}</span>
                    </div>
                    <div className="wl-right">
                      <span className="mono wl-price">
                        {s.signal_details?.close != null ? formatPriceCell(s.signal_details.close) : '—'}
                      </span>
                      <div className="wl-conf">
                        <div className="wl-bar">
                          <div className="wl-bar-fill" style={{ width: `${pct}%` }} />
                        </div>
                        <span className="mono">{conf != null ? conf.toFixed(1) : '—'}</span>
                      </div>
                    </div>
                  </button>
                );
              })}
              {signals.length > 1 && avgConf != null && (
                <div className="rail-meta-line">
                  <span>{t(`平均信心分數 (${signals.length} 檔)`, `Mean Confidence (${signals.length})`)}</span>
                  <span className="mono">{avgConf.toFixed(1)} pts</span>
                </div>
              )}
            </div>
          ) : (
            <div className="empty-inline">
              {review && scan && <div>{scan.date} · {t('具備行情', 'Eligible')} {scan.scanned_symbols} / {review.universe_size}</div>}
              {!review && data.signalsMeta?.scan_date && <div>{data.signalsMeta.scan_date}</div>}
              {t('這次掃描沒有候選標的。', 'No candidates in this scan.')}
              {!review && data.signalsMeta?.has_screen && (
                <div><a className="text-link-btn" href={`/decision?summary=1&lang=${isEn ? 'en' : 'zh-TW'}`}>
                  {t('查看未入選原因', 'Review exclusions')} →
                </a></div>
              )}
              {review && <button className="text-link-btn" type="button" onClick={() => navigate('/signals')}>
                {t(`回看全期 ${review.decisions.length} 筆決策`, `Explore ${review.decisions.length} decisions`)} →
              </button>}
            </div>
          )}
        </div>

        {/* Rail Block 3: Live OMS SHA-256 Cryptographic Audit Integrity */}
        <div className="rail-section">
          <div className="rail-head">
            <strong>{demoMode.isDemo ? t('獨立模擬帳戶', 'Separate paper account') : t('OMS SHA-256 稽核鏈', 'OMS Audit Integrity')}</strong>
            <button type="button" className="text-link-btn" onClick={() => navigate('/execution')}>
              {t('帳本', 'Journal')} <IconArrowUpRight size={11.5} />
            </button>
          </div>

          {auditJournal?.chain_valid && auditJournal.total_events === 0 ? (
            <div className="empty-inline">
              {demoMode.isDemo
                ? t('尚未送出模擬委託。練習交易不影響回測淨值，結束示範後會清除。', 'No paper orders yet. These trades are separate from backtest NAV and reset when the demo stops.')
                : t('尚無模擬委託紀錄。', 'No paper orders recorded.')}
            </div>
          ) : auditJournal ? (
            <div className="audit-ledger-block">
              <div className="audit-status-row">
                <span className={`badge ${auditJournal.chain_valid ? 'nominal' : 'alert'}`} style={{ gap: 4 }}>
                  <IconShield size={11} />
                  {auditJournal.chain_valid ? 'CHAIN_VALID' : 'TAMPER_DETECTED'}
                </span>
                <span className="mono" style={{ fontSize: '0.68rem', color: 'var(--text-dim)' }}>
                  {auditJournal.verdict}
                </span>
              </div>
              <div className="audit-kv-grid">
                <div className="audit-kv">
                  <span className="k">{t('雜湊頭 (SHA-256)', 'Head Hash')}</span>
                  <span className="v mono">{(auditJournal.head_hash ?? '').slice(0, 16) || 'GENESIS'}</span>
                </div>
                <div className="audit-kv">
                  <span className="k">{t('成交 / 拒單 / 斷頭', 'Fills / Rej / Liq')}</span>
                  <span className="v mono">
                    {auditJournal.fills ?? 0} / {auditJournal.rejections ?? 0} / {auditJournal.forced_liquidations ?? 0}
                  </span>
                </div>
                <div className="audit-kv">
                  <span className="k">{t('帳本總事件數', 'Total Ledger Events')}</span>
                  <span className="v mono">{auditJournal.total_events}</span>
                </div>
              </div>
            </div>
          ) : (
            <div className="empty-inline">{t('正在驗證 OMS 雜湊鏈...', 'Verifying OMS hash chain...')}</div>
          )}
        </div>
      </aside>
    </div>
  );
}
