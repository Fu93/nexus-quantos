import { useEffect } from 'react';
import { useData } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';
import type { WfWindow } from '../api/types';
import { Card, SectionHead } from '../components/primitives';
import EmptyState from '../components/EmptyState';

const pct = (value: number | null) => value == null ? '—' : `${value.toFixed(2)}%`;
const color = (value: number) => value < 0 ? 'var(--loss)' : value > 0 ? 'var(--gain)' : 'var(--text-mid)';

export default function Walkforward() {
  const { data, ensureSlice } = useData();
  const { t } = useLocale();
  useEffect(() => {
    ensureSlice('walkforward');
  }, [ensureSlice]);
  const wf = data.walkforward;
  const failed = data.sliceErrors?.walkforward || wf?.recommendation === 'ERROR';
  const retry = (
    <button className="btn-secondary" type="button" onClick={() => ensureSlice('walkforward', true)}>
      {t('重新載入', 'Try again')}
    </button>
  );
  const title = t('滾動樣本外驗證', 'Walk-forward validation');
  const header = <SectionHead title={title} sub={t(
    '每輪只用先前資料選停損與持有期，測試以現金開始，期末平倉。',
    'Choose stops and holding limits on earlier data. Each test starts in cash and closes all positions at the end.',
  )} />;

  if (failed || !wf || !wf.windows.length) {
    return (
      <div className="view">
        {header}
        {failed ? (
          <EmptyState title={t('無法載入本次驗證', 'Could not load the evaluation')}
            description={t('請檢查資料來源與伺服器連線。', 'Check the source files and server connection.')} action={retry} />
        ) : !wf ? (
          <div role="status" className="loading-placeholder">
            {t('正在逐期驗證 16 組參數，首次運算需要一些時間。', 'Evaluating 16 parameter pairs per window. The first run can take a moment.')}
          </div>
        ) : (
          <EmptyState title={t('資料不足，尚無完整驗證', 'Insufficient history for an evaluation')}
            description={wf.reason === 'WALKFORWARD_INPUT_CHANGED'
              ? t('驗證期間資料有變更，請重新載入。', 'Inputs changed during the run. Try again.')
              : t('請準備訊號與行情，至少需要 3 個完整測試窗口。', 'Provide signals and prices for at least three complete test windows.')}
            action={retry} />
        )}
      </div>
    );
  }
  const status: Record<WfWindow['status'], string> = {
    OK: t('比值達標', 'Ratio ≥ 0.50'),
    OVERFIT: t('衰減風險', 'Ratio < 0.50'),
    NONPOSITIVE_IS: t('訓練報酬非正', 'Training return ≤ 0'),
    NO_FIT: t('無法選參', 'No fit'),
    FLAT: t('未成交', 'No fills'),
  };
  const total = wf.windows.length;
  const positive = wf.oos_positive_ratio == null ? '—' : pct(wf.oos_positive_ratio * 100);
  const heading = wf.is_overfitted === null
    ? t('可比較的證據不足', 'Too few comparable observations')
    : wf.is_overfitted
      ? t('樣本外報酬明顯衰減', 'Returns weakened out of sample')
      : t('平均比值達到 0.50 門檻', 'Mean ratio reached the 0.50 threshold');

  return (
    <div className="view wf-view">
      {header}
      <div className="grid grid-3" style={{ marginBottom: 16 }}>
        <Card title={t('樣本外平均報酬', 'Mean test return')}>
          <div className="kpi-num" style={{ color: color(wf.oos_avg_return ?? 0) }}>{pct(wf.oos_avg_return)}</div>
          <div className="kpi-note">{positive} {t('的測試窗口獲利', 'of test windows were positive')}</div>
        </Card>
        <Card title={t('平均報酬保留率', 'Mean return retention')}>
          <div className="kpi-num">{wf.avg_overfit_ratio?.toFixed(2) ?? '—'}</div>
          <div className="kpi-note">{wf.comparable_windows} / {total} {t('個訓練窗口報酬為正', 'training windows were positive')}</div>
        </Card>
        <Card title={t('完整測試窗口', 'Complete test windows')}>
          <div className="kpi-num">{total}</div>
          <div className="kpi-note">{t(
            `訓練 ${wf.train_days} 日，測試 ${wf.test_days} 日。另有 ${wf.unused_sessions} 日不足一輪。`,
            `${wf.train_days} train / ${wf.test_days} test sessions. ${wf.unused_sessions} trailing sessions outside full windows.`,
          )}</div>
        </Card>
      </div>
      <Card style={{ marginBottom: 16 }} title={<span id="wf-recommendation">{heading}</span>}>
        <div className="wf-method">{t(
          `先將各期報酬除以交易日數，再計算測試與訓練報酬的比值。訓練報酬非正時沒有比值。平均報酬包含 ${wf.cash_windows} 個空手窗口。短樣本無法證明策略有獲利能力。`,
          `Divide each return by its session count, then divide test by training return. Ratios require positive training returns. The mean includes ${wf.cash_windows} cash-only windows. A short history cannot establish profitability.`,
        )}</div>
      </Card>
      <div className="table-card" role="region" tabIndex={0} aria-label={title}>
        <table>
          <thead>
            <tr>
              <th scope="col">{t('訓練區間', 'Training dates')}</th>
              <th scope="col">{t('測試區間', 'Test dates')}</th>
              <th scope="col">{t('停損倍數 / 持有上限', 'ATR stop / max hold')}</th>
              <th scope="col">{t('訓練報酬', 'Train return')}</th>
              <th scope="col">{t('測試報酬', 'Test return')}</th>
              <th scope="col">{t('測試出場筆數', 'Test exits')}</th>
              <th scope="col">{t('保留率', 'Retention')}</th>
              <th scope="col">{t('判讀', 'Reading')}</th>
            </tr>
          </thead>
          <tbody>
            {wf.windows.map(w => (
              <tr key={w.window_id}>
                <td className="mono">{w.is_period}</td>
                <td className="mono">{w.oos_period}</td>
                <td className="mono">{w.best_stop_mult == null || w.best_max_hold == null ? '—'
                  : `${w.best_stop_mult}× / ${w.best_max_hold}${t(' 日', 'd')}`}</td>
                <td className="mono">{pct(w.is_return)}</td>
                <td className="mono" style={{ color: color(w.oos_return) }}>{pct(w.oos_return)}</td>
                <td className="mono">{w.oos_trades}</td>
                <td className="mono">{w.overfit_ratio?.toFixed(2) ?? '—'}</td>
                <td style={{ color: w.status === 'OVERFIT' ? 'var(--crit)' : 'var(--text-mid)' }}>{status[w.status]}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
