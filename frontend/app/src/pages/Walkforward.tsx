import { useEffect } from 'react';
import { useData } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';
import { Card, SectionHead } from '../components/primitives';

export default function Walkforward() {
  const { data, ensureSlice } = useData();
  const { t } = useLocale();
  useEffect(() => {
    ensureSlice('walkforward');
  }, [ensureSlice]);
  const wf = data.walkforward;

  if (!wf) {
    return (
      <div className="view">
        <SectionHead
          title={t('Walk-Forward 滾動過擬合檢測 (walkforward.py)', 'Walk-Forward Overfitting Audit (walkforward.py)')}
          sub={t('滾動 In-Sample 訓練 vs Out-of-Sample 測試 · 防止參數過擬合', 'Rolling In-Sample vs Out-of-Sample stability test')}
        />
        <div className="loading-placeholder">{t('載入中...', 'Loading...')}</div>
      </div>
    );
  }

  const hasWindows = Array.isArray(wf.windows) && wf.windows.length > 0;
  const overfitColor =
    !hasWindows || wf.is_overfitted == null
      ? 'var(--text-mid)'
      : wf.is_overfitted
        ? 'var(--crit)'
        : 'var(--ok)';
  const overfitLabel =
    !hasWindows || wf.is_overfitted == null
      ? t('未評估（尚無 Walk-Forward 窗口資料）', 'Unevaluated (no Walk-Forward windows)')
      : wf.is_overfitted
        ? t('[!] 偵測到過擬合風險', '[!] Overfitting risk detected')
        : t('[OK] 沒過擬合 (門檻 > 0.50)', '[OK] Robust OOS stability (> 0.50)');

  return (
    <div className="view">
      <SectionHead
        title={t('Walk-Forward 滾動過擬合檢測 (walkforward.py)', 'Walk-Forward Overfitting Audit (walkforward.py)')}
        sub={t('滾動 In-Sample 訓練 vs Out-of-Sample 測試 · 防止參數過擬合', 'Rolling In-Sample vs Out-of-Sample stability test')}
      />

      <div className="grid grid-3" style={{ marginBottom: 18 }}>
        <Card title={t('OOS 平均勝率 / 報酬', 'OOS Mean Return')}>
          <div className="kpi-row">
            <span className="kpi-num">{wf.oos_avg_return != null ? wf.oos_avg_return : '--'}</span>
          </div>
          <div className="kpi-note" style={{ color: 'var(--gain)' }}>
            {t('OOS 正報酬窗口', 'Positive OOS Windows')}: {wf.oos_positive_ratio != null ? wf.oos_positive_ratio : '--'}
          </div>
        </Card>
        <Card title={t('過擬合比率 (OOS / IS Ratio)', 'Overfit Ratio (OOS / IS)')}>
          <div className="kpi-row">
            <span className="kpi-num" style={{ color: overfitColor }}>
              {wf.avg_overfit_ratio != null ? wf.avg_overfit_ratio.toFixed(2) : '--'}
            </span>
          </div>
          <div className="kpi-note" style={{ color: overfitColor }}>
            {overfitLabel}
          </div>
        </Card>
        <Card title={t('策略跨區間一致性', 'Cross-Window Consistency')}>
          <div className="kpi-row">
            <span className="kpi-num">{wf.consistency_score != null ? wf.consistency_score : '--'}</span>
          </div>
          <div className="kpi-note" style={{ color: 'var(--text-mid)' }}>
            {t('跨滾動窗口 Sharpe 標準差', 'Rolling window Sharpe dispersion')}
          </div>
        </Card>
      </div>

      <Card style={{ marginBottom: 18 }}>
        <div className="card-title" id="wf-recommendation">
          {t('評估結論', 'Verdict')}: {wf.recommendation || ''}
        </div>
      </Card>

      <div className="card table-card">
        <table>
          <thead>
            <tr>
              <th>{t('窗口 ID', 'Window')}</th>
              <th>{t('In-Sample (訓練) 區間', 'In-Sample Window')}</th>
              <th>{t('Out-of-Sample (測試) 區間', 'Out-of-Sample Window')}</th>
              <th>{t('IS 報酬', 'IS Return')}</th>
              <th>{t('OOS 報酬', 'OOS Return')}</th>
              <th>{t('OOS/IS 比率', 'OOS/IS')}</th>
              <th>{t('狀態', 'Status')}</th>
            </tr>
          </thead>
          <tbody>
            {wf.windows && wf.windows.length > 0 ? (
              wf.windows.map((w) => (
                <tr key={w.window_id}>
                  <td className="mono">#{w.window_id}</td>
                  <td className="mono">{w.is_period}</td>
                  <td className="mono">{w.oos_period}</td>
                  <td className="mono" style={{ color: 'var(--text)' }}>
                    {w.is_return}
                  </td>
                  <td className="mono" style={{ color: String(w.oos_return || '').startsWith('-') ? 'var(--loss)' : 'var(--gain)' }}>
                    {w.oos_return}
                  </td>
                  <td className="mono">{w.overfit_ratio}</td>
                  <td>
                    <span
                      style={{
                        color:
                          w.status === 'OK' || w.status === '優良' || w.status === '通過'
                            ? 'var(--ok)'
                            : w.status === 'OVERFIT'
                              ? 'var(--crit)'
                              : 'var(--warn)',
                        fontWeight: 600,
                      }}
                    >
                      {w.status}
                    </span>
                  </td>
                </tr>
              ))
            ) : (
              <tr>
                <td colSpan={7} style={{ textAlign: 'center' }}>
                  {t('尚無 Walk-Forward 窗口資料', 'No Walk-Forward windows available')}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
