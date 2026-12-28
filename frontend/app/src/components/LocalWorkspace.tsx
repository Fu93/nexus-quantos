import { useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import type { LocalHistory, ScreenInputs } from '../api/types';
import { api } from '../api/client';
import { useData } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';
import { formatTickerDisplay } from '../i18n/localizeData';
import { IconArrowUpRight, IconRefresh, IconTerminal } from './Icons';
import '../styles/local-workspace.css';

function Command({ command }: { command: string }) {
  const { t } = useLocale();
  const ref = useRef<HTMLElement>(null);
  const [status, setStatus] = useState<'copied' | 'selected'>();
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(command);
      setStatus('copied');
    } catch {
      if (!ref.current) return;
      const selection = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(ref.current);
      selection?.removeAllRanges();
      selection?.addRange(range);
      setStatus('selected');
    }
  };
  return (
    <div className="local-command">
      <IconTerminal size={16} />
      <code ref={ref}>{command}</code>
      <button type="button" aria-label={t(`複製 ${command}`, `Copy ${command}`)} onClick={copy}>
        <span aria-live="polite">{status === 'copied' ? t('已複製', 'Copied') :
          status === 'selected' ? t('請手動複製', 'Copy manually') : t('複製', 'Copy')}</span>
      </button>
    </div>
  );
}

function LocalPrice({ item }: { item: LocalHistory['items'][number] }) {
  const { t, isEn, lang } = useLocale();
  const { code, market, closes, sessions, as_of, first } = item;
  const { name } = formatTickerDisplay(`${code} ${item.name}`, isEn);
  const close = closes[closes.length - 1];
  const previous = closes.at(-2);
  const move = previous ? 100 * (close / previous - 1) : null;
  const min = Math.min(...closes);
  const max = Math.max(...closes);
  const points = closes.map((value, i) => {
    const x = i / Math.max(closes.length - 1, 1) * 112 + 2;
    const y = min === max ? 16 : 30 - (value - min) / (max - min) * 28;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const tone = move == null || move === 0 ? 'var(--text-mid)' : move > 0 ? 'var(--gain)' : 'var(--loss)';
  const content = (
    <>
      <span className="local-symbol"><b>{code}</b> {name || market}
        <small>{name ? `${market} · ` : ''}{t(`${sessions} 日`, `${sessions} sessions`)}</small>
      </span>
      {closes.length > 1
        ? <svg className="local-trend" viewBox="0 0 116 32" role="img"
            aria-label={t(`收盤走勢 ${first} 至 ${as_of}`, `Close from ${first} to ${as_of}`)}>
            <polyline points={points.join(' ')} fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" />
            <circle cx="114" cy={points.at(-1)?.split(',')[1]} r="2" fill="currentColor" />
          </svg>
        : <span />}
      <span className="local-close">{close.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 3 })}
        <small>{as_of}</small>
      </span>
      <span className="local-move" style={{ color: tone }}>
        {move == null ? '—' : `${move > 0 ? '+' : ''}${move.toFixed(2)}%`}
      </span>
      {sessions >= 20 ? <IconArrowUpRight size={16} /> : <span />}
    </>
  );
  return sessions >= 20
    ? <a className="local-price" href={`/terminal?symbol=${code}&lang=${lang}`}
        aria-label={t(`開啟 ${code} 日線`, `Open ${code} chart`)}>{content}</a>
    : <div className="local-price">{content}</div>;
}

function ScreenCheck({ initial }: { initial: string }) {
  const { t, lang } = useLocale();
  const [code, setCode] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [result, setResult] = useState<ScreenInputs | null>(null);
  const valid = /^[1-8][0-9]{3}$/.test(code);
  const row = result?.items[0];
  const quarter = row?.research?.quarter;
  const industry = row?.research?.industry;
  const check = async () => {
    if (!valid || busy) return;
    setBusy(true);
    setFailed(false);
    try {
      const response = await api.screenInputs(code);
      if (response?.items[0]?.code !== code) throw new Error('Unavailable');
      setResult(response);
    } catch {
      setResult(null);
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };
  const required = row && result && [
    [row.required.history, t(`日線 · ${row.sessions} 日，至少 60 日`, `History · ${row.sessions} sessions, 60 required`)],
    [row.required.quote, t('當日收盤與成交單位', 'Close and trading units')],
    [row.required.match, t('日線與報價量價一致', 'Matching prices and shares')],
    [row.required.eps, `${result.eps_period} EPS`],
  ] as const;
  const optional = row && [
    [row.optional.index, t('加權指數六日收盤', 'Six TAIEX closes')],
    [row.optional.revenue, t('月營收年增', 'Revenue growth')],
    [row.optional.flow, t('五日法人買賣超', 'Five days of institutional flows')],
  ] as const;
  const risk = row && [
    [row.risk.benchmark, t('加權指數 65 日行情', '65 TAIEX sessions')],
    [row.risk.regulatory, t('兩市場注意及處置清單', 'TWSE and TPEx watch and disposition lists')],
  ] as const;
  return (
    <details className="local-more screen-check">
      <summary>{t('選股前檢查資料', 'Check data before screening')}</summary>
      <p>{t('輸入四位普通股代號，查看本機歷史資料。', 'Enter a four-digit common stock code to check local history.')}</p>
      <form className="local-actions" onSubmit={event => { event.preventDefault(); void check(); }}>
        <input value={code} disabled={busy} inputMode="numeric" maxLength={4} aria-label={t('普通股代號', 'Stock code')}
          onChange={event => { setCode(event.target.value); setResult(null); setFailed(false); }} />
        <button type="submit" disabled={!valid || busy}>{busy ? t('檢查中…', 'Checking…') : t('檢查本機資料', 'Check local data')}</button>
      </form>
      <div role="status">
        {!valid ? t('請使用 1 至 8 開頭的四位普通股代號。', 'Use four digits beginning with 1–8.')
          : failed ? t('無法核對。請確認普通股代號與本機資料。', 'Check the stock code and local data.')
          : result && row && <strong>{row.code} · {result.as_of} · {row.ready ? t('可掃描', 'Ready to screen') : t('資料未齊', 'Missing inputs')}</strong>}
      </div>
      {row && required && optional && risk && <>
        {([
          [t('必要資料', 'Required'), required],
          [t('加分項目', 'Optional points'), optional],
          [t('風控資料', 'Risk inputs'), risk],
        ] as const).map(([title, group]) => (
          <div key={title} className="screen-inputs">
            <b>{title}</b>
            <ul>{group.map(([ok, label]) => (
              <li key={label}><span>{label}</span><span className={ok ? 'observed' : 'missing'}>
                {ok ? t('已核對', 'Verified') : t('待核對', 'Unverified')}
              </span></li>
            ))}</ul>
          </div>
        ))}
        <p>{t('這裡只核對資料是否齊全。即使全部通過，策略仍可能暫停新增模擬部位。', 'These checks cover data availability. The strategy may still pause new paper positions.')}</p>
        {!row.complete && <>
          <p>{t('另開命令列執行。這會連網下載最近五個月的日線、收盤行情、EPS、三個月營收、法人日報和法規清單，上櫃日線可能需數分鐘。完成後請再按一次檢查。', 'Run in another shell. This downloads five months of prices, closing quotes, EPS, three months of revenue, institutional reports and exchange notices. OTC stocks can take several minutes. Check again when finished.')}</p>
          <Command command={`quantos sync --type screen --codes ${row.code}`} />
        </>}
        {row.ready && row.research && <details className="screen-research" open={Boolean(quarter && industry)}>
          <summary>{t('選配研究資料', 'Additional research')} · {Number(!!quarter) + Number(!!industry)} / 2</summary>
          <p>{t('補齊後重新掃描，入選的股票可在決策卡核對各項分數。這兩項會影響研究分數，缺少時仍可掃描。',
            'These inputs affect the research score and are optional. Scan again after importing to see the breakdown for shortlisted stocks.')}</p>
          {quarter ? <p className="screen-measure">
            <b>{result?.eps_period} · {t('季度財務檢查', 'Quarterly checks')} {quarter.checks} / 9</b>
            <span>{t('單季年化 ROE', 'Annualized ROE')} {quarter.roe.toFixed(3)}%</span>
          </p> : <>
            <p>{t('由公開資訊觀測站核對最近三季的損益、資產負債和現金流量，需下載 9 至 12 份報表。', 'Check three quarters of income statements, balance sheets and cash flows from MOPS. This downloads 9 to 12 statements.')}</p>
            <Command command={`quantos sync --type quality --codes ${row.code}`} />
          </>}
          {industry ? <p className="screen-measure">
            <b>{t('產業內站上 20 日均線', 'Industry above the 20-day average')}</b>
            <span>{industry.above} / {industry.total} · {(100 * industry.above / industry.total).toFixed(1)}%</span>
          </p> : <>
            <p>{t('按月營收申報分類，核對上市櫃最近 21 個交易日。首次下載可能需數分鐘，重新執行可接續。', 'Group stocks by monthly sales filings and check 21 market sessions across TWSE and TPEx. Allow several minutes. Run again to resume.')}</p>
            <Command command="quantos sync --type sectors" />
          </>}
        </details>}
        {row.ready && <>
          <p>{t('下列離線掃描完成後會取代目前的研究清單。缺少的加分項目不計分。', 'This offline scan replaces the saved list on completion. Missing inputs add no points.')}</p>
          <Command command={`quantos scan --offline --codes ${row.code}`} />
          <a className="local-demo" href={`/decision?summary=1&lang=${lang}`}>
            {t('查看最近一次掃描', 'Review the last scan')} <IconArrowUpRight size={13} />
          </a>
        </>}
      </>}
    </details>
  );
}

type Props = {
  history: LocalHistory;
  problems: string[];
};

export default function LocalWorkspace({ history, problems }: Props) {
  const { data, refresh } = useData();
  const { t, lang } = useLocale();
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<'checked' | 'failed'>();
  const loaded = history.items.length > 0;
  const indexed = history.source === 'MARKET_REPORTS';
  const short = history.items.some(item => item.sessions < 20);
  const indexSessions = data.overview?.regime_symbol === 'TAIEX' ? data.overview.regime_sessions ?? 0 : 0;
  const readyIndex = indexSessions >= 65;
  const demoPort = window.location.port === '8502' ? 8503 : 8502;
  const onLocalHost = ['localhost', '127.0.0.1', '[::1]'].includes(window.location.hostname);
  const reload = async () => {
    setBusy(true);
    try {
      const { failedEndpoints } = await refresh();
      setFeedback(failedEndpoints.includes('health') ? 'failed' : 'checked');
    } catch {
      setFeedback('failed');
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="local-workspace" aria-labelledby="local-title">
      <div className="local-kicker">
        <span>{t('本機研究', 'LOCAL RESEARCH')}</span>
        <span>{data.health?.offline ? t('離線 · 模擬帳戶', 'OFFLINE · PAPER') : t('模擬帳戶', 'PAPER')}</span>
      </div>
      <h2 id="local-title">{indexed ? t('交易所日報', 'Exchange reports') : loaded ? t('已匯入的日線', 'Imported prices') : t('從第一張台股日線圖開始', 'Open your first Taiwan stock chart')}</h2>
      {loaded ? (
        <>
          <p>{t('收盤價以新台幣計，漲跌幅與前一交易日比較。選擇標的開啟研究終端。', 'TWD closes and one-session changes. Select a symbol to open the terminal.')}</p>
          <div className="local-tickers">{history.items.map(item => <LocalPrice key={item.code} item={item} />)}</div>
          {history.partial && <p>{t('僅顯示部分日線，其他標的可在研究終端搜尋。', 'Showing a sample. Search the terminal for other symbols.')}</p>}
          {short && <p>{t('不足 20 個交易日的標的需補足日線才能開圖。', 'Charts require at least 20 daily bars.')}</p>}
        </>
      ) : (
        <p>{t('另開終端機，使用同一個 Python 環境下載台積電和元大台灣 50 的交易所日線。完成後回來重新讀取。', 'In a second shell with the same Python environment, import daily exchange prices for TSMC and the Taiwan 50 ETF. Then reload below.')}</p>
      )}
      {history.rejected > 0 && <p className="local-warning">{t(
        `${history.rejected} 份檔案未通過交易所日線核對，已略過。`,
        `Skipped ${history.rejected} files without verifiable exchange bars.`,
      )}</p>}
      {!loaded && <Command command="quantos sync --type history --codes 2330,0050" />}
      <div className="local-actions">
        <a href={`/market?lang=${lang}`}>{t('全台股行情', 'Taiwan market')} <IconArrowUpRight size={13} /></a>
        <a href={`/market?lang=${lang}#data`}>{t('資料中心', 'Data Center')} <IconArrowUpRight size={13} /></a>
        <button type="button" onClick={reload} disabled={busy}>
          <IconRefresh size={14} />{busy ? t('讀取中…', 'Reading…') : t('重新讀取行情', 'Reload prices')}
        </button>
        <a href={`/terminal?symbol=${history.items[0]?.code ?? '2330'}&lang=${lang}`}>
          {t('研究終端', 'Research terminal')} <IconArrowUpRight size={13} />
        </a>
        <span role="status">{busy || !feedback ? '' : feedback === 'failed' ? t('讀取失敗', 'Refresh failed') :
          loaded ? t('已更新清單', 'Prices checked') : t('尚未讀到交易所日線', 'No exchange files found')}</span>
      </div>
      {!readyIndex && (
        <details className="local-more" open={loaded || undefined}>
          <summary>{indexSessions
            ? t(`補足加權指數日線 · 目前 ${indexSessions} 日`, `Extend TAIEX history · ${indexSessions} sessions available`)
            : t('加入加權指數基準', 'Add a TAIEX benchmark')}</summary>
          <p>{t('總覽判斷市場狀態至少需要 60 個交易日，選股風控需要 65 日。此指令會連網核對最近 14 個月的指數與市場成交股數。', 'Overview needs at least 60 sessions. Screen risk checks need 65. This online import checks 14 months of index prices and market volume.')}</p>
          <Command command="quantos sync --type index" />
        </details>
      )}
      <details className="local-more" open={!loaded || undefined}>
        <summary>{t('免下載行情，先試歷史示範', 'Try the bundled historical demo')}</summary>
        <p>{t('另開終端機執行下方指令，啟動後開啟獨立的模擬帳戶。關閉示範會清除這次的委託。', 'Run this in a second shell. The demo has a separate paper account. Stopping it discards its orders.')}</p>
        <Command command={`quantos demo --port ${demoPort}`} />
        {onLocalHost && <a className="local-demo" href={`http://127.0.0.1:${demoPort}/?lang=${lang}`}>
          {t(`開啟本機示範 · ${demoPort}`, `Open local demo · ${demoPort}`)} <IconArrowUpRight size={13} />
        </a>}
      </details>
      <ScreenCheck initial={history.items.find(item => /^[1-8][0-9]{3}$/.test(item.code))?.code ?? '2330'} />
      {problems.length > 0 && (
        <div className="local-health">
          <Link to="/ops">{t('檢查系統狀態', 'System checks')} →</Link>
          <span>{problems.join(' · ')}</span>
        </div>
      )}
    </section>
  );
}
