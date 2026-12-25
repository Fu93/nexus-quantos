import { useEffect } from 'react';
import { useData } from '../store/DataProvider';
import { Card, SectionHead } from '../components/primitives';

export default function Walkforward() {
  const { data, ensureSlice } = useData();
  useEffect(() => {
    ensureSlice('walkforward');
  }, [ensureSlice]);
  const wf = data.walkforward;

  if (!wf) {
    return (
      <div className="view">
        <SectionHead
          title="Walk-Forward 滾動過擬合檢測 (walkforward.py)"
          sub="滾動 In-Sample 訓練 vs Out-of-Sample 測試 · 防止參數過擬合"
        />
        <div className="loading-placeholder">載入中...</div>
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
      ? '未評估（尚無 Walk-Forward 窗口資料）'
      : wf.is_overfitted
      ? '[!] 偵測到過擬合風險'
      : '[OK] 沒過擬合 (門檻 > 0.50)';

  return (
    <div className="view">
      <SectionHead
        title="Walk-Forward 滾動過擬合檢測 (walkforward.py)"
        sub="滾動 In-Sample 訓練 vs Out-of-Sample 測試 · 防止參數過擬合"
      />

      <div className="grid grid-3" style={{ marginBottom: 18 }}>
        <Card title="OOS 平均勝率 / 報酬">
          <div className="kpi-row">
            <span className="kpi-num">{wf.oos_avg_return != null ? wf.oos_avg_return : '--'}</span>
          </div>
          <div className="kpi-note" style={{ color: 'var(--gain)' }}>
            OOS 正報酬窗口: {wf.oos_positive_ratio != null ? wf.oos_positive_ratio : '--'}
          </div>
        </Card>
        <Card title="過擬合比率 (OOS / IS Ratio)">
          <div className="kpi-row">
            <span className="kpi-num" style={{ color: overfitColor }}>
              {wf.avg_overfit_ratio != null ? wf.avg_overfit_ratio.toFixed(2) : '--'}
            </span>
          </div>
          <div className="kpi-note" style={{ color: overfitColor }}>
            {overfitLabel}
          </div>
        </Card>
        <Card title="策略跨區間一致性">
          <div className="kpi-row">
            <span className="kpi-num">{wf.consistency_score != null ? wf.consistency_score : '--'}</span>
          </div>
          <div className="kpi-note" style={{ color: 'var(--text-mid)' }}>
            跨滾動窗口 Sharpe 標準差
          </div>
        </Card>
      </div>

      <Card style={{ marginBottom: 18 }}>
        <div className="card-title" id="wf-recommendation">
          評估結論: {wf.recommendation || ''}
        </div>
      </Card>

      <div className="card table-card">
        <table>
          <thead>
            <tr>
              <th>窗口 ID</th>
              <th>In-Sample (訓練) 區間</th>
              <th>Out-of-Sample (測試) 區間</th>
              <th>IS 報酬</th>
              <th>OOS 報酬</th>
              <th>OOS/IS 比率</th>
              <th>狀態</th>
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
                  尚無 Walk-Forward 窗口資料
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}