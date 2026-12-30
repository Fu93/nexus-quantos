import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api/client';
import { MACDCoverageSchema } from '../api/schemas';
import type { MACDCandidate } from '../api/types';
import { useLocale } from '../i18n/useLocale';
import { formatTickerDisplay } from '../i18n/localizeData';

type Scan = Awaited<ReturnType<typeof api.macdCandidatesEnvelope>>;
const price = (n: number) => n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

// A value just below the confirmation boundary must not round up to a pass.
function volumeLabel(ratio: number) {
  const rounded = ratio.toFixed(3);
  return ratio < 1.2 && rounded === '1.200' ? '<1.200×' : `${rounded}×`;
}

function cents(raw: string) {
  if (!/^\d+(?:\.\d{1,2})?$/.test(raw.trim())) return null;
  const [whole, fraction = ''] = raw.trim().split('.');
  const amount = Number(whole) * 100 + Number(fraction.padEnd(2, '0'));
  return amount > 0 && Number.isSafeInteger(amount) ? amount : null;
}

function RiskStudy({ row }: { row: MACDCandidate }) {
  const { t } = useLocale();
  const [entry, setEntry] = useState('');
  const [capital, setCapital] = useState('');
  const [budget, setBudget] = useState('');
  const px = cents(entry), cash = cents(capital), risk = cents(budget);
  const above = px !== null && px > Math.round(row.key_high * 100);
  const distance = px === null ? 0 : px - Math.round(row.stop_price * 100);
  const quantity = px && cash && risk && above && distance > 0
    ? Math.min(Math.floor(cash / px), Math.floor(risk / distance)) : null;
  const invalid = (entry && !above) || (capital && !cash) || (budget && !risk);

  return (
    <div className="macd-study">
      <h5>{t('假設突破後的部位試算・新台幣', 'Hypothetical size after a breakout · TWD')}</h5>
      <div className="macd-fields">
        <label>{t('假設進場價', 'Entry price')}
          <input inputMode="decimal" value={entry} onChange={e => setEntry(e.target.value)} />
        </label>
        <label>{t('資金上限', 'Capital cap')}
          <input inputMode="decimal" value={capital} onChange={e => setCapital(e.target.value)} />
        </label>
        <label>{t('損失預算', 'Loss budget')}
          <input inputMode="decimal" value={budget} onChange={e => setBudget(e.target.value)} />
        </label>
      </div>
      <output aria-live="polite">
        {invalid
          ? t(`進場價須高於 ${price(row.key_high)}。請填正數，最多兩位小數。`,
              `Entry must exceed ${price(row.key_high)}. Use positive amounts with up to two decimals.`)
          : quantity !== null && px
            ? t(`試算上限 ${quantity.toLocaleString('en-US')} 股，跌至參考停損價的價差損失為 ${price(quantity * distance / 100)} 元。`,
                `Up to ${quantity.toLocaleString('en-US')} shares. Loss at the reference stop would be NT$${price(quantity * distance / 100)}.`)
            : t('填入三項假設，試算股數上限。', 'Enter all three assumptions to estimate a share limit.')}
      </output>
      <p>{t('以進場與停損價差估算部位。費稅、滑價與跳空可能使損失超過預算。', 'Sizing uses the entry and stop prices. Fees, taxes, slippage and gaps can push losses over budget.')}</p>
    </div>
  );
}

function Setup({ row }: { row: MACDCandidate }) {
  const { isEn, t } = useLocale();
  const confirmed = row.symbol_status === 'LONG';
  const label = isEn ? formatTickerDisplay(row.code, true).name : row.name;
  const lang = isEn ? 'en' : 'zh-TW';
  const strategies: Record<string, string> = {
    MACD_PULLBACK_V1: t('順勢回檔', 'Trend pullback'),
    MACD_ZERO_CROSS_V1: t('零軸突破', 'Zero crossover'),
    MACD_DIVERGENCE_V1: t('底背離', 'Bullish divergence'),
    MACD_KD_REVERSAL_V1: t('KD 反轉', 'KD reversal'),
    MACD_BOLLINGER_V1: t('布林回檔', 'Bollinger pullback'),
  };

  return (
    <article className="macd-setup" aria-label={row.code}>
      <header>
        <h4>{row.code} {label && label !== row.code && <span>{label}</span>}</h4>
        <span className={confirmed ? 'badge nominal' : 'badge'}>
          {confirmed ? t('當日確認', 'Confirmed') : t('待突破', 'Watching')}
        </span>
      </header>
      <p className="macd-origin">
        {row.key_date} · {row.active_strategies.map(s => strategies[s] ?? s).join(' · ')}
      </p>
      <dl className="macd-levels">
        <div><dt>{t('收盤價', 'Close')}</dt><dd>{price(row.current_close)}</dd></div>
        <div><dt>{t('收盤須高於', 'Close above')}</dt><dd>{price(row.key_high)}</dd></div>
        <div><dt>{t('量比', 'Volume ratio')}</dt><dd>{volumeLabel(row.volume_ratio)}</dd></div>
      </dl>
      <div className="macd-progress">
        <span className="macd-days" aria-hidden="true">
          {Array.from({ length: row.max_age }, (_, i) => <i key={i} className={i < row.age ? 'elapsed' : ''} />)}
        </span>
        <span>{t(`已過 ${row.age} / ${row.max_age} 個交易日`, `${row.age} of ${row.max_age} sessions elapsed`)}</span>
      </div>
      <p>{confirmed
          ? t('本次收盤符合價量條件，尚未模擬成交。', 'This close met both conditions. No trade was simulated.')
          : t(`收盤低於 ${price(row.key_low)} 或突破時量能不足，條件即失效。`,
              `A close below ${price(row.key_low)} or a low-volume breakout cancels this setup.`)}</p>
      <details>
        <summary>{t('風險參考與部位試算', 'Risk levels and sizing')}</summary>
        <dl className="macd-reference">
          <div><dt>{t('參考停損價', 'Reference stop')}</dt><dd>{price(row.stop_price)}</dd></div>
          <div><dt>{t('關鍵日 ATR (14)', 'Key-bar ATR (14)')}</dt><dd>{price(row.key_atr)}</dd></div>
          {row.tp1_1_5r != null && <div><dt>{t('門檻加 1.5R', 'Threshold + 1.5R')}</dt><dd>{price(row.tp1_1_5r)}</dd></div>}
          {row.tp2_2_5r != null && <div><dt>{t('門檻加 2.5R', 'Threshold + 2.5R')}</dt><dd>{price(row.tp2_2_5r)}</dd></div>}
        </dl>
        <p>{t('R 為突破門檻與參考停損價的差額。', 'R is the distance from the breakout threshold to the reference stop.')}</p>
        <RiskStudy row={row} />
      </details>
      <footer>
        <Link to={`/charts?symbol=${row.code}&lang=${lang}`}>{t('檢視日線', 'Inspect chart')} ↗</Link>
        {confirmed && <a href={`/terminal?symbol=${row.code}&lang=${lang}`}>{t('前往交易工作台', 'Open terminal')} ↗</a>}
      </footer>
    </article>
  );
}

export default function MacdWatchlist({ refreshSequence }: { refreshSequence: number }) {
  const { t } = useLocale();
  const [result, setResult] = useState<Scan | null>(null);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    api.macdCandidatesEnvelope('all').then(res => {
      if (active) setResult(res);
    }).catch(() => {
      if (active) setResult({ status: 'TRANSPORT_ERROR', meta: null, data: null });
    });
    return () => { active = false; };
  }, [refreshSequence, retry]);

  const meta = result?.meta;
  const coverage = MACDCoverageSchema.safeParse(meta).data;
  const { as_of_date: date, scanned_universe: scanned, completed_symbols: completed,
    available_universe: universe, total_pending: totalPending, total_confirmed: confirmed } = coverage ?? {};
  const rows = result?.data;
  const valid = result?.status === 'success' && date && scanned && completed && rows
    && totalPending !== undefined && confirmed !== undefined
    && rows.length === Math.min(50, totalPending + confirmed)
    && new Set(rows.map(row => row.code)).size === rows.length
    && rows.every(row => row.as_of_date === date)
    && rows.filter(row => row.symbol_status === 'SIGNAL_PENDING').length <= totalPending
    && rows.filter(row => row.symbol_status === 'LONG').length <= confirmed;
  const problem = meta?.reason === 'NO_SYMBOLS'
    ? t('找不到可掃描的股票。請先匯入上市或上櫃日線。', 'No local symbols. Import TWSE or TPEx daily bars first.')
    : meta?.reason === 'INPUTS_CHANGED'
      ? t('行情在計算中更新。請重新整理。', 'Quotes changed during the scan. Refresh to try again.')
      : result?.status === 'unavailable'
        ? t('需至少 50 個完整交易日，並涵蓋最近一次結算。', 'At least 50 complete sessions through the latest settled day are required.')
        : t('無法核對本次結果。請重新整理。', 'This scan could not be verified. Refresh to try again.');

  return (
    <section className="macd-radar card" aria-labelledby="macd-title">
      <header>
        <h3 id="macd-title">{t('MACD 關鍵 K 線突破觀察', 'MACD Key-Bar Breakout Radar')}</h3>
        {date && <time className="mono" dateTime={date}>{date}</time>}
      </header>
      {!result ? <p role="status">{t('核對行情中…', 'Checking daily bars…')}</p>
        : !valid ? <div className="macd-problem">
          <p role="status">{problem}</p>
          <button className="row-ghost-btn" type="button" onClick={() => { setResult(null); setRetry(r => r + 1); }}>
            {t('重試', 'Retry')}
          </button>
        </div> : <>
          <div className="macd-coverage">
            <span>{t(`完成 ${completed} / ${scanned} 檔`, `${completed} / ${scanned} evaluated`)}</span>
            {universe !== undefined && scanned < universe && <span>{t(`股票池共 ${universe} 檔`, `${universe} available`)}</span>}
            {scanned > completed && <span>{t(`略過 ${scanned - completed} 檔`, `${scanned - completed} skipped`)}</span>}
            <span>{t(`待突破 ${totalPending} 檔`, `${totalPending} watching`)}</span>
            <span>{t(`當日確認 ${confirmed} 檔`, `${confirmed} confirmed`)}</span>
          </div>
          {rows.length ? <>
            <p>{t('訊號形成後 5 個交易日內，收盤須高於關鍵高點，當日成交量須達 20 日均量的 1.2 倍。', 'Within five sessions of the setup, the close must exceed the key high and volume must reach 1.2× its 20-day average.')}</p>
            {totalPending + confirmed > rows.length &&
              <p>{t(`依代碼顯示前 ${rows.length} 檔。`, `Showing the first ${rows.length} by symbol.`)}</p>}
            <div className="macd-grid">
              {rows.map(row => <Setup key={`${row.code}-${row.as_of_date}-${row.key_date}-${row.key_high}-${row.stop_price}`} row={row} />)}
            </div>
          </> : <p>{t('本次完成計算的股票皆無待突破或新確認的訊號。', 'No pending or newly confirmed setups among the evaluated symbols.')}</p>}
        </>}
    </section>
  );
}
