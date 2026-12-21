import { useState } from 'react';
import { useData, useTrustState } from '../store/DataProvider';
import { useTheme } from '../theme/useTheme';
import { useToast } from './Toast';

// 大盤 regime 燈號輔助（台股語義：多頭紅燈、空頭綠燈）
function regimeMeta(regime: string): { dot: string; label: string } {
  if (regime === 'bull') return { dot: 'on-gain', label: '大盤：偏多' };
  if (regime === 'bear') return { dot: 'on-loss', label: '大盤：偏空 (斷路器)' };
  return { dot: 'on-warn', label: '大盤：中性' };
}

export default function StatusBar() {
  const { data, refresh } = useData();
  const { ok, unknown, problems } = useTrustState();

  const regime = data.overview?.regime?.regime ?? 'loading';
  const rm = regime === 'loading' ? { dot: 'on-warn', label: '大盤：載入中' } : regimeMeta(regime);
  const { theme, toggle } = useTheme();
  const toast = useToast();

  // 手動刷新狀態：idle → spinning → done → idle
  const [refreshState, setRefreshState] = useState<'idle' | 'spinning' | 'done'>('idle');

  const handleRefresh = async () => {
    if (refreshState === 'spinning') return;
    setRefreshState('spinning');
    try {
      const res = await refresh();
      if (res.succeededCount > 0) {
        setRefreshState('done');
        toast.success('資料已更新');
        setTimeout(() => setRefreshState('idle'), 1500);
      } else {
        setRefreshState('idle');
        toast.error('資料更新失敗，請稍後重試');
      }
    } catch {
      setRefreshState('idle');
      toast.error('資料更新失敗，請稍後重試');
    }
  };

  // 只有真的取得資料才顯示時間；曾嘗試但全數失敗 → 未取得。
  const hasUpdate = data.lastUpdated != null;
  const attempted = data.succeededCount > 0 || data.failedEndpoints.length > 0;
  const tradeDate = hasUpdate
    ? data.lastUpdated!.toISOString().split('T')[0]
    : attempted
      ? '未取得'
      : '載入中...';
  const updateTime = hasUpdate
    ? data.lastUpdated!.toTimeString().split(' ')[0]
    : attempted
      ? '未取得'
      : '--:--:--';

  const liveOk = data.succeededCount > 0 && data.failedEndpoints.length === 0;
  const liveUnknown = data.succeededCount === 0;

  return (
    <div className="statusbar">
      <div className="statusbar-left">
        <div className="brand">
          <span className="mark" />
          NEXUS QUANTOS · 戰情室
        </div>
        <div className="meta-item meta-hide-mobile">
          <span className="k">Build</span>
          <span className="v">v1.0.0 · react-19</span>
        </div>
        <div className="meta-item meta-hide-mobile">
          <span className="k">策略版本</span>
          <span className="v">v5.1.0-2026-08</span>
        </div>
        <div className="meta-item">
          <span className="k">交易日</span>
          <span className="v">{tradeDate}</span>
        </div>
        <div className="meta-item">
          <span className="k">資料更新</span>
          <span className="v">{updateTime}</span>
        </div>
      </div>
      <div className="lights" role="status" aria-label="系統狀態指示燈">
        <div
          className="light"
          title={
            unknown
              ? `系統健康：未知（${problems.join('；')}）`
              : `系統健康：${ok ? '正常' : `需注意（${problems.join('；')}）`}`
          }
        >
          <span className={`dot ${unknown ? 'on-warn' : ok ? 'on-ok' : 'on-crit'}`} aria-hidden="true" />
          <span className="label">系統健康 {unknown ? '未知' : ok ? '正常' : '注意'}</span>
        </div>
        <div
          className="light light-hide-mobile"
          title={
            liveUnknown
              ? '資料即時性：尚未取得資料'
              : liveOk
                ? '資料即時性：60 秒輪詢中'
                : '資料即時性：部分 API 未取得'
          }
        >
          <span className={`dot ${liveUnknown ? 'on-warn' : liveOk ? 'on-ok' : 'on-crit'}`} aria-hidden="true" />
          <span className="label">資料即時性{liveUnknown ? ' 未知' : liveOk ? '' : ' 注意'}</span>
        </div>
        <div className="light" title={`大盤 regime：${rm.label}`}>
          <span className={`dot ${rm.dot}`} aria-hidden="true" />
          <span className="label">{rm.label}</span>
        </div>
        <button
          className={`light refresh-btn refresh-${refreshState}`}
          onClick={handleRefresh}
          aria-label="手動刷新資料"
          title={refreshState === 'done' ? '已更新' : '手動刷新資料'}
          disabled={refreshState === 'spinning'}
        >
          <span className="refresh-icon" aria-hidden="true">⟳</span>
          <span className="label">{refreshState === 'done' ? '已更新' : '刷新'}</span>
        </button>
        <button
          className="light theme-toggle"
          onClick={toggle}
          aria-label={`切換主題，目前為${theme === 'dark' ? '深色模式' : '淺色模式'}`}
          title={`切換為${theme === 'dark' ? '淺色' : '深色'}主題`}
        >
          <span className="label mono">{theme === 'dark' ? '[切換淺色]' : '[切換深色]'}</span>
        </button>
      </div>
    </div>
  );
}
