import { Link } from 'react-router-dom';
import { useData, useTrustState } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';
import { formatTickerDisplay } from '../i18n/localizeData';
import type { HistoricalDecision } from '../api/types';

type Props = { step: 'overview' | 'signals' | 'charts'; symbol?: string; selected?: HistoricalDecision };

export default function DemoPath({ step, symbol, selected }: Props) {
  const { demoMode } = useTrustState();
  const { data } = useData();
  const { isEn, t } = useLocale();
  const review = data.performance?.review;
  const candidate = selected ?? review?.decisions.find((d) => !symbol || d.stock_id === symbol);
  if (!demoMode.isDemo || !candidate || !review) return null;
  const { code, name } = formatTickerDisplay(`${candidate.stock_id} ${candidate.name}`, isEn);
  const params = new URLSearchParams({ symbol: code });
  if (isEn) params.set('lang', 'en');
  const next = step === 'overview' ? '/signals' : '/charts';
  const blocked = ['bear_long', 'circuit_breaker_long'].includes(candidate.reason);
  const label = step !== 'overview' ? t('核對價格', 'Check prices')
    : blocked ? t('為何沒開倉？', 'Why no entry?') : t('回看決策', 'Review decision');
  const date = candidate.signal_date.slice(5);
  const detail = step === 'charts'
    ? t('獨立模擬帳戶按快照收盤價撮合，結束示範即重設。', 'Separate paper account. Snapshot close fills reset when the demo stops.')
    : step === 'signals'
      ? t('圖表包含訊號日以後的行情，研究價位以最後一日計算。', 'The chart includes later sessions. Research levels use the latest close.')
      : blocked
        ? t(`${date} 出現候選訊號，風控擋下這筆交易。`, `Risk controls blocked the ${date} signal.`)
        : t(`回看 ${date} 的決策與後續行情。`, `Review the ${date} decision and later prices.`);
  return (
    <nav className="demo-path" aria-label={t('歷史示範導覽', 'Historical walkthrough')}>
      <div className="demo-case">
        <span className="demo-step">{step === 'overview' ? '01' : step === 'signals' ? '02' : '03'} / 03</span>
        <b>{code} {name}</b>
        <span className="demo-context">{detail}</span>
      </div>
      {step === 'charts'
        ? <a href={`/terminal?${params}&view=ems`}>{t('開啟模擬委託', 'Open paper ticket')} <span aria-hidden>→</span></a>
        : <Link to={`${next}?${params}`}>{label} <span aria-hidden>→</span></Link>}
    </nav>
  );
}
