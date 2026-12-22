import { lazy, Suspense } from 'react';
import { useSearchParams } from 'react-router-dom';

const Performance = lazy(() => import('./Performance'));
const StratHealth = lazy(() => import('./StratHealth'));
const Walkforward = lazy(() => import('./Walkforward'));
const Factors = lazy(() => import('./Factors'));

export type ResearchTab = 'performance' | 'strat-health' | 'walkforward' | 'factors';

const TABS: { id: ResearchTab; label: string }[] = [
  { id: 'performance', label: '績效與歸因' },
  { id: 'strat-health', label: '策略健康度' },
  { id: 'walkforward', label: 'Walk-Forward 過擬合檢測' },
  { id: 'factors', label: '因子研究與衰減' },
];

export default function ResearchHub({ defaultTab = 'performance' }: { defaultTab?: ResearchTab }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const rawTab = searchParams.get('tab') as ResearchTab | null;
  const activeTab: ResearchTab =
    rawTab && TABS.some((t) => t.id === rawTab) ? rawTab : defaultTab;

  const selectTab = (id: ResearchTab) => {
    setSearchParams({ tab: id }, { replace: true });
  };

  return (
    <div>
      <div className="subtabs-bar" role="tablist" aria-label="績效與研究子分頁">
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
        {activeTab === 'performance' && <Performance />}
        {activeTab === 'strat-health' && <StratHealth />}
        {activeTab === 'walkforward' && <Walkforward />}
        {activeTab === 'factors' && <Factors />}
      </Suspense>
    </div>
  );
}
