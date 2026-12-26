import { useEffect, useMemo } from 'react';
import { useData } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';
import { localizeDecayReason, localizeFactorText } from '../i18n/localizeData';
import { Card, SectionHead, SummaryLine } from '../components/primitives';
import EChart from '../components/EChart';
import { useTheme, getChartThemeColors } from '../theme/useTheme';
import type { EChartsOption } from 'echarts';

const FACTOR_KEYS = ['fundamental_score', 'pe_percentile', 'pb_percentile', 'rev_yoy', 'rsi', 'adx', 'rs_20d', 'rs_60d'] as const;
const FACTOR_COLORS_LIGHT = [
  '#14161a', '#0369a1', '#9a6510', '#0e7660',
  '#c43030', '#6d4c8c', '#b83b0e', '#525660',
];
const FACTOR_COLORS_DARK = [
  '#e5a93b', '#38bdf8', '#2cc4a2', '#f06a6a',
  '#fb923c', '#c084fc', '#94a3b8', '#facc15',
];

export default function Factors() {
  const { data, ensureSlice } = useData();
  const { isEn, t } = useLocale();
  useEffect(() => {
    ensureSlice('factorExposure');
  }, [ensureSlice]);
  const { theme } = useTheme();
  const colors = useMemo(() => getChartThemeColors(theme), [theme]);
  const f = data.factors;
  const exposure = data.factorExposure;

  const factorLabels: Record<string, string> = useMemo(
    () => ({
      fundamental_score: t('基本面', 'Fundamental'),
      pe_percentile: t('PE 百分位', 'PE Pct'),
      pb_percentile: t('PB 百分位', 'PB Pct'),
      rev_yoy: t('營收 YoY', 'Rev YoY'),
      rsi: 'RSI',
      adx: 'ADX',
      rs_20d: t('相對強度 20d', 'RS 20D'),
      rs_60d: t('相對強度 60d', 'RS 60D'),
    }),
    [t],
  );

  const dm = f?.decay_monitor;
  const winRateStr =
    dm?.win_rate != null && !Number.isNaN(dm.win_rate)
      ? `${(dm.win_rate * 100).toFixed(1)}%`
      : t('無損益資料', 'No PnL data');
  const sharpeStr = dm?.sharpe != null && !Number.isNaN(dm.sharpe)
    ? dm.sharpe.toFixed(2)
    : t('無損益資料', 'No PnL data');

  const exposureOpt = useMemo(() => {
    if (!exposure || exposure.length === 0) return null;
    const dates = exposure.map((r) => r.date);
    const palette = theme === 'dark' ? FACTOR_COLORS_DARK : FACTOR_COLORS_LIGHT;
    const opt: EChartsOption = {
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        backgroundColor: colors.tooltipBg,
        borderColor: colors.tooltipBorder,
        textStyle: { color: colors.tooltipText, fontFamily: 'IBM Plex Mono, monospace', fontSize: 11.5 },
      },
      legend: {
        data: FACTOR_KEYS.map((k) => factorLabels[k]),
        textStyle: { color: colors.legendText, fontSize: 11 },
        top: 0,
        type: 'scroll',
      },
      grid: { left: 48, right: 16, top: 44, bottom: 42 },
      xAxis: {
        type: 'category',
        data: dates,
        axisLabel: { color: colors.axisLabel, fontSize: 10, rotate: 28, fontFamily: 'IBM Plex Mono, monospace' },
        axisLine: { lineStyle: { color: colors.splitLine } },
        boundaryGap: false,
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: colors.axisLabel, fontFamily: 'IBM Plex Mono, monospace' },
        splitLine: { lineStyle: { color: colors.splitLine } },
      },
      series: FACTOR_KEYS.map((key, i) => ({
        name: factorLabels[key],
        type: 'line' as const,
        smooth: 0.16,
        symbol: 'none' as const,
        data: exposure.map((r) => (r[key] != null ? parseFloat(String(r[key])).toFixed(3) : null)),
        lineStyle: { color: palette[i % palette.length], width: 1.6 },
        itemStyle: { color: palette[i % palette.length] },
      })),
    };
    return opt;
  }, [exposure, colors, theme, factorLabels]);

  const fmtIc = (v: number | null | undefined) => {
    if (v === null || v === undefined || Number.isNaN(v)) return '—';
    return (Number(v) > 0 ? '+' : '') + String(v);
  };

  if (!f) {
    return (
      <div className="view">
        <SectionHead
          title={t('因子研究與 IC/IR 衰退監控 (alpha_model.py + decay_monitor.py)', 'Factor Research & IC/IR Decay Monitor')}
          sub={t('XGBoost 機器學習特徵權重與多因子半衰期分析', 'XGBoost feature importances & multi-factor half-life telemetry')}
        />
        <div className="loading-placeholder">{t('載入中...', 'Loading...')}</div>
      </div>
    );
  }

  return (
    <div className="view">
      <SectionHead
        title={t('因子研究與 IC/IR 衰退監控 (alpha_model.py + decay_monitor.py)', 'Factor Research & IC/IR Decay Monitor')}
        sub={t('XGBoost 機器學習特徵權重與多因子半衰期分析', 'XGBoost feature importances & multi-factor half-life telemetry')}
      />

      <div className="grid grid-2" style={{ marginBottom: 18 }}>
        <Card title={t('XGBoost 模型特徵權重排名 (models/alpha_xgboost_v1.json)', 'XGBoost Feature Importances (alpha_xgboost_v1.json)')}>
          {f.feature_importance_note && (
            <div style={{ padding: '6px 0', fontSize: 11.5, color: 'var(--text-mid)' }}>
              {localizeFactorText(f.feature_importance_note, isEn)}
            </div>
          )}
          {f.feature_importance && f.feature_importance.length > 0 ? (
            f.feature_importance.map((fi) => (
              <div className="factor-row" key={fi.feature_name} style={{ padding: '6px 0' }}>
                <span className="factor-label" style={{ width: 156 }}>
                  {localizeFactorText(fi.feature_name, isEn)}
                </span>
                <div className="factor-track">
                  <div
                    className="factor-fill"
                    style={{ width: `${Math.min(100, fi.importance_pct * 3)}%` }}
                  />
                </div>
                <span className="factor-val">{fi.importance_pct}%</span>
              </div>
            ))
          ) : !f.feature_importance_note ? (
            <div style={{ padding: '6px 0', color: 'var(--text-mid)' }}>{t('無資料', 'No data')}</div>
          ) : null}
        </Card>

        <Card title={t('DecayMonitor 斷路器評估 (decay_monitor.py)', 'DecayMonitor Circuit Breaker Audit')}>
          <SummaryLine
            k={t('斷路器狀態', 'Breaker Status')}
            v={
              !dm
                ? '--'
                : dm.status === 'INSUFFICIENT' || dm.is_triggered == null
                  ? t('未評估 (樣本不足)', 'Unevaluated (insufficient samples)')
                  : dm.is_triggered
                    ? 'CIRCUIT BREAKER TRIGGERED'
                    : 'HEALTHY'
            }
            vClass={
              !dm || dm.status === 'INSUFFICIENT' || dm.is_triggered == null
                ? 'var(--text-mid)'
                : dm.is_triggered
                  ? 'var(--crit)'
                  : 'var(--ok)'
            }
          />
          <SummaryLine k={t('滾動勝率 (20T)', 'Rolling Win Rate (20T)')} v={winRateStr} />
          <SummaryLine k={t('滾動 Sharpe', 'Rolling Sharpe')} v={sharpeStr} />
          <SummaryLine
            k={t('診斷原因', 'Diagnostic Reason')}
            v={localizeDecayReason(dm?.reason, isEn) || '--'}
            vClass="var(--text-mid)"
          />
        </Card>
      </div>

      <div className="table-card">
        {f.factor_ic_note && (
          <div
            style={{
              display: 'block',
              padding: '10px 14px',
              fontSize: 12,
              color: 'var(--warn)',
              borderBottom: '1px solid var(--line)',
              lineHeight: 1.5,
            }}
          >
            {localizeFactorText(f.factor_ic_note, isEn)}
          </div>
        )}
        <table>
          <thead>
            <tr>
              <th>{t('因子名稱', 'Factor')}</th>
              <th>{t('IC (資訊係數)', 'IC')}</th>
              <th>{t('IR (資訊比率)', 'IR')}</th>
              <th>{t('預估半衰期', 'Half-Life')}</th>
              <th>{t('衰退狀態', 'Decay State')}</th>
            </tr>
          </thead>
          <tbody>
            {f.factor_ic && f.factor_ic.length > 0 ? (
              f.factor_ic.map((fc) => {
                const color =
                  fc.status === '強勁'
                    ? 'var(--ok)'
                    : fc.status === '正常'
                      ? 'var(--text)'
                      : 'var(--warn)';
                return (
                  <tr key={fc.factor_name}>
                    <td>
                      <b>{localizeFactorText(fc.factor_name, isEn)}</b>
                    </td>
                    <td className="mono">{fmtIc(fc.ic)}</td>
                    <td className="mono">{fmtIc(fc.ir)}</td>
                    <td className="mono">{fc.half_life ?? '—'}</td>
                    <td>
                      <span style={{ color, fontWeight: 600 }}>{localizeFactorText(fc.status, isEn)}</span>
                      {fc.detail && (
                        <div style={{ fontSize: 11, color: 'var(--text-mid)' }}>
                          {localizeFactorText(fc.detail, isEn)}
                        </div>
                      )}
                    </td>
                  </tr>
                );
              })
            ) : (
              <tr>
                <td colSpan={5} style={{ textAlign: 'center', color: 'var(--text-mid)' }}>
                  {t(
                    '尚無足夠因子快照（需至少 5 個交易日之本地因子資料）',
                    'Insufficient factor snapshots (requires >= 5 local trading days)',
                  )}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {exposureOpt && (
        <Card style={{ marginTop: 18 }}>
          <div className="card-title">{t('因子暴露時序圖 (Factor Exposure Over Time)', 'Factor Exposure Over Time')}</div>
          <div style={{ fontSize: 12, color: 'var(--text-mid)', marginBottom: 12 }}>
            {t(
              '各因子在市場中的平均暴露度歷史變化（越高代表當日選股宇宙中該因子偏強）',
              'Cross-sectional mean factor exposure over time across the screened universe',
            )}
          </div>
          <EChart option={exposureOpt} height={320} />
        </Card>
      )}
    </div>
  );
}
