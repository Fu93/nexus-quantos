import { Link } from 'react-router-dom';
import { useData, useTrustState } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';
import { formatTickerDisplay } from '../i18n/localizeData';

type Step = 'overview' | 'signals' | 'charts';

export default function DemoPath({ step, symbol }: { step: Step; symbol?: string }) {
  const { demoMode } = useTrustState();
  const { data } = useData();
  const { isEn, t } = useLocale();
  const candidate = data.signals?.[0];
  if (!demoMode.isDemo || !candidate) return null;
  const { code, name } = formatTickerDisplay(candidate.stock_id, isEn);
  if (!code || (symbol && code !== symbol)) return null;
  const cap = data.overview?.exposure;
  const blocked = cap === 0 || data.stratHealth?.can_open_new === false ||
    data.stratHealth?.position_size_factor === 0 || data.factors?.decay_monitor?.is_triggered === true;
  const params = new URLSearchParams({ symbol: code });
  if (isEn) params.set('lang', 'en');
  const next = step === 'overview' ? '/signals' : '/charts';
  const label = step === 'overview' ? t('查看訊號', 'Inspect signal') : t('核對價格', 'Check prices');
  return (
    <nav className="demo-path" aria-label={t('歷史示範導覽', 'Historical walkthrough')}>
      <div className="demo-case">
        <span className="demo-step">{step === 'overview' ? '01' : step === 'signals' ? '02' : '03'} / 03</span>
        <b>{code} {name}</b>
        <span className="demo-context">
          {blocked
            ? t('策略暫停開倉，仍可用獨立模擬帳戶練習。', 'Strategy entries paused. Practice in a separate paper account.')
            : t('歷史資料練習，關閉示範後模擬交易會清除。', 'Historical prices. Paper orders reset when the demo stops.')}
        </span>
      </div>
      {step === 'charts'
        ? <a href={`/terminal?${params}&view=ems`}>{t('開啟模擬委託', 'Open paper ticket')} <span aria-hidden>→</span></a>
        : <Link to={`${next}?${params}`}>{label} <span aria-hidden>→</span></Link>}
    </nav>
  );
}
