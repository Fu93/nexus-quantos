import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useLocale } from '../i18n/useLocale';
import { formatTickerDisplay } from '../i18n/localizeData';
import { downloadCsv, reviewCsv } from '../api/ledger';
import type { HistoricalDecision, HistoricalReview } from '../api/types';
import DemoPath from './DemoPath';
import './decision-review.css';

type Props = { review: HistoricalReview; run: string };
const money = (n: number) => n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const isRiskBlock = (d: HistoricalDecision) => d.reason === 'bear_long' || d.reason === 'circuit_breaker_long';

/** The bundled infrastructure reports have their own dates and universes.
 * Every figure here belongs to the same backtest as the decision ledger. */
export function BacktestSummary({ review }: { review: HistoricalReview }) {
  const { t } = useLocale();
  const { sessions, costs, net_pnl: net, universe_size: universe } = review;
  const first = sessions[0];
  const last = sessions.at(-1);
  const scan = sessions.filter(day => day.scanned_symbols != null).at(-1);
  if (!first || !last) return null;
  const end = first.date.slice(0, 4) === last.date.slice(0, 4) ? last.date.slice(5) : last.date;
  const fields = [
    [t(`全期回測 · ${sessions.length} 日`, `Full run · ${sessions.length} days`), `${first.date} – ${end}`],
    [t('全期已扣費用', 'Charges included'), `NT$ ${money(costs)}`],
    [t('全期淨損益', 'Full run net P&L'), `NT$ ${net > 0 ? '+' : ''}${money(net)}`],
    [t('最近掃描具備行情', 'Last scan coverage'), scan ? `${scan.date} · ${scan.scanned_symbols}/${universe}` : '—'],
  ];
  return (
    <section className="infra-strip" aria-label={t('全期回測與掃描範圍', 'Full backtest and scan coverage')}>
      {fields.map(([label, value]) => (
        <div className="infra-cell" key={label}>
          <span className="k">{label}</span>
          <span className="v mono">{value}</span>
        </div>
      ))}
    </section>
  );
}

export function FlatPeriod({ review, start, end }: { review: HistoricalReview; start: string; end: string }) {
  const { t, isEn } = useLocale();
  const days = review.sessions.filter(s => s.date >= start && s.date <= end);
  if (!days.length || days.some(d => d.open_positions > 0)) return null;
  const scans = days.filter(d => d.scanned_symbols != null);
  const count = scans.reduce((n, s) => n + (s.candidates ?? 0), 0);
  const risk = scans.reduce((n, s) => n + (s.risk_blocked ?? 0), 0);
  const unavailable = scans.reduce((n, s) => n + (s.borrow_blocked ?? 0), 0);
  return (
    <details className="flat-period">
      <summary>{t('這段期間為何空倉？', 'Why was the account flat?')}</summary>
      <p>
        {t(`${start} 至 ${end} 每日收盤持倉皆為空。共掃描 ${scans.length} 次，${count} 筆候選中有 ${risk} 筆受風控限制。`,
          `No positions at any close from ${start} to ${end}. Risk controls blocked ${risk} of ${count} candidates across ${scans.length} scans.`)}
        {unavailable > 0 && t(`另有 ${unavailable} 筆空方訊號缺少可借券資料。`,
          ` A further ${unavailable} short signals lacked borrow data.`)}
        {' '}<Link to={isEn ? '/signals?lang=en' : '/signals'}>{t('查看決策紀錄', 'See decisions')} →</Link>
      </p>
    </details>
  );
}

function DecisionCard({ decision: d }: { decision: HistoricalDecision }) {
  const { isEn, t } = useLocale();
  const { code, name } = formatTickerDisplay(`${d.stock_id} ${d.name}`, isEn);
  const labels: Record<string, string> = {
    entered: t('已開倉', 'Entered'),
    circuit_breaker_long: t('斷路器暫停做多', 'Long entries suspended'),
    bear_long: t('空頭期間暫停做多', 'Bear-market restriction'),
    short_inventory_unavailable: t('缺少可借券資料', 'No borrow data'),
    dup_stock: t('已有同檔持倉', 'Position already open'),
    no_next_bar: t('區間內缺少下一根 K 棒', 'No next session in range'),
  };
  const isBear = d.regime === 'bear';
  const direction = d.direction === 1 ? t('多方', 'Long') : t('空方', 'Short');
  const period = ({ short: t('短期', 'Short-term'), mid: t('中期', 'Medium-term'),
    long: t('長期', 'Long-term') } as Record<string, string>)[d.period] ?? d.period;
  const regime = ({ bear: t('空頭', 'Bear'), bull: t('多頭', 'Bull'), sideways: t('盤整', 'Range'),
    sideway: t('盤整', 'Range'), caution: t('謹慎', 'Caution') } as Record<string, string>)[d.regime] ?? d.regime;
  const outcome = d.entry_date
    ? t(`下一個有報價的交易日 ${d.entry_date} 進場。分批平倉會在交易帳本分列。`,
        `Entered on ${d.entry_date}, the next quoted session. Partial exits appear separately in the ledger.`)
    : d.reason === 'circuit_breaker_long'
      ? t('策略先檢查近期平倉表現。斷路器已啟動，這筆多方訊號沒有送往次日撮合。',
        'The strategy checked recent exits first. The circuit breaker stopped this long signal before it reached the next open.')
        + (isBear ? t('當天也處於空頭，市場規則同樣禁止做多。', ' The bear-market rule also prohibited new longs.') : '')
      : d.reason === 'bear_long'
        ? t('訊號日屬於空頭，策略不建立新的多方部位。', 'The market regime on the signal date prohibited new longs.')
        : d.reason === 'dup_stock'
          ? t('次日撮合時仍持有同檔股票，策略禁止重複開倉。', 'The position was still open at the next matching session. Adding to it was disallowed.')
          : d.reason === 'short_inventory_unavailable'
            ? t('回放沒有當日可借券股數，無法確認能否借到整張股票。保留訊號，未模擬放空。',
              'The archive has no borrow quantity for the entry date. Without evidence of an available board lot, the short was skipped.')
            : t('此候選未成交。', 'This candidate did not fill.');
  return (
    <article className="decision-card" aria-live="polite">
      <div className="decision-head">
        <div>
          <div className="decision-date">{d.signal_date} · {period} · {direction} · {t('歷史訊號', 'Historical signal')}</div>
          <h2>{code} {name}</h2>
        </div>
        <strong className={d.entry_date ? 'decision-fill' : 'decision-hold'}>{labels[d.reason] ?? d.reason}</strong>
      </div>
      <dl>
        <div><dt>{t('當日收盤', 'Signal close')}</dt><dd>NT$ {money(d.close)}</dd></div>
        <div><dt>{t('大盤狀態', 'Regime')}</dt><dd>{regime}</dd></div>
        <div><dt>{t('近期勝率', 'Win rate')}</dt><dd>{d.win_rate == null ? '—' : `${(100 * d.win_rate).toFixed(1)}%`}</dd></div>
        <div><dt>{t('交易夏普值', 'Trade Sharpe')}</dt><dd>{d.trade_sharpe == null ? '—' : d.trade_sharpe.toFixed(2)}</dd></div>
      </dl>
      <p>{outcome}</p>
      <small>{d.trade_sharpe == null
        ? t('當時同週期平倉樣本不足，未估算交易夏普值。', 'Too few exits in this horizon to estimate a trade Sharpe.')
        : t(`依當時${period}策略最近 ${d.sample_size} 筆出場報酬（含分批出場）計算。交易夏普值按平均持有 7 日折算年化。勝率低於 35% 或交易夏普值低於 0 會暫停該週期做多。`,
          `Based on the last ${d.sample_size} exits for this horizon, including partial exits. Trade Sharpe assumes a seven-session holding period. A win rate below 35% or trade Sharpe below zero suspends longs for this horizon.`)}
      </small>
      {d.breaker_active === 1 && d.sample_end && d.paused_since && (
        <p>{t(
          `本輪暫停自 ${d.paused_since} 起，最後出場日 ${d.sample_end}。新出場更新後兩項指標都達標才恢復。沒有新樣本時須另行複核。`,
          `Paused since ${d.paused_since}. Last exit on ${d.sample_end}. Both tests must pass after new exits. Without new observations a separate review is required.`
        )}</p>
      )}
    </article>
  );
}

export default function DecisionReview({ review, run }: Props) {
  const { t, isEn } = useLocale();
  const [params] = useSearchParams();
  const { sessions, decisions } = review;
  const last = sessions[sessions.length - 1];
  const groups = [
    { title: t('全部候選', 'Candidates'), rows: decisions },
    { title: t('受風控限制', 'Risk blocked'), rows: decisions.filter(isRiskBlock) },
    { title: t('已持有', 'Already held'), rows: decisions.filter(d => d.reason === 'dup_stock') },
    { title: t('缺少可借券資料', 'No borrow data'), rows: decisions.filter(d => d.reason === 'short_inventory_unavailable') },
    { title: t('已開倉', 'Entered'), rows: decisions.filter(d => d.entry_date != null) },
  ];
  const [tab, setTab] = useState(0);
  const [index, setIndex] = useState(() => Math.max(0, decisions.findIndex(d => d.stock_id === params.get('symbol'))));
  const filtered = groups[tab].rows;
  const selected = filtered[index];
  const scans = sessions.filter(s => s.scanned_symbols != null).length;
  const exits = sessions.reduce((n, s) => n + s.exits, 0);
  const save = (which: 'sessions' | 'decisions') => downloadCsv(`quantos-${which}.csv`, reviewCsv(review, which, run));
  return (
    <div className="view decision-view">
      <DemoPath step="signals" selected={selected} />
      <header className="decision-intro">
        <h1>{t('歷史選股決策', 'Historical decisions')}</h1>
        <p>{t(`共 ${scans} 次掃描，依結果篩選並核對每筆交易的風控條件。`,
          `Filter decisions across ${scans} scans and inspect the risk checks for each signal.`)}</p>
        <p>{t(`最近掃描 ${last.date} · 行情 ${last.scanned_symbols} / ${review.universe_size} 檔 · 入選 ${last.candidates} 筆`,
          `Latest scan ${last.date} · Prices ${last.scanned_symbols} / ${review.universe_size} · Selected ${last.candidates}`)}</p>
      </header>
      <div className="decision-groups" role="group" aria-label={t('按決策結果篩選', 'Filter by outcome')}>
        {groups.map((g, i) => <button key={i} type="button" aria-pressed={tab === i} disabled={!g.rows.length}
          onClick={() => { setTab(i); setIndex(0); }}>{g.title} <b>{g.rows.length}</b></button>)}
      </div>
      {selected && (
        <div className="decision-body">
          <div>
            <DecisionCard decision={selected} />
            <div className="decision-controls">
              <button type="button" onClick={() => setIndex(index - 1)} disabled={index === 0}>← {t('較新', 'Newer')}</button>
              <select value={index} onChange={e => setIndex(Number(e.target.value))} aria-label={t('選擇歷史訊號', 'Select a historical signal')}>
                {filtered.map((d, i) => <option value={i} key={`${d.signal_date}-${d.stock_id}`}>
                  {i + 1}/{filtered.length} · {d.signal_date} · {d.stock_id}
                </option>)}
              </select>
              <button type="button" onClick={() => setIndex(index + 1)} disabled={index === filtered.length - 1}>{t('較早', 'Older')} →</button>
            </div>
          </div>
          <aside className="decision-audit">
            <h2>{t('全期對帳', 'Full-run ledger')}</h2>
            <p>{sessions[0].date} – {last.date}</p>
            <dl>
              <div><dt>{t('評估日 / 交易日', 'Scans / sessions')}</dt><dd>{scans} / {sessions.length}</dd></div>
              <div><dt>{t('平倉筆數', 'Exit fills')}</dt><dd>{exits}</dd></div>
              <div><dt>{t('已扣費用', 'Charges included')}</dt><dd>{money(review.costs)}</dd></div>
              <div><dt>{t('淨損益', 'Net P&L')}</dt><dd>{money(review.net_pnl)}</dd></div>
              <div><dt>{t('期末淨值', 'Closing NAV')}</dt><dd>NT$ {money(last.total_equity)}</dd></div>
            </dl>
            <p>{t('每三個交易日及期末掃描，可分批平倉。0052 暖機資料按 1 拆 7 換算。原快照成交量保留，補齊日線採證交所成交股數，未計股利。', 'Scans run every third session and at the end. Exits can be partial. The 0052 warm-up reflects its 7-for-1 split. Original volumes are preserved. Added sessions use TWSE share counts. Dividends are excluded.')}</p>
            <div className="decision-files">
              <button onClick={() => save('decisions')} type="button">{t('決策 CSV', 'Decisions CSV')} ↓</button>
              <button onClick={() => save('sessions')} type="button">{t('全期逐日 CSV', 'All sessions CSV')} ↓</button>
              <Link to={isEn ? '/execution?lang=en' : '/execution'}>{t('核對平倉明細', 'Review exits')} →</Link>
            </div>
            <small>{run}</small>
          </aside>
        </div>
      )}
    </div>
  );
}
