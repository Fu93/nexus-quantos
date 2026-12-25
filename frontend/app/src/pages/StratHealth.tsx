import { useMemo } from 'react';
import { useData } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';
import { Card, SectionHead } from '../components/primitives';
import EChart from '../components/EChart';
import { useTheme, getChartThemeColors } from '../theme/useTheme';
import type { EChartsOption } from 'echarts';

const LEVEL_COLORS: Record<string, string> = {
  HEALTHY: 'var(--ok)',
  CAUTION: 'var(--warn)',
  WARNING: '#ff9900',
  CRITICAL: 'var(--crit)',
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
  const { t } = useLocale();
  const colors = useMemo(() => getChartThemeColors(theme), [theme]);
  const sh = data.stratHealth;

  const hasData = sh?.has_closed_data === true && (sh?.closed_trade_count ?? 0) > 0;
  const lc = (sh?.level && LEVEL_COLORS[sh.level]) || 'var(--text-mid)';

  const history = sh?.rolling_history ?? [];
  const { winOpt, sharpeOpt, equityOpt } = useMemo(() => {
    if (history.length === 0) return { winOpt: null, sharpeOpt: null, equityOpt: null };
    const dates = history.map((h) => h.date);
    const winRates = history.map((h) => h.win_rate_20t);
    const sharpes = history.map((h) => h.sharpe_20t);
    const equities = history.map((h) => (h.equity / 10000).toFixed(2));

    const base = {
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis' as const,
        axisPointer: { type: 'cross' as const },
        backgroundColor: colors.tooltipBg,
        borderColor: colors.tooltipBorder,
        textStyle: { color: colors.tooltipText },
      },
      grid: { left: '14%', right: '4%', top: '10%', bottom: '16%' },
      xAxis: {
        type: 'category' as const,
        data: dates,
        axisLabel: { color: colors.axisLabel, fontSize: 10, rotate: 30 },
        axisLine: { lineStyle: { color: colors.splitLine } },
        boundaryGap: false,
      },
    };

    const winOpt: EChartsOption = {
      ...base,
      yAxis: {
        type: 'value',
        axisLabel: { color: colors.axisLabel, formatter: '{value}%' },
        splitLine: { lineStyle: { color: colors.splitLine } },
      },
      series: [
        {
          name: t('勝率', 'Win Rate'),
          type: 'line',
          data: winRates,
          smooth: true,
          lineStyle: { color: '#4ade80', width: 2 },
          areaStyle: { color: 'rgba(74,222,128,0.12)' },
          symbol: 'none',
        },
      ],
    };

    const sharpeOpt: EChartsOption = {
      ...base,
      yAxis: {
        type: 'value',
        axisLabel: { color: colors.axisLabel },
        splitLine: { lineStyle: { color: colors.splitLine } },
      },
      series: [
        {
          name: 'Sharpe',
          type: 'line',
          data: sharpes,
          smooth: true,
          lineStyle: { color: '#f59e0b', width: 2 },
          areaStyle: { color: 'rgba(245,158,11,0.10)' },
          symbol: 'none',
        },
      ],
    };

    const eqSuffix = t('萬', '0k');
    const equityOpt: EChartsOption = {
      ...base,
      yAxis: {
        type: 'value',
        axisLabel: { color: colors.axisLabel, formatter: (v: number) => `${v}${eqSuffix}` },
        splitLine: { lineStyle: { color: colors.splitLine } },
      },
      series: [
        {
          name: t('資產(萬)', 'Equity (10k TWD)'),
          type: 'line',
          data: equities,
          smooth: true,
          lineStyle: { color: '#60a5fa', width: 2 },
          areaStyle: { color: 'rgba(96,165,250,0.10)' },
          symbol: 'none',
        },
      ],
    };

    return { winOpt, sharpeOpt, equityOpt };
  }, [history, colors, t]);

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
            style={{
              padding: '6px 16px',
              borderRadius: 20,
              fontSize: 13,
              fontWeight: 700,
              background: 'var(--bg-raised)',
              color: lc,
              border: `1px solid ${lc}`,
            }}
          >
            {hasData ? sh.level : t('等待交易資料', 'AWAITING TRADES')}
          </span>
        }
      />

      <div className="grid grid-4" style={{ marginBottom: 18 }}>
        <KpiCard
          title={t('健康度評分', 'Health Score')}
          value={hasData ? sh.score : '--'}
          note={hasData ? sh.level : t('等待交易資料', 'Awaiting trades')}
          noteColor={hasData ? lc : 'var(--text-mid)'}
          valueStyle={{ color: hasData ? lc : undefined }}
        />
        <KpiCard
          title={t('短期勝率 (20T)', 'Short Win Rate (20T)')}
          value={hasData ? sh.win_rate_short : '--'}
          unit="%"
          note={`${t('長期', 'Long')} ${hasData ? (sh.win_rate_long ?? '--') : '--'} %`}
          noteColor={hasData && (sh.win_rate_short ?? 0) >= 50 ? 'var(--ok)' : 'var(--warn)'}
        />
        <KpiCard
          title={t('可用倉位乘數', 'Position Size Multiplier')}
          value={hasData ? sh.position_size_factor : '--'}
          unit="×"
          note={hasData ? (sh.can_open_new ? t('可開新倉', 'New entries allowed') : t('暫停開新倉', 'New entries paused')) : t('待首筆平倉評估', 'Pending first close')}
          noteColor={hasData ? (sh.can_open_new ? 'var(--ok)' : 'var(--crit)') : 'var(--text-mid)'}
        />
        <KpiCard
          title={t('回撤 %', 'Drawdown %')}
          value={hasData ? sh.drawdown_pct : '--'}
          unit="%"
          note={`DrawdownGuard: ${hasData ? (sh.drawdown_state || 'NORMAL') : t('待評估', 'Pending')}`}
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
        <div
          style={{
            display: 'block',
            padding: '12px 18px',
            marginBottom: 18,
            background: 'rgba(255,80,80,0.08)',
            border: '1px solid rgba(255,80,80,0.3)',
            borderRadius: 6,
            color: 'var(--crit)',
            fontSize: 13,
            fontWeight: 600,
          }}
        >
          {t(
            `[警告] 連續虧損 ${sh.consecutive_losses} 筆！DrawdownGuard 已降低倉位乘數至 ${sh.position_size_factor}×`,
            `[WARN] ${sh.consecutive_losses} consecutive losses! DrawdownGuard scaled position size to ${sh.position_size_factor}x`,
          )}
        </div>
      )}

      <div className="grid grid-2-eq" style={{ marginBottom: 18 }}>
        <Card title={t('滾動 20T 勝率走勢', 'Rolling 20-Trade Win Rate')}>
          {winOpt ? (
            <EChart option={winOpt} height={260} />
          ) : (
            <div className="chart-empty" style={{ height: 260 }}>
              {t('滾動勝率：待首筆出場後自動繪製', 'Rolling win rate populates after first closed trade')}
            </div>
          )}
        </Card>
        <Card title={t('滾動 20T 夏普比率', 'Rolling 20-Trade Sharpe Ratio')}>
          {sharpeOpt ? (
            <EChart option={sharpeOpt} height={260} />
          ) : (
            <div className="chart-empty" style={{ height: 260 }}>
              {t('滾動夏普：待首筆出場後自動繪製', 'Rolling Sharpe populates after first closed trade')}
            </div>
          )}
        </Card>
      </div>

      <Card style={{ marginBottom: 18 }}>
        <div className="card-title">{t('策略資產曲線 (以交易筆數為單位)', 'Strategy Equity Curve (by Trade Count)')}</div>
        {equityOpt ? (
          <EChart option={equityOpt} height={260} />
        ) : (
          <div className="chart-empty" style={{ height: 260 }}>
            {t('資產曲線：待首筆出場後自動繪製', 'Equity curve populates after first closed trade')}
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
                <span key={i} style={{ display: 'inline-block', marginRight: 18, marginBottom: 4 }}>
                  • {r}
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
