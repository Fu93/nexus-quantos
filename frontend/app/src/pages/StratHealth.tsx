import { useMemo } from 'react';
import { useData } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';
import { localizeHealthReason } from '../i18n/localizeData';
import { Card, SectionHead } from '../components/primitives';
import { IconAlertTriangle } from '../components/Icons';
import EChart from '../components/EChart';
import { useTheme, getChartThemeColors } from '../theme/useTheme';
import type { EChartsOption } from 'echarts';

const LEVEL_COLORS: Record<string, string> = {
  HEALTHY: 'var(--sys-nominal)',
  CAUTION: 'var(--regime-defense)',
  WATCH: 'var(--regime-defense)',
  WARNING: 'var(--sys-alert)',
  CRITICAL: 'var(--sys-alert)',
};

function KpiCard({ title, value, unit, note, noteColor, valueStyle }: {
  title: string;
  value: React.ReactNode;
  unit?: React.ReactNode;
  note?: React.ReactNode;
  noteColor?: string;
  valueStyle?: React.CSSProperties;
}) {
  return (
    <Card title={title} style={{ textAlign: 'center' }}>
      <div className="kpi-row" style={{ justifyContent: 'center' }}>
        <span className="kpi-num" style={{ fontSize: '2rem', ...valueStyle }}>{value}</span>
        {unit && <span style={{ fontSize: '1rem', color: 'var(--text-mid)' }}>{unit}</span>}
      </div>
      {note && <div className="kpi-note" style={noteColor ? { color: noteColor } : undefined}>{note}</div>}
    </Card>
  );
}

export default function StratHealth() {
  const { data } = useData();
  const { theme } = useTheme();
  const { isEn, t } = useLocale();
  const colors = useMemo(() => getChartThemeColors(theme), [theme]);
  const sh = data.stratHealth;
  const cap = data.overview?.exposure;
  const pause = cap === 0 || data.factors?.decay_monitor?.is_triggered === true ||
    sh?.position_size_factor === 0 || sh?.can_open_new === false;
  const gateNote = pause ? t('策略暫停開倉', 'Strategy entries paused')
    : sh?.can_open_new === true ? t('健康檢查通過，仍須風控核准', 'Health check passed. Risk approval required.')
    : t('等待風控資料', 'Risk state pending');

  const hasData = sh?.has_closed_data === true && (sh?.closed_trade_count ?? 0) > 0;
  const lc = (sh?.level && LEVEL_COLORS[sh.level]) || 'var(--text-mid)';

  const history = sh?.rolling_history ?? [];
  const daily = sh?.daily_equity ?? [];
  const { winOpt, sharpeOpt, equityOpt } = useMemo(() => {
    if (!daily.length && !history.length) return { winOpt: null, sharpeOpt: null, equityOpt: null };
    const dates = history.map((h) => h.date);
    const winRates = history.map((h) => h.win_rate_20t);
    const sharpes = history.map((h) => h.sharpe_20t);
    const equities = daily.map((h) => h.total_equity);
    const nominalStroke = theme === 'dark' ? '#38bdf8' : '#0369a1';
    const nominalFill = theme === 'dark' ? 'rgba(56,189,248,0.12)' : 'rgba(3,105,161,0.08)';
    const jadeStroke = theme === 'dark' ? '#2cc4a2' : '#0e7660';
    const jadeFill = theme === 'dark' ? 'rgba(44,196,162,0.12)' : 'rgba(14,118,96,0.08)';
    const amberFill = theme === 'dark' ? 'rgba(229,169,59,0.12)' : 'rgba(154,101,16,0.08)';

    const base = {
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis' as const,
        axisPointer: { type: 'cross' as const },
        backgroundColor: colors.tooltipBg,
        borderColor: colors.tooltipBorder,
        textStyle: { color: colors.tooltipText, fontFamily: 'IBM Plex Mono, monospace', fontSize: 11.5 },
      },
      grid: { left: 52, right: 16, top: 18, bottom: 42 },
      xAxis: {
        type: 'category' as const,
        data: dates,
        axisLabel: { color: colors.axisLabel, fontSize: 10, rotate: 28, fontFamily: 'IBM Plex Mono, monospace' },
        axisLine: { lineStyle: { color: colors.splitLine } },
        boundaryGap: false,
      },
    };

    const winOpt: EChartsOption = {
      ...base,
      yAxis: {
        type: 'value',
        axisLabel: { color: colors.axisLabel, formatter: '{value}%', fontFamily: 'IBM Plex Mono, monospace' },
        splitLine: { lineStyle: { color: colors.splitLine } },
      },
      series: [
        {
          name: t('勝率', 'Win Rate'),
          type: 'line',
          data: winRates,
          smooth: 0.16,
          lineStyle: { color: jadeStroke, width: 2 },
          areaStyle: { color: jadeFill },
          symbol: 'none',
        },
      ],
    };

    const sharpeOpt: EChartsOption = {
      ...base,
      yAxis: {
        type: 'value',
        axisLabel: { color: colors.axisLabel, fontFamily: 'IBM Plex Mono, monospace' },
        splitLine: { lineStyle: { color: colors.splitLine } },
      },
      series: [
        {
          name: 'Sharpe',
          type: 'line',
          data: sharpes,
          smooth: 0.16,
          lineStyle: { color: colors.amberLine, width: 2 },
          areaStyle: { color: amberFill },
          symbol: 'none',
          markLine: {
            silent: true,
            symbol: 'none',
            lineStyle: { color: colors.zeroLine, type: 'solid', width: 1 },
            label: { show: false },
            data: [{ yAxis: 0 }],
          },
        },
      ],
    };

    const equityOpt: EChartsOption = {
      ...base,
      xAxis: { ...base.xAxis, data: daily.map(h => h.date) },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: {
          color: colors.axisLabel,
          fontFamily: 'IBM Plex Mono, monospace',
          formatter: (v: number) => (isEn ? `${(v / 1e6).toFixed(3)}M` : `${v / 1e4}萬`),
        },
        splitLine: { lineStyle: { color: colors.splitLine } },
      },
      series: [
        {
          name: t('淨值 (TWD)', 'Equity (TWD)'),
          type: 'line',
          data: equities,
          smooth: false,
          lineStyle: { color: nominalStroke, width: 2 },
          areaStyle: { color: nominalFill },
          symbol: 'none',
        },
      ],
    };

    return {
      winOpt: history.length ? winOpt : null, sharpeOpt: history.length ? sharpeOpt : null,
      equityOpt: daily.length ? equityOpt : null,
    };
  }, [daily, history, colors, theme, isEn, t]);

  if (!sh) {
    return (
      <div className="view">
        <SectionHead
          title={t('策略健康度監控', 'Strategy Health Monitor')}
          sub={t('滾動勝率、夏普比率與資產曲線 — 來自 HealthMonitor + DrawdownGuard', 'Rolling win rate, Sharpe ratio & equity curve (HealthMonitor + DrawdownGuard)')}
        />
        <div className="loading-placeholder">{t('載入中...', 'Loading...')}</div>
      </div>
    );
  }

  return (
    <div className="view">
      <SectionHead
        title={t('策略健康度監控', 'Strategy Health Monitor')}
        sub={t('滾動勝率、夏普比率與資產曲線 — 來自 HealthMonitor + DrawdownGuard', 'Rolling win rate, Sharpe ratio & equity curve (HealthMonitor + DrawdownGuard)')}
        right={
          <span
            className="status-pill"
            style={{
              color: lc,
              borderColor: lc,
              background: 'var(--bg-raised)',
            }}
          >
            {hasData ? sh.level : t('等待交易資料', 'AWAITING TRADES')}
          </span>
        }
      />

      <div className="grid grid-4" style={{ marginBottom: 18 }}>
        <KpiCard
          title={t('健康度評分', 'Health Score')}
          value={hasData ? sh.score ?? '—' : '--'}
          note={hasData ? sh.level : t('等待交易資料', 'Awaiting trades')}
          noteColor={hasData ? lc : 'var(--text-mid)'}
          valueStyle={{ color: hasData ? lc : undefined }}
        />
        <KpiCard
          title={t('全週期近 20 筆出場勝率', 'Last 20 exits · all horizons')}
          value={hasData ? sh.win_rate_short ?? t('樣本不足', 'Collecting exits') : '--'}
          unit={sh?.win_rate_short != null ? "%" : undefined}
          note={`${t('近 60 筆', 'Last 60 exits')} ${hasData ? (sh.win_rate_long ?? '--') : '--'} %`}
          noteColor={hasData && (sh.win_rate_short ?? 0) >= 50 ? 'var(--ok)' : 'var(--warn)'}
        />
        <KpiCard
          title={t('健康度倉位乘數', 'Health sizing multiplier')}
          value={hasData ? sh.position_size_factor : '--'}
          unit="×"
          note={gateNote}
          noteColor={pause ? 'var(--warn)' : 'var(--text-mid)'}
        />
        <KpiCard
          title={t('距全期高點回撤', 'Current drawdown')}
          value={hasData ? sh.drawdown_pct ?? '--' : '--'}
          unit="%"
          note={hasData && sh.drawdown_pct != null ? sh.drawdown_state : t('缺少每日淨值', 'Daily equity unavailable')}
          noteColor={
            hasData
              ? (sh.drawdown_pct ?? 0) < 10
                ? 'var(--ok)'
                : (sh.drawdown_pct ?? 0) < 20
                  ? 'var(--warn)'
                  : 'var(--crit)'
              : 'var(--text-mid)'
          }
        />
      </div>

      {hasData && (sh.consecutive_losses ?? 0) >= 3 && (
        <div className="inline-alert-row" style={{ marginBottom: 18 }}>
          <IconAlertTriangle size={14} style={{ color: 'var(--sys-alert)', flexShrink: 0 }} />
          <span>
            {t(
              `連續虧損 ${sh.consecutive_losses} 筆！DrawdownGuard 已降低倉位乘數至 ${sh.position_size_factor}×`,
              `${sh.consecutive_losses} consecutive losses — DrawdownGuard scaled position size to ${sh.position_size_factor}x`,
            )}
          </span>
        </div>
      )}

      <div className="grid grid-2-eq" style={{ marginBottom: 18 }}>
        <Card title={t('滾動 20T 勝率走勢', 'Rolling 20-Trade Win Rate')}>
          {winOpt ? (
            <EChart option={winOpt} height={260} />
          ) : (
            <div className="chart-empty" style={{ height: 260 }}>
              {t('需累積 20 筆平倉', 'Requires 20 exits')}
            </div>
          )}
        </Card>
        <Card title={t('滾動 20T 夏普比率', 'Rolling 20-Trade Sharpe Ratio')}>
          {sharpeOpt ? (
            <EChart option={sharpeOpt} height={260} />
          ) : (
            <div className="chart-empty" style={{ height: 260 }}>
              {t('需累積 20 筆平倉', 'Requires 20 exits')}
            </div>
          )}
        </Card>
      </div>

      <Card style={{ marginBottom: 18 }}>
        <div className="card-title">{t('逐日收盤淨值', 'Daily closing NAV')} · {daily[0]?.date} – {daily.at(-1)?.date}</div>
        {equityOpt ? (
          <EChart option={equityOpt} height={260} />
        ) : (
          <div className="chart-empty" style={{ height: 260 }}>
            {t('尚無每日淨值紀錄', 'Daily equity unavailable')}
          </div>
        )}
      </Card>

      <Card>
        <div className="card-title">{t('HealthMonitor 評估結論', 'HealthMonitor Assessment')}</div>
        <div style={{ marginBottom: 10 }}>
          <span style={{ fontSize: 12, color: 'var(--text-mid)', marginRight: 18 }}>
            {t('平均盈虧 (短期)', 'Mean PnL (Short)')}: <span style={{ color: 'var(--text)' }}>{hasData ? sh.avg_pnl_short : '--'}</span>%
          </span>
          <span style={{ fontSize: 12, color: 'var(--text-mid)', marginRight: 18 }}>
            {t('盈虧比', 'Profit Factor')}: <span style={{ color: 'var(--text)' }}>{hasData ? (sh.profit_factor ?? '--') : '--'}</span>
          </span>
          <span style={{ fontSize: 12, color: 'var(--text-mid)' }}>
            {t('連續虧損', 'Consecutive Losses')}: <span style={{ color: 'var(--text)' }}>{hasData ? (sh.consecutive_losses ?? '--') : '0'}</span>
          </span>
        </div>
        <div style={{ fontSize: 13, color: 'var(--text-mid)', lineHeight: 2 }}>
          {hasData ? (
            sh.reasons && sh.reasons.length > 0 ? (
              sh.reasons.map((r, i) => (
                <span key={i} className="mono" style={{ display: 'inline-block', marginRight: 18, marginBottom: 4, fontSize: 12 }}>
                  • {localizeHealthReason(r, isEn)}
                </span>
              ))
            ) : (
              <span style={{ color: 'var(--ok)' }}>
                {t('無特別診斷原因。策略運行正常。', 'No risk flags. Strategy operating normally.')}
              </span>
            )
          ) : (
            t(
              '尚無已出場交易記錄，暫無法評估策略健康度。待首筆平倉出場後，滾動勝率、夏普與資產曲線將自動繪製。',
              'No closed trades yet. Rolling win rate, Sharpe, and equity charts render automatically upon first exit.',
            )
          )}
        </div>
      </Card>
    </div>
  );
}
