import { useState } from 'react';
import { useData, useTrustState } from '../store/DataProvider';
import { useTheme } from '../theme/useTheme';
import { useLocale } from '../i18n/useLocale';
import { useToast } from './Toast';

// 大盤 regime 燈號輔助（台股語義：多頭紅燈、空頭綠燈）
function regimeMeta(regime: string, t: (zh: string, en: string) => string): { dot: string; label: string } {
  if (regime === 'bull') return { dot: 'on-gain', label: t('大盤：偏多', 'Regime: Bull') };
  if (regime === 'bear') return { dot: 'on-loss', label: t('大盤：偏空 (斷路器)', 'Regime: Bear (CB)') };
  return { dot: 'on-warn', label: t('大盤：中性', 'Regime: Neutral') };
}

export default function StatusBar() {
  const { data, refresh } = useData();
  const { ok, unknown, problems, demoMode } = useTrustState();
  const { isEn, toggleLang, t } = useLocale();

  const regime = data.overview?.regime?.regime ?? 'loading';
  const rm =
    regime === 'loading'
      ? { dot: 'on-warn', label: t('大盤：載入中', 'Regime: Loading') }
      : regimeMeta(regime, t);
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
        toast.success(t('資料已更新', 'Data refreshed'));
        setTimeout(() => setRefreshState('idle'), 1500);
      } else {
        setRefreshState('idle');
        toast.error(t('資料更新失敗，請稍後重試', 'Refresh failed, please retry'));
      }
    } catch {
      setRefreshState('idle');
      toast.error(t('資料更新失敗，請稍後重試', 'Refresh failed, please retry'));
    }
  };

  // 只有真的取得資料才顯示時間；曾嘗試但全數失敗 → 未取得。
  const hasUpdate = data.lastUpdated != null;
  const attempted = data.succeededCount > 0 || data.failedEndpoints.length > 0;
  const updateLabel = hasUpdate
    ? `${data.lastUpdated!.toLocaleDateString('sv-SE')} ${data.lastUpdated!.toTimeString().split(' ')[0]}`
    : attempted
      ? t('未取得', 'Unavailable')
      : t('載入中...', 'Loading...');

  return (
    <div className="statusbar">
      <div className="statusbar-left">
        <div className="brand">
          <span className="mark" />
          {t('NEXUS QUANTOS · 戰情室', 'NEXUS QUANTOS · COMMAND CENTER')}
        </div>
        <div className="meta-item meta-hide-mobile">
          <span className="k">{t('版本', 'VER')}</span>
          <span className="v">v2.0.0</span>
        </div>
        <div className="meta-item">
          <span className="k">{t('最近更新', 'UPDATED')}</span>
          <span className="v">{updateLabel}</span>
        </div>
      </div>
      <div className="lights" role="status" aria-label={t('系統狀態指示燈', 'System Status Indicators')}>
        <div
          className="light"
          title={
            demoMode.isDemo
              ? t(
                  `官方凍結示範快照 (基準日 ${demoMode.asOfDate ?? 'FROZEN'}) · 內部完整性：${ok ? '正常' : problems.join('；')}`,
                  `Frozen Official Demo Snapshot (as of ${demoMode.asOfDate ?? 'FROZEN'}) · Integrity: ${ok ? 'OK' : problems.join('; ')}`,
                )
              : unknown
                ? t(`系統健康：未知（${problems.join('；')}）`, `Health: Unknown (${problems.join('; ')})`)
                : t(
                    `系統健康：${ok ? '正常' : `需注意（${problems.join('；')}）`}`,
                    `Health: ${ok ? 'OK' : `Attention (${problems.join('; ')})`}`,
                  )
          }
        >
          <span
            className={`dot ${unknown ? 'on-warn' : ok ? 'on-ok' : 'on-crit'}`}
            style={demoMode.isDemo && ok ? { background: '#38bdf8', boxShadow: '0 0 8px rgba(56,189,248,0.55)' } : undefined}
            aria-hidden="true"
          />
          <span className="label">
            {demoMode.isDemo && ok
              ? t(`示範快照 ${demoMode.asOfDate ?? ''}`, `Demo ${demoMode.asOfDate ?? ''}`).trim()
              : t(
                  `系統健康 ${unknown ? '未知' : ok ? '正常' : '注意'}`,
                  `Health ${unknown ? 'Unknown' : ok ? 'OK' : 'Alert'}`,
                )}
          </span>
        </div>
        <div className="light" title={rm.label}>
          <span className={`dot ${rm.dot}`} aria-hidden="true" />
          <span className="label">{rm.label}</span>
        </div>
        {isEn && (
          <div
            className="light meta-hide-mobile"
            title="Taiwan equity convention: Red indicates positive gains, Green indicates losses"
          >
            <span className="label mono" style={{ fontSize: 10, opacity: 0.8 }}>TWSE: Red=Up</span>
          </div>
        )}
        <button
          className={`light refresh-btn refresh-${refreshState}`}
          onClick={handleRefresh}
          aria-label={t('手動刷新資料', 'Refresh Data')}
          title={refreshState === 'done' ? t('已更新', 'Updated') : t('手動刷新資料', 'Refresh Data')}
          disabled={refreshState === 'spinning'}
        >
          <span className="refresh-icon" aria-hidden="true">⟳</span>
          <span className="label">{refreshState === 'done' ? t('已更新', 'Done') : t('刷新', 'Refresh')}</span>
        </button>
        <button
          className="light theme-toggle"
          onClick={toggleLang}
          aria-label={isEn ? 'Switch to Traditional Chinese' : '切換為英文介面'}
          title={isEn ? 'Switch to Traditional Chinese (繁體中文)' : 'Switch to English UI'}
        >
          <span className="label mono">{isEn ? '[繁中]' : '[EN]'}</span>
        </button>
        <button
          className="light theme-toggle"
          onClick={toggle}
          aria-label={t(
            `切換主題，目前為${theme === 'dark' ? '深色模式' : '淺色模式'}`,
            `Toggle theme (current: ${theme})`,
          )}
          title={t(`切換為${theme === 'dark' ? '淺色' : '深色'}主題`, `Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`)}
        >
          <span className="label mono">
            {theme === 'dark' ? t('[切換淺色]', '[Light]') : t('[切換深色]', '[Dark]')}
          </span>
        </button>
      </div>
    </div>
  );
}
