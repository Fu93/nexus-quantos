import { lazy, Suspense } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useLocale } from '../i18n/useLocale';

const Performance = lazy(() => import('./Performance'));
const StratHealth = lazy(() => import('./StratHealth'));
const Walkforward = lazy(() => import('./Walkforward'));
const Factors = lazy(() => import('./Factors'));

export type ResearchTab = 'performance' | 'strat-health' | 'walkforward' | 'factors';

const TAB_IDS: ResearchTab[] = ['performance', 'strat-health', 'walkforward', 'factors'];

export default function ResearchHub({ defaultTab = 'performance' }: { defaultTab?: ResearchTab }) {
  const { t } = useLocale();
  const [searchParams, setSearchParams] = useSearchParams();
  const rawTab = searchParams.get('tab') as ResearchTab | null;
  const activeTab: ResearchTab =
    rawTab && TAB_IDS.includes(rawTab) ? rawTab : defaultTab;

  const tabs: { id: ResearchTab; label: string }[] = [
    { id: 'performance', label: t('績效與歸因', 'Performance & Attribution') },
    { id: 'strat-health', label: t('策略健康度', 'Strategy Health') },
    { id: 'walkforward', label: t('Walk-Forward 過擬合檢測', 'Walk-Forward Overfit Audit') },
    { id: 'factors', label: t('因子研究與衰減', 'Factor IC & Decay') },
  ];

  const selectTab = (id: ResearchTab) => {
    const next = new URLSearchParams(searchParams);
    next.set('tab', id);
    setSearchParams(next, { replace: true });
  };

  return (
    <div>
      <div className="subtabs-bar" role="tablist" aria-label={t('績效與研究子分頁', 'Performance & Research tabs')}>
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
        {activeTab === 'performance' && <Performance />}
        {activeTab === 'strat-health' && <StratHealth />}
        {activeTab === 'walkforward' && <Walkforward />}
        {activeTab === 'factors' && <Factors />}
      </Suspense>
    </div>
  );
}
