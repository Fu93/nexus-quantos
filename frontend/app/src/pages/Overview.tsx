import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type { EChartsOption, SeriesOption } from 'echarts';
import { useData, useRealtimeMarket, useTrustState } from '../store/DataProvider';
import { api } from '../api/client';
import type { OmsAuditJournalData } from '../api/types';
import CountUp from '../components/CountUp';
import EChart from '../components/EChart';
import { useTheme, getChartThemeColors } from '../theme/useTheme';
import { useLocale } from '../i18n/useLocale';
import {
  IconAlertTriangle,
  IconArrowUpRight,
  IconCheckCircle,
  IconShield,
} from '../components/Icons';

const EN_SYMBOL_NAMES: Record<string, string> = {
  '2330': 'TSMC',
  '2454': 'MediaTek',
  '2317': 'Hon Hai',
  '2382': 'Quanta',
  '2603': 'Evergreen',
  '2881': 'Fubon Financial',
  '2882': 'Cathay Financial',
  '2308': 'Delta Electronics',
  '2412': 'Chunghwa Telecom',
  '3711': 'ASE Technology',
  '0050': 'Taiwan 50 ETF',
  '0056': 'High Div ETF',
  TWII: 'TAIEX',
};

function formatTickerDisplay(rawStockId: string, isEn: boolean): { code: string; name: string } {
  const parts = rawStockId.trim().split(/\s+/);
  const code = parts[0] || rawStockId;
  const zhName = parts.slice(1).join(' ');
  if (isEn) {
    return { code, name: EN_SYMBOL_NAMES[code] || '' };
  }
  return { code, name: zhName };
}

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
  if (val == null || val === '') return t('凍結盤後基準', 'EOD Benchmark');
  const num = typeof val === 'number' ? val : Number(String(val).replace(/,/g, '').trim());
  if (!Number.isFinite(num) || num <= 0) return t('凍結盤後基準', 'EOD Benchmark');
  const billionsTwd = num / 10;
  return t(`成交 ${Math.round(num).toLocaleString()} 億`, `NT$${billionsTwd.toFixed(1)}B Vol`);
}

function localizeDecayReason(reason: string | null | undefined, isEn: boolean): string {
  if (!reason) return '';
  if (!isEn) return reason;
  let out = reason;
  const pairs: Array<[string, string]> = [
    ['滾動 Sharpe ', 'Rolling Sharpe '],
    ['低於底線 ', 'below floor '],
    ['滾動勝率 ', 'Rolling win rate '],
    ['低於門檻 ', 'below threshold '],
    ['連續虧損 ', 'Consecutive losses '],
    ['次', ' trades'],
    ['正常運作', 'Operating within normal guardrails'],
    ['資料不足', 'Insufficient closed-trade history'],
  ];
  for (const [zh, en] of pairs) {
    out = out.replaceAll(zh, en);
  }
  return out;
}

/**
 * Bespoke Swiss Quant Ledger x Graphite Instrument Executive Overview.
 * - Zero carditis: edge-to-edge hairlines, re-based window chart with Defense Cap shading.
 * - Strict semantic channel separation (Market Crimson/Jade vs Defense Amber vs Alert Vermilion vs Nominal Steel Blue).
 * - Above-the-fold layout at 1440x900 including 4-column Infra & Data Integrity Strip.
 */
export default function Overview() {
  const { data } = useData();
  const rt = useRealtimeMarket();
  const { ok, unknown, problems, demoMode } = useTrustState();
  const navigate = useNavigate();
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

  // Frozen snapshot stays strictly locked to deterministic EOD overview data
  const twseClose =
    !demoMode.isDemo && rt?.data?.index != null ? rt.data.index : data.overview?.twse_close;
  const twseChange =
    !demoMode.isDemo && rt?.data?.changePct != null ? rt.data.changePct : data.overview?.twse_change;
  const rawVolume =
    !demoMode.isDemo && rt?.data?.volumeBillion != null
      ? rt.data.volumeBillion
      : data.overview?.volume_billion;
  const volumeLabel = formatVolumeBillion(rawVolume, t);

  const exposure = data.overview?.exposure ?? null;
  const regimeName = data.overview?.regime?.regime ?? 'sideway';
  const signals = data.signals;
  const knownConfs = (signals ?? [])
    .map((s) => s.confidence_effective ?? s.confidence)
    .filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
  const avgConf =
    knownConfs.length > 0
      ? knownConfs.reduce((acc, v) => acc + v, 0) / knownConfs.length
      : null;

  const dm = data.factors?.decay_monitor;
  const winRateStr =
    dm?.win_rate != null && !Number.isNaN(dm.win_rate)
      ? `${(dm.win_rate * 100).toFixed(1)}%`
      : '—';
  const sharpeStr =
    dm?.sharpe != null && !Number.isNaN(dm.sharpe)
      ? dm.sharpe.toFixed(2)
      : '—';

  const loading = !data.overview;
  const latestRun = data.pipelineRuns && data.pipelineRuns.length > 0 ? data.pipelineRuns[0] : null;

  // Re-base 30D / 60D / 120D window cleanly to 0.00% on the slice's first bar
  const fullCurve = data.performance?.equity_curve ?? [];
  const curve = useMemo(() => {
    if (!fullCurve || fullCurve.length === 0) return [];
    const sliced = rangeDays >= fullCurve.length ? fullCurve : fullCurve.slice(-rangeDays);
    if (sliced.length === 0) return [];
    const b0Factor = 1 + (sliced[0].benchmark ?? 0) / 100;
    const firstStratVal = sliced.find((p) => p.strategy != null)?.strategy ?? null;
    const s0Factor = firstStratVal != null ? 1 + firstStratVal / 100 : null;
    const needRebase = rangeDays < fullCurve.length;

    return sliced.map((p) => {
      const bm = needRebase && b0Factor > 0
        ? Number((((1 + p.benchmark / 100) / b0Factor - 1) * 100).toFixed(2))
        : p.benchmark;
      const st =
        p.strategy == null
          ? null
          : needRebase && s0Factor != null && s0Factor > 0
            ? Number((((1 + p.strategy / 100) / s0Factor - 1) * 100).toFixed(2))
            : p.strategy;
      return { date: p.date, benchmark: bm, strategy: st };
    });
  }, [fullCurve, rangeDays]);

  const latestPoint = curve.length > 0 ? curve[curve.length - 1] : null;
  const stratNavPct = latestPoint?.strategy != null ? latestPoint.strategy : null;
  const bmPct = latestPoint?.benchmark != null ? latestPoint.benchmark : null;
  const excessAlphaPct =
    stratNavPct != null && bmPct != null ? stratNavPct - bmPct : null;

  const equityOpt = useMemo<EChartsOption | null>(() => {
    if (!curve || curve.length === 0) return null;
    const dates = curve.map((c) => c.date);
    const benchmarks = curve.map((c) => c.benchmark);
    const hasStrat = curve.some((c) => c.strategy !== null && c.strategy !== undefined);
    const strategies = hasStrat ? curve.map((c) => (c.strategy != null ? c.strategy : null)) : [];

    // Detect trailing flat-NAV protection window when Bear Defense / 0% Cap is active
    let defenseStartDate: string | null = null;
    if (hasStrat && (regimeName === 'bear' || exposure === 0) && strategies.length >= 10) {
      const lastVal = strategies[strategies.length - 1];
      if (lastVal != null) {
        let idx = strategies.length - 1;
        while (idx > 0 && strategies[idx - 1] === lastVal) {
          idx -= 1;
        }
        // Only annotate if strategy remained flat for at least 10 bars while benchmark moved
        if (strategies.length - 1 - idx >= 10) {
          defenseStartDate = dates[idx];
        }
      }
    }

    const bmName = t('TAIEX 累積報酬', 'TAIEX Benchmark');
    const stName = t('策略真實淨值', 'Strategy Realized NAV');
    const defenseLabel = t('防禦空倉保護 (0% 上限)', 'DEFENSE CAP · 0% EXP');

    const series: SeriesOption[] = [
      {
        name: bmName,
        type: 'line',
        data: benchmarks,
        smooth: 0.14,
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
        smooth: 0.12,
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
        ...(defenseStartDate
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
                data: [[{ name: defenseLabel, xAxis: defenseStartDate }, { xAxis: dates[dates.length - 1] }]],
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
  }, [curve, colors, theme, t, regimeName, exposure]);

  const sizeFactor =
    data.stratHealth?.has_closed_data ? (data.stratHealth.position_size_factor ?? 1) : null;
  const netExposure =
    exposure != null && sizeFactor != null
      ? Math.round(exposure * sizeFactor)
      : exposure;

  const execRows = (data.execution ?? []).slice(0, 5);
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

        {!ok && !demoMode.isDemo && (
          <div className="inline-alert-row">
            <IconAlertTriangle size={14} style={{ color: 'var(--sys-alert)', flexShrink: 0 }} />
            <span>
              <b>{unknown ? t('系統狀態未知', 'Status Unknown') : t('系統需注意', 'Attention Required')}:</b>{' '}
              {problems.join(' · ')}
            </span>
          </div>
        )}

        {/* 1. Unified Hero Ledger Metrics + Interactive Re-Based Chart */}
        <section className="hero-ledger-block" aria-label={t('大盤基準與淨值表現', 'Benchmark and Realized NAV')}>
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
                <span className="mono">{volumeLabel}</span>
                {excessAlphaPct != null && (
                  <>
                    <span aria-hidden="true">·</span>
                    <span>
                      {t(`相對超額 Alpha (${rangeDays}D)`, `Alpha (${rangeDays}D)`)}{' '}
                      <strong
                        className="mono"
                        style={{ color: excessAlphaPct >= 0 ? 'var(--gain)' : 'var(--loss)' }}
                      >
                        {excessAlphaPct >= 0 ? '+' : ''}
                        {excessAlphaPct.toFixed(1)}%
                      </strong>
                    </span>
                  </>
                )}
              </div>
            </div>

            <div className="hero-inline-stats">
              <div className="inline-stat">
                <span className="k">{t(`策略淨值 (${rangeDays}D)`, `Strategy NAV (${rangeDays}D)`)}</span>
                <span className="v mono">
                  {stratNavPct != null ? `${stratNavPct >= 0 ? '+' : ''}${stratNavPct.toFixed(2)}%` : '—'}
                </span>
              </div>
              <div className="inline-stat">
                <span className="k">{t('滾動勝率 (20T)', 'Win Rate (20T)')}</span>
                <span className="v mono">{winRateStr}</span>
              </div>
              <div className="inline-stat">
                <span className="k">{t('滾動 Sharpe', 'Rolling Sharpe')}</span>
                <span className="v mono">{sharpeStr}</span>
              </div>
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
                  '尚無回測淨值曲線（於系統維運執行管線或種入示範快照即可顯示）',
                  'No equity curve yet — run pipeline in System Ops or seed demo snapshot.',
                )}
              </div>
            )}
          </div>
        </section>

        {/* 2. Clean Tabular T+1 Execution Ledger (Side·Horizon + Split Entry/Exit + Inline Return Bar) */}
        <section className="hairline-section" aria-label={t('最近 T+1 執行紀錄', 'Recent T+1 Executions')}>
          <div className="hairline-section-head">
            <div>
              <h2>{t('最近 T+1 實單帳本', 'Recent T+1 Executions')}</h2>
              <p className="hairline-sub">
                {t('嚴格 T+1 開盤成交與保守止損優先對帳', 'Strict T+1 open fills with conservative SL-first reconciliation')}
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
        </section>

        {/* 3. Hairline 4-Column Infrastructure & Data Integrity Strip (Above the 900px Fold) */}
        <section className="infra-strip" aria-label={t('官方資料鏈與管線健康度', 'Infrastructure & Data Chain')}>
          <div className="infra-cell">
            <span className="k">{t('官方資料鏈 (8 域)', 'Official Data Chain')}</span>
            <span
              className="v mono"
              style={{
                color: data.health?.data_health?.daily_chain?.status === 'ok' ? 'var(--sys-nominal)' : 'var(--regime-defense)',
              }}
            >
              {data.health?.data_health?.daily_chain?.status === 'ok'
                ? t('8 域正常 · TWSE/TPEx', '8/8 Nominal · TWSE')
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
              <span className="risk-eq-k">{t('環境上限', 'Regime')}</span>
              <span className="risk-eq-v" style={{ color: exposure === 0 ? 'var(--regime-defense)' : 'var(--text-bright)' }}>
                {exposure != null ? `${exposure}%` : '—'}
              </span>
            </div>
            <span className="risk-eq-op" aria-hidden="true">×</span>
            <div className="risk-eq-cell">
              <span className="risk-eq-k">{t('衰減係數', 'Decay')}</span>
              <span className="risk-eq-v" style={{ color: dm?.is_triggered ? 'var(--sys-alert)' : 'var(--text-bright)' }}>
                {sizeFactor != null ? `${sizeFactor}x` : '—'}
              </span>
            </div>
            <span className="risk-eq-op" aria-hidden="true">=</span>
            <div className="risk-eq-cell is-net">
              <span className="risk-eq-k">{t('淨曝險', 'Net Exp')}</span>
              <span className="risk-eq-v" style={{ color: netExposure === 0 ? 'var(--regime-defense)' : 'var(--brand)' }}>
                {netExposure != null ? `${netExposure}%` : '—'}
              </span>
            </div>
          </div>

          <div className="regime-rail-3" role="status" aria-label={t('大盤三段曝險刻度', 'Regime Exposure Scale')}>
            <span className={exposure === 0 ? 'is-active-defense' : ''}>{t('空頭 0%', 'BEAR 0%')}</span>
            <span className={exposure === 50 ? 'is-active-mid' : ''}>{t('中性 50%', 'MID 50%')}</span>
            <span className={exposure === 100 ? 'is-active-bull' : ''}>{t('多頭 100%', 'BULL 100%')}</span>
          </div>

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
              <span className="risk-diag-reason">{localizeDecayReason(dm.reason, isEn)}</span>
            )}
          </div>
        </div>

        {/* Rail Block 2: Borderless Hairline Active Signals */}
        <div className="rail-section">
          <div className="rail-head">
            <strong>
              {t('今日強勢訊號', 'Active Signals')}
              {signals && signals.length > 0 ? ` (${signals.length})` : ''}
            </strong>
            <button type="button" className="text-link-btn" onClick={() => navigate('/signals')}>
              {t('全部', 'All')} <IconArrowUpRight size={11.5} />
            </button>
          </div>

          {signals == null ? (
            <div className="empty-inline">{t('載入今日訊號中...', 'Loading signals...')}</div>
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
            <div className="empty-inline">{t('今日掃描無符合進場門檻之標的。', 'No symbols passed today entry gate.')}</div>
          )}
        </div>

        {/* Rail Block 3: Live OMS SHA-256 Cryptographic Audit Integrity */}
        <div className="rail-section">
          <div className="rail-head">
            <strong>{t('OMS SHA-256 稽核鏈', 'OMS Audit Integrity')}</strong>
            <button type="button" className="text-link-btn" onClick={() => navigate('/execution')}>
              {t('帳本', 'Journal')} <IconArrowUpRight size={11.5} />
            </button>
          </div>

          {auditJournal ? (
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
