import { useState } from 'react';
import { useLocation } from 'react-router-dom';
import { useData, useTrustState } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';
import { useToast } from './Toast';
import { IconRefresh, IconShield } from './Icons';

function routeTitle(pathname: string, t: (zh: string, en: string) => string): string {
  if (pathname === '/' || pathname === '') return t('收盤檢視', 'Overview');
  if (pathname.startsWith('/signals')) return t('訊號中心', 'Signals');
  if (pathname.startsWith('/charts')) return t('2K 圖表', '2K Chart Studio');
  if (pathname.startsWith('/execution')) return t('執行與配置', 'Execution & Allocation');
  if (
    pathname.startsWith('/research') ||
    pathname.startsWith('/performance') ||
    pathname.startsWith('/strat-health') ||
    pathname.startsWith('/walkforward') ||
    pathname.startsWith('/factors')
  ) {
    return t('績效與量化研究', 'Performance & Research');
  }
  return t('系統維運與健康監控', 'System Operations');
}

function regimeBadge(
  regime: string | undefined,
  exposure: number | null | undefined,
  symbol: string | null | undefined,
  t: (zh: string, en: string) => string,
): { cls: string; dot: string; label: string; isDefense?: boolean } {
  if (exposure == null || !Number.isFinite(exposure) || exposure < 0 || exposure > 100 ||
      !regime || !['bull', 'bear', 'caution'].includes(regime)) {
    return { cls: 'is-info', dot: 'on-info', label: t('大盤資料不足', 'Regime unavailable') };
  }
  const proxy = symbol === '0050' ? t('0050 代理 · ', '0050 proxy · ') : '';
  const label = `${proxy}${regime === 'bull' ? t('多頭', 'Bull') :
    regime === 'bear' ? t('空頭防禦', 'Bear') : t('市場上限', 'Caution')} · ${exposure}%`;
  if (regime === 'bull') return { cls: 'is-gain', dot: 'on-gain', label };
  if (regime === 'bear') return { cls: 'is-defense', dot: 'on-defense', label, isDefense: true };
  return { cls: 'is-warn', dot: 'on-warn', label };
}

/**
 * Quiet 50px Editorial Workspace Topbar with strict semantic channel separation.
 * Market direction (Crimson/Jade) is isolated from Risk Defense (Amber+Shield) & System Health (Steel Blue).
 */
export default function StatusBar() {
  const { pathname } = useLocation();
  const { data, refresh } = useData();
  const { ok, unknown, problems, demoMode } = useTrustState();
  const { isEn, t } = useLocale();
  const toast = useToast();

  const [refreshState, setRefreshState] = useState<'idle' | 'spinning' | 'done'>('idle');

  const handleRefresh = async () => {
    if (refreshState === 'spinning') return;
    setRefreshState('spinning');
    try {
      const res = await refresh();
      if (res.succeededCount > 0 && !res.failedEndpoints.length) {
        setRefreshState('done');
        toast.success(t('資料已更新', 'Telemetry refreshed'));
        setTimeout(() => setRefreshState('idle'), 1500);
      } else if (res.succeededCount > 0) {
        setRefreshState('idle');
        toast.error(t('部分資料未更新', 'Partial refresh') + ' · ' + res.failedEndpoints.join(', '));
      } else {
        setRefreshState('idle');
        toast.error(t('資料更新失敗，請稍後重試', 'Refresh failed, please retry'));
      }
    } catch {
      setRefreshState('idle');
      toast.error(t('資料更新失敗，請稍後重試', 'Refresh failed, please retry'));
    }
  };

  const pending = !data.overview && !data.failedEndpoints.includes('overview') && !data.lastUpdated;
  const rm =
    pending
      ? { cls: 'is-warn', dot: 'on-warn', label: t('載入中', 'Loading'), isDefense: false }
      : regimeBadge(data.overview?.regime?.regime, data.overview?.exposure, data.overview?.regime_symbol, t);

  const hasUpdate = data.lastUpdated != null;
  const attempted = data.succeededCount > 0 || data.failedEndpoints.length > 0;
  const updateTime = hasUpdate
    ? data.lastUpdated!.toTimeString().split(' ')[0]
    : attempted
      ? t('未取得', 'Unavailable')
      : '...';

  const healthPillClass = demoMode.isDemo && ok ? 'is-info' : unknown ? 'is-warn' : ok ? 'is-ok' : 'is-crit';
  const healthDotClass = demoMode.isDemo && ok ? 'on-info' : unknown ? 'on-warn' : ok ? 'on-ok' : 'on-crit';

  return (
    <header className="workspace-topbar">
      <div className="topbar-left">
        <span className="topbar-title">{routeTitle(pathname, t)}</span>
        {demoMode.isDemo && (
          <span
            className="inline-meta-tag"
            title={t(
              `官方凍結歷史快照（真實 TWSE 歷史日線，基準日 ${demoMode.asOfDate ?? 'FROZEN'}）`,
              `Frozen authentic TWSE historical snapshot (as of ${demoMode.asOfDate ?? 'FROZEN'})`,
            )}
          >
            <span className="dot on-info" aria-hidden="true" />
            <span className="demo-label-wide">{t('歷史快照', 'Snapshot')}</span>
            <span className="demo-label-short">{t('示範', 'Demo')}</span>
            {demoMode.asOfDate && <time dateTime={demoMode.asOfDate}>{demoMode.asOfDate}</time>}
          </span>
        )}
      </div>

      <div className="topbar-right" role="status" aria-label={t('即時遙測狀態', 'Live Telemetry Status')}>
        {!demoMode.isDemo && (
          <span className={`status-pill ${healthPillClass}`} title={problems.join('; ') || 'OK'}>
            <span className={`dot ${healthDotClass}`} aria-hidden="true" />
            {t(
              `系統 ${unknown ? '未知' : ok ? '正常' : '注意'}`,
              `Health ${unknown ? 'Unknown' : ok ? 'OK' : 'Alert'}`,
            )}
          </span>
        )}

        <span className={`status-pill ${rm.cls}`}>
          {rm.isDefense ? <IconShield size={12.5} /> : <span className={`dot ${rm.dot}`} aria-hidden="true" />}
          {rm.label}
        </span>

        {isEn && (
          <>
            <span
              className="meta-caption meta-hide-mobile"
              title="Taiwan equity convention: Red indicates positive gains, Jade Green indicates losses"
            >
              TWSE: Red=Up
            </span>
            <span className="topbar-sep meta-hide-mobile" aria-hidden="true" />
          </>
        )}

        {data.failedEndpoints.length ? (
          <span className="status-pill is-warn" title={data.failedEndpoints.join(', ')}>
            {t('未更新', 'Failed')} {data.failedEndpoints.length}
          </span>
        ) : <span className="meta-caption meta-hide-mobile">{updateTime}</span>}

        <button
          type="button"
          className={`icon-btn refresh-${refreshState}`}
          onClick={handleRefresh}
          aria-label={t('手動刷新資料', 'Refresh Data')}
          disabled={refreshState === 'spinning'}
        >
          <IconRefresh size={13} />
          <span className="meta-hide-mobile">{refreshState === 'done' ? t('已同步', 'Synced') : t('同步', 'Sync')}</span>
        </button>
      </div>
    </header>
  );
}
