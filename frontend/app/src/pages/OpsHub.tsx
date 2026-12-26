import { lazy, Suspense } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useLocale } from '../i18n/useLocale';

const CommandCenter = lazy(() => import('./CommandCenter'));
const Health = lazy(() => import('./Health'));

export type OpsTab = 'command' | 'health';

const TAB_IDS: OpsTab[] = ['command', 'health'];

export default function OpsHub({ defaultTab = 'health' }: { defaultTab?: OpsTab }) {
  const { t } = useLocale();
  const [searchParams, setSearchParams] = useSearchParams();
  const rawTab = searchParams.get('tab') as OpsTab | null;
  const activeTab: OpsTab =
    rawTab && TAB_IDS.includes(rawTab) ? rawTab : defaultTab;

  const tabs: { id: OpsTab; label: string }[] = [
    { id: 'health', label: t('系統與資料鏈健康度', 'System, ML & Data Health') },
    { id: 'command', label: t('任務排程與即時日誌', 'Task Runner & Live Logs') },
  ];

  const selectTab = (id: OpsTab) => {
    const next = new URLSearchParams(searchParams);
    next.set('tab', id);
    setSearchParams(next, { replace: true });
  };

  return (
    <div>
      <div className="subtabs-bar" role="tablist" aria-label={t('系統維運子分頁', 'System Ops tabs')}>
        {tabs.map((tab) => (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={activeTab === tab.id}
            className={`subtab-btn${activeTab === tab.id ? ' active' : ''}`}
            onClick={() => selectTab(tab.id)}
          >
            {tab.label}
          </button>
        ))}
      </div>
      <Suspense fallback={<div className="loading-placeholder">{t('載入中...', 'Loading...')}</div>}>
        {activeTab === 'command' && <CommandCenter />}
        {activeTab === 'health' && <Health />}
      </Suspense>
    </div>
  );
}
