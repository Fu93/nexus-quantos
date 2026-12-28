import { useEffect, useMemo } from 'react';
import { useData } from '../store/DataProvider';
import { Card, SectionHead } from '../components/primitives';
import EChart from '../components/EChart';
import { useTheme, getChartThemeColors } from '../theme/useTheme';
import { useLocale } from '../i18n/useLocale';
import type { EChartsOption, SeriesOption } from 'echarts';
import type { EquityPoint } from '../api/types';

function EquityChart({ curve }: { curve: EquityPoint[] }) {
  const { theme } = useTheme();
  const { t } = useLocale();
  const colors = useMemo(() => getChartThemeColors(theme), [theme]);

  const option = useMemo<EChartsOption | null>(() => {
    if (!curve || curve.length === 0) return null;

    const dates = curve.map((c) => c.date);
    const benchmarks = curve.map((c) => c.benchmark);
    const hasStrat = curve.some((c) => c.strategy !== null && c.strategy !== undefined);
    const strategies = hasStrat ? curve.map((c) => (c.strategy != null ? c.strategy : null)) : [];
    const bmName = t('TAIEX 累積報酬 (%)', 'TAIEX Cum. Return (%)');
    const stName = t('策略逐日淨值報酬 (%)', 'Marked-to-market return (%)');

    const seriesList: SeriesOption[] = [
      {
        name: bmName,
        type: 'line',
        data: benchmarks,
        smooth: false,
        symbol: 'none',
        itemStyle: { color: colors.benchmarkLine },
        lineStyle: { color: colors.benchmarkLine, width: 1.6 },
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
      seriesList.push({
        name: stName,
        type: 'line',
        data: strategies,
        smooth: false,
        symbol: 'none',
        itemStyle: { color: colors.primaryLine },
        lineStyle: { color: colors.primaryLine, width: 2.2 },
      });
    }

    return {
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'cross' },
        backgroundColor: colors.tooltipBg,
        borderColor: colors.tooltipBorder,
        textStyle: { color: colors.tooltipText },
        valueFormatter: (val: unknown) => (val != null ? Number(val).toFixed(2) : '--'),
      },
      legend: {
        data: hasStrat ? [bmName, stName] : [bmName],
        textStyle: { color: colors.legendText, fontSize: 12 },
        top: 0,
      },
      grid: { left: '4%', right: '3%', top: 38, bottom: 24, containLabel: true },
      xAxis: {
        type: 'category',
        data: dates,
        boundaryGap: false,
        axisLabel: { color: colors.axisLabel, fontSize: 11, rotate: 20 },
        axisLine: { lineStyle: { color: colors.splitLine } },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { color: colors.axisLabel, formatter: '{value}%', fontFamily: 'IBM Plex Mono, monospace' },
        splitLine: { lineStyle: { color: colors.splitLine } },
      },
      series: seriesList,
    };
  }, [curve, colors, theme, t]);

  if (!option) {
    return <div className="chart-empty" style={{ height: 260 }}>{t('無歷史淨值曲線資料', 'No historical equity curve')}</div>;
  }

  return <EChart option={option} height={260} />;
}

function MetricCell({ label, value, trend, trendColor, loading }: {
  label: string;
  value: React.ReactNode;
  trend?: React.ReactNode;
  trendColor?: string;
  loading?: boolean;
}) {
  // 僅在尚未取得任何資料（loading=true）時顯示 skeleton；空狀態誠實顯示 '--'
  const showSkel = Boolean(loading) && typeof value === 'string' && value === '--';
  return (
    <div className="metric-cell">
      <div className="lbl">{label}</div>
      <div className="val">{showSkel ? <span className="skel-line skeleton" style={{ display: 'inline-block', width: '60%' }} /> : value}</div>
      {trend && <div className="trend" style={trendColor ? { color: trendColor } : undefined}>{trend}</div>}
    </div>
  );
}

export default function Performance() {
  const { data, ensureSlice } = useData();
  const { t } = useLocale();
  useEffect(() => {
    ensureSlice('execStats');
  }, [ensureSlice]);
  const perf = data.performance;
  const health = data.health;
  const execStats = data.execStats;
  const curve = perf?.benchmark_valid === false ? [] : perf?.equity_curve ?? [];

  // TAIEX 120 日累積
  let taiexRet: string | null = null;
  let lastDate = '--';
  if (curve.length > 0) {
    const first = curve[0].benchmark;
    const last = curve[curve.length - 1].benchmark;
    // Backend /api/performance stores cumulative % returns (e.g. 0.0 -> +14.2);
    // compound accurately when first != 0 instead of dividing by tiny |first|.
    const denom = 1 + first / 100;
    const ret = Math.abs(first) < 1e-6 ? last : (denom > 0 ? ((1 + last / 100) / denom - 1) * 100 : last - first);
    taiexRet = Number.isFinite(ret) ? `${ret > 0 ? '+' : ''}${ret.toFixed(1)}%` : '--';
    lastDate = curve[curve.length - 1].date || '--';
  }

  const statusColor = (s: string) =>
    s === 'completed' || s === 'SUCCESS' ? 'var(--ok)' : s === 'partial' ? 'var(--warn)' : 'var(--text-mid)';
  const regimeColor = (r: string) =>
    r === 'bull' ? 'var(--gain)' : r === 'bear' ? 'var(--regime-defense)' : 'var(--warn)';

  return (
    <div className="view">
      <SectionHead
        title={t('策略與加權指數', 'Strategy and TAIEX')}
        sub={perf?.basis === 'benchmark_only' ? t('缺少逐日淨值，僅顯示加權指數。', 'Only the benchmark has daily observations.')
          : curve.length ? `${curve[0].date} – ${lastDate} · ${curve.length} ${t('個共同收盤日', 'common closes')}` : undefined}
      />

      <Card className="perf-chart-card" style={{ marginBottom: 18 }}>
        <EquityChart curve={curve} />
      </Card>

      <div className="grid grid-2">
        <Card title={t('系統真實指標 (直接計算自本機數據)', 'Verified Local System Metrics')}>
          <div className="metric-grid">
            <MetricCell
              label={t('加權指數區間報酬', 'TAIEX period return')}
              value={taiexRet ?? '--'}
              trend={taiexRet ? t(`截至 ${lastDate}`, `As of ${lastDate}`) : t('載入中...', 'Loading...')}
              trendColor="var(--text-dim)"
            />
            <MetricCell
              label={t('price_cache 檔數', 'price_cache Files')}
              value={health?.price_cache_count ? `${health.price_cache_count}` : '--'}
              trend={t('本機 CSV 快取', 'Local CSV cache')}
              trendColor="var(--text-mid)"
            />
            <MetricCell
              label={t('最近交易日', 'Latest Trading Day')}
              value={lastDate}
              trend={t('最後有價日', 'Last printed bar')}
              trendColor="var(--text-dim)"
            />
            <MetricCell
              label={t('系統滑價假設', 'Slippage Assumption')}
              value={execStats?.sys_slippage_pct != null ? `${execStats.sys_slippage_pct}%` : '--'}
              trend="engine.py SLIPPAGE"
              trendColor="var(--text-mid)"
            />
            <MetricCell
              label={t('單次往返成本', 'Round-Trip Cost')}
              value={execStats?.round_trip_cost_pct != null ? `~${execStats.round_trip_cost_pct}%` : '--'}
              trend="fee+tax+slip (engine.py)"
              trendColor="var(--warn)"
            />
            <MetricCell
              label={t('ML 模型狀態', 'ML Model Status')}
              value={health?.ml_model_status === 'Loaded' ? t('已載入', 'Loaded') : t('未找到', 'Missing')}
              trend={health?.ml_model_provenance?.cv_method ?? 'XGBoost v1'}
              trendColor={health?.ml_model_status === 'Loaded' ? 'var(--ok)' : 'var(--warn)'}
            />
          </div>
        </Card>

        <Card title={t('每日管線執行記錄 (strategy.db · pipeline_runs)', 'Daily Pipeline Runs (strategy.db · pipeline_runs)')}>
          {data.pipelineRuns && data.pipelineRuns.length > 0 ? (
            data.pipelineRuns.slice(0, 8).map((r, i) => (
              <div className="pipeline-list-item" key={`${r.run_date ?? r.run_id ?? i}`}>
                <span style={{ color: 'var(--text-mid)' }}>{r.run_date || r.run_id}</span>
                <span style={{ color: statusColor(r.status) }}>{r.status}</span>
                <span style={{ color: regimeColor(r.regime) }}>{r.regime}</span>
                <span style={{ color: 'var(--text-dim)' }}>{t(`宇宙 ${r.universe_size} 檔`, `Univ ${r.universe_size}`)}</span>
                <span style={{ color: r.signal_count > 0 ? 'var(--gain)' : 'var(--text-dim)' }}>
                  {t(`訊號 ${r.signal_count} 檔`, `Sig ${r.signal_count}`)}
                </span>
              </div>
            ))
          ) : (
            <div className="empty-msg">
              {data.pipelineRuns ? t('尚無管線記錄', 'No pipeline runs recorded') : t('載入中...', 'Loading...')}
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}
