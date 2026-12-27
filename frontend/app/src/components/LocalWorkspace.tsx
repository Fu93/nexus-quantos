import { useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import type { LocalHistory } from '../api/types';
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
  const short = history.items.some(item => item.sessions < 20);
  const indexSessions = data.overview?.regime_symbol === 'TAIEX' ? data.overview.regime_sessions ?? 0 : 0;
  const readyIndex = indexSessions >= 60;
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
      <h2 id="local-title">{loaded ? t('已匯入的日線', 'Imported prices') : t('從第一張台股日線圖開始', 'Open your first Taiwan stock chart')}</h2>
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
          <p>{t('市場狀態至少需要 60 個交易日。此指令會連網核對最近 14 個月的指數與市場成交股數。', 'Market regimes require 60 sessions. This online import checks 14 months of index prices and market volume.')}</p>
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
      {problems.length > 0 && (
        <div className="local-health">
          <Link to="/ops">{t('檢查系統狀態', 'System checks')} →</Link>
          <span>{problems.join(' · ')}</span>
        </div>
      )}
    </section>
  );
}
