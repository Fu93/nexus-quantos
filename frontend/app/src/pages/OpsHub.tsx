import { lazy, Suspense } from 'react';
import { useSearchParams } from 'react-router-dom';

const CommandCenter = lazy(() => import('./CommandCenter'));
const Health = lazy(() => import('./Health'));

export type OpsTab = 'command' | 'health';

const TABS: { id: OpsTab; label: string }[] = [
  { id: 'command', label: '任務排程與即時日誌' },
  { id: 'health', label: '系統與資料鏈健康度' },
];

export default function OpsHub({ defaultTab = 'command' }: { defaultTab?: OpsTab }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const rawTab = searchParams.get('tab') as OpsTab | null;
  const activeTab: OpsTab =
    rawTab && TABS.some((t) => t.id === rawTab) ? rawTab : defaultTab;

  const selectTab = (id: OpsTab) => {
    setSearchParams({ tab: id }, { replace: true });
  };

  return (
    <div>
      <div className="subtabs-bar" role="tablist" aria-label="系統維運子分頁">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={activeTab === t.id}
            className={`subtab-btn${activeTab === t.id ? ' active' : ''}`}
            onClick={() => selectTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </div>
      <Suspense fallback={<div className="loading-placeholder">載入中...</div>}>
        {activeTab === 'command' && <CommandCenter />}
        {activeTab === 'health' && <Health />}
      </Suspense>
    </div>
  );
}
