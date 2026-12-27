import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../api/client';
import type { CryptoSignalsResponse, UnifiedPortfolioStudy } from '../api/types';
import { csvCell, downloadCsv } from '../api/ledger';
import { useLocale } from '../i18n/useLocale';
import { SectionHead } from './primitives';
import '../styles/allocation-study.css';

type Study = UnifiedPortfolioStudy;
type Evaluation = NonNullable<Study['evaluation']>;
const pct = (n: number) => `${n.toFixed(2)}%`;
const signed = (n: number) => (n > 0 ? '+' : '') + n.toFixed(2);
const demoSymbols = '2330,2603,2881,2412';
const csv = (rows: (string | number | null | undefined)[][]) =>
  rows.map(r => r.map(csvCell).join(',')).join('\r\n') + '\r\n';

function saveWeights(d: Study) {
  const e = d.evaluation;
  const fields = ['as_of', 'asset_id', 'side', 'close_twd', 'sleeve_nav_twd', 'weight_pct',
    'annual_vol_pct', 'variance_share_pct', 'holdout_fit_through', 'holdout_initial_pct'];
  downloadCsv(`quantos-hrp-${d.end_date}.csv`, csv([
    fields,
    ...d.allocations.map(a => [d.end_date, a.asset_id, a.side, a.close_price, a.sleeve_nav_twd,
      a.weight_pct, a.volatility_pct, a.variance_share_pct, e?.fit_through, e?.weights_pct[a.asset_id]]),
    [d.end_date, 'CASH:TWD', null, null, null, d.summary.cash_pct, 0, 0, e?.fit_through, e?.cash_pct],
  ]));
}

function saveCurve(e: Evaluation) {
  downloadCsv(`quantos-hold-${e.end_date}.csv`, csv([
    ['fit_from', 'fit_through', 'start_date', 'date', 'hrp_pct', 'equal_pct', 'taiex_pct'],
    ...e.curve.map(p => [e.fit_from, e.fit_through, e.start_date, p.date, p.hrp_pct, p.equal_pct, p.taiex_pct]),
  ]));
}

function HoldingPeriod({ study }: {study: Study}) {
  const { t } = useLocale();
  const e = study.evaluation;
  const [index, inspect] = useState<number>(e?.sessions ?? 0);
  if (!e) return <p className="research-note">{t(
    '名單來自最近收盤的掃描，只顯示當期配置。輸入固定標的，可比較後續 20 個交易日。',
    'The scan selected these names at the final close. Enter a fixed basket to compare the next 20 sessions.',
  )}</p>;
  const { curve, sessions } = e;
  const row = curve[index];
  const series = [
    ['hrp_pct', 'HRP', 'var(--accent)'],
    ['equal_pct', t('等權', 'Equal'), 'var(--info)'],
    ['taiex_pct', t('加權指數', 'TAIEX'), 'var(--text-mid)'],
  ] as const;
  const points = curve.flatMap(p => series.map(([k]) => p[k]));
  const lo = Math.floor(Math.min(...points)), hi = Math.ceil(Math.max(...points));
  const x = (i: number) => i * 500 / sessions;
  const y = (v: number) => hi === lo ? 90 : 8 + 164 * (hi - v) / (hi - lo);
  const selection = row.date + ' · ' + series.map(([k, label]) => label + ' ' + pct(row[k])).join(' · ');
  return <article className="study-comparison">
    <div className="study-line">
      <h4>{t('持有 20 個交易日', '20-session hold')}</h4>
      <button type="button" className="btn-secondary" onClick={() => saveCurve(e)}>
        {t('走勢 CSV', 'Curve CSV')}
      </button>
    </div>
    <p className="research-note">{t(
      `估計期 ${e.fit_from} – ${e.fit_through}。從次日收盤 ${e.start_date} 持有至 ${e.end_date}，兩組起始現金均為 ${pct(e.cash_pct)}。`,
      `Fit from ${e.fit_from} to ${e.fit_through}. Hold from the next close on ${e.start_date} through ${e.end_date}. Both portfolios start with ${pct(e.cash_pct)} cash.`,
    )}</p>
    <div className="study-values">
      {series.map(([key, label, color]) => <div key={key}>
        <span><i style={{backgroundColor:color}} />{label}</span>
        <b className="mono">{signed(row[key])}%</b>
      </div>)}
    </div>
    <div className="study-chart">
      <span aria-hidden="true" style={{top: hi === lo ? '50%' : '5%'}}>{hi}%</span>
      {hi !== lo && <span aria-hidden="true" style={{top:'95%'}}>{lo}%</span>}
      <svg viewBox="0 0 500 180" preserveAspectRatio="none" aria-hidden="true"
        onClick={event => {
          const rect = event.currentTarget.getBoundingClientRect();
          inspect(Math.min(sessions, Math.max(0, Math.round(sessions * (event.clientX - rect.left) / rect.width))));
        }}>
        <line x1="0" x2="500" y1={y(0)} y2={y(0)} stroke="var(--text-dim)" strokeDasharray="2 4" />
        {series.slice().reverse().map(([key, , color]) =>
          <polyline key={key} fill="none" stroke={color} strokeWidth={key === 'hrp_pct' ? 2.5 : 1.8}
            strokeDasharray={key === 'equal_pct' ? '4 3' : undefined} vectorEffect="non-scaling-stroke"
            points={curve.map((p, i) => `${x(i)},${y(p[key])}`).join(' ')} />)}
        <line x1={x(index)} x2={x(index)} y1="0" y2="180" stroke="var(--text-bright)" strokeDasharray="3 3" />
      </svg>
    </div>
    <input className="study-slider" type="range" min="0" max={sessions} step="1" value={index}
      aria-label={t('比較持有日', 'Compare holding date')} aria-valuetext={selection}
      onChange={event => inspect(event.target.valueAsNumber)} />
    <div className="study-line mono"><span>{row.date}</span>
      <button type="button" className="study-jump" onClick={() => inspect(sessions)}>
        {t('回到期末', 'Final close')}
      </button>
    </div>
    <p className="research-note" role="status">
      {t('累計差距（HRP 減等權） ', 'HRP minus equal to date ')}
      <b>{signed(row.hrp_pct - row.equal_pct)} {t('個百分點', 'pp')}</b>
    </p>
    <details><summary>{t('檢查起始權重及限制', 'Inspect initial weights and limits')}</summary>
      {study.allocations.map(a => <div key={a.asset_id} className="study-line mono">
        <span>{a.asset_id}</span><span>{pct(e.weights_pct[a.asset_id])}</span></div>)}
      <p>{t(`等權每檔 ${pct(e.equal_weight_pct)}。固定名單的歷史比較，不換股，台股未計股利與交易成本。指數全額投入。`,
        `Equal weight is ${pct(e.equal_weight_pct)} per asset. This fixed-basket comparison has no rebalancing. Taiwan prices exclude dividends and trading costs. TAIEX stays fully invested.`)}</p>
    </details>
  </article>;
}

function AllocationResult({ study }: {study: Study}) {
  const { t } = useLocale();
  const { summary: s, allocations: rows } = study;
  return <div className="study-columns">
    <article>
      <div className="study-line">
        <h4>{t('期末權重與風險', 'Closing weights and risk')}</h4>
        <button type="button" className="btn-secondary" onClick={() => saveWeights(study)}>
          {t('權重 CSV', 'Weights CSV')}
        </button>
      </div>
      <p className="research-note">{study.start_date} – {study.end_date} · {study.observations} {t('筆日報酬', 'returns')} · TWD<br />
        {t('僅套用單檔及訊號卡上限，不代表帳戶可交易部位。', 'Asset and signal caps only. These are research weights, independent of account limits.')}</p>
      <div className="study-values">
        <div><span>{t('年化波動', 'Ann. vol.')}</span><b className="mono">{pct(s.portfolio_annual_vol_pct)}</b></div>
        <div><span>CVaR 95%</span><b className="mono">{pct(s.cvar_95_daily_pct)}</b></div>
        <div><span>{t('現金', 'Cash')}</span><b className="mono">{pct(s.cash_pct)}</b></div>
      </div>
      <div className="study-weights">
        <div className="study-row">
          <span>{t('標的', 'Asset')}</span><span>{t('權重', 'Weight')}</span>
          <span>{t('年化波動', 'Ann. vol.')}</span><span>{t('變異占比', 'Risk share')}</span>
        </div>
        {rows.map(a => <div className="study-row mono" key={a.asset_id}>
          <span>{a.code}{a.asset_class === 'CRYPTO_PERP' && <small>{a.side}</small>}</span>
          <span>{pct(a.weight_pct)}</span><span>{pct(a.volatility_pct)}</span>
          <span>{pct(a.variance_share_pct)}</span>
          <i style={{width:pct(a.weight_pct)}} />
        </div>)}
      </div>
      <p className="research-note">{t(
        `變異占比衡量各檔對組合風險的貢獻。假設每日回到期末權重，最差 ${s.tail_count} 天的平均損失是 ${pct(s.cvar_95_daily_pct)}。`,
        `Risk share measures each asset’s contribution to portfolio variance. At constant closing weights, the worst ${s.tail_count} days averaged a loss of ${pct(s.cvar_95_daily_pct)}.`
      )}</p>
      {!!s.crypto_perp_allocation_pct && <p className="research-note">{t(
        '合約權重是已含方向、匯率和資金費的台幣淨值序列占比，無下單功能。',
        'Perpetual weights refer to TWD sleeves that include direction, FX and funding. No orders are sent.',
      )}</p>}
    </article>
    <HoldingPeriod study={study} />
  </div>;
}

export default function AllocationStudy({ demo }: {demo: boolean}) {
  const { t } = useLocale();
  const id = useRef(0);
  const [symbols, setSymbols] = useState(demo ? demoSymbols : '');
  const [days, setDays] = useState(60);
  const [cap, setCap] = useState(40);
  const [study, setStudy] = useState<Study | null>(null);
  const [problem, setProblem] = useState('');
  const [busy, setBusy] = useState(false);
  const clear = useCallback(() => {
    id.current++;
    setStudy(null);
    setProblem('');
    setBusy(false);
  }, []);
  const run = useCallback(async (basket: string, windowSize: number, ceiling: number) => {
    clear();
    const request = id.current;
    const names = basket.trim().toUpperCase().replaceAll('，', ',');
    if (!names && demo) return setProblem('NEED_2_TO_24_ASSETS');
    setBusy(true);
    try {
      const r = await api.unifiedPortfolio(names || undefined, windowSize, ceiling);
      if (request !== id.current) return;
      if (!r || r.status !== 'success') {
        setProblem(r?.reason || 'DATA_UNAVAILABLE');
        return;
      }
      const expected = names.split(',').map(s => s.trim().replace(/^TW:/, ''));
      const matches = names ? (r.universe === 'FIXED_BASKET' && expected.length === r.allocations.length &&
        r.allocations.every((a, i) => expected[i] === a.asset_id.replace(/^TW:/, ''))) : r.universe === 'CURRENT_SCAN';
      if (!matches || r.cap_pct !== ceiling || r.observations !== windowSize || (r.source === 'demo_csv') !== demo) {
        setProblem('MISMATCHED_STUDY');
        return;
      }
      setStudy(r);
    } catch {
      if (request === id.current) setProblem('DATA_UNAVAILABLE');
    } finally {
      if (request === id.current) setBusy(false);
    }
  }, [clear, demo]);
  useEffect(() => {
    void run(demo ? demoSymbols : '', 60, 40);
    return () => { id.current++; };
  }, [demo, run]);
  const examples = [
    [demoSymbols, t('跨產業', 'Mixed sectors')],
    ['2330,2454,2317,2382', t('電子股', 'Technology')],
    ['0050,0051,0052', 'ETF'],
  ];
  const help = () => {
    if (problem === 'NO_SCAN' || problem === 'NOT_ENOUGH_ACTIVE_CARDS') return t(
      '可用的當期掃描標的少於兩檔。請輸入固定名單，或重新執行掃描。',
      'Fewer than two current scan candidates. Enter a fixed basket or refresh the scan.',
    );
    if (problem.includes('SLEEVE')) return t(
      '請檢查合約淨值檔，須有每個台股收盤時間的台幣淨值。',
      'Provide a TWD sleeve NAV at every Taiwan closing time.',
    );
    if (['DUPLICATE_ASSET','INVALID_BASKET','NEED_2_TO_24_ASSETS','TW_ASSET_REQUIRED'].includes(problem)) return t(
      '請填寫 2 至 24 個不同代號，至少包含一檔台股。',
      'Enter 2 to 24 distinct assets, including a Taiwan security.',
    );
    return t('無法核對本期配置。請檢查代號及共同收盤日期，或縮短估計期。',
      'Could not verify this allocation. Check symbols and matching closes, or shorten the estimation window.');
  };
  return <section id="risk-study" className="allocation-study">
    <SectionHead title={t('風險平價能贏過等權嗎？', 'Does risk parity beat equal weight?')}
      sub={t('用階層風險平價（HRP）分配資金，與同一組標的比較。僅供歷史研究。',
        'Compare hierarchical risk parity (HRP) with the same basket at equal weights. Historical research only.')} />
    <div className="card">
      {demo && <div className="study-presets">
        <span>{t('歷史快照','Snapshot')}</span>
        {examples.map(([basket, label]) => <button key={basket} type="button" aria-pressed={symbols === basket}
          onClick={() => { setSymbols(basket); void run(basket, days, cap); }}>{label}</button>)}
      </div>}
      <form onSubmit={event => { event.preventDefault(); void run(symbols, days, cap); }}>
        <label>{t('固定名單', 'Fixed basket')}
          <input type="text" value={symbols} autoComplete="off" maxLength={600}
            placeholder={demo ? demoSymbols : t('留空使用當期掃描', 'Blank for current scan')}
            onChange={e => {clear(); setSymbols(e.target.value);}} />
        </label>
        <label>{t('估計天數', 'Fit sessions')}
          <select value={days} onChange={e => {clear(); setDays(Number(e.target.value));}}>
            {[20,40,60,90,120].map(n => <option key={n}>{n}</option>)}
          </select>
        </label>
        <label>{t('單檔上限', 'Asset cap')}
          <select value={cap} onChange={e => {clear(); setCap(Number(e.target.value));}}>
            {[10,20,25,30,40,50,60,100].map(n => <option value={n} key={n}>{n}%</option>)}
          </select>
        </label>
        <button type="submit" className="btn-primary" disabled={busy}>
          {busy ? t('計算中…','Calculating…') : t('比較結果', 'Run comparison')}
        </button>
      </form>
      {!demo && <details><summary>{t('使用本機資料', 'Use local observations')}</summary>
        <p>{t('台股代號以逗號分隔，如 2330,2603。加入 CRYPTO:BTCUSDT:SHORT 需提供同期間 13:30 的台幣淨值檔。留空只採用當期通過風控的掃描卡。',
          'Separate Taiwan symbols with commas, e.g. 2330,2603. Adding CRYPTO:BTCUSDT:SHORT requires dated TWD values at 13:30. Leave blank to use current risk-approved scan cards.')}</p>
      </details>}
      {problem ? <p className="research-note" role="status">{help()} <code>{problem}</code></p> : null}
      {study ? <AllocationResult study={study} /> : null}
      {study?.evaluation && <p className="research-note study-method">{t(
        '固定名單可能有選樣偏誤。台股採收盤價，不含股利及交易成本。加權指數未保留現金。',
        'Selecting a fixed basket can bias the comparison. Taiwan prices exclude dividends and trading costs. TAIEX is fully invested.',
      )}</p>}
    </div>
  </section>;
}

export function SignalArchive() {
  const { t } = useLocale();
  const [payload, setPayload] = useState<CryptoSignalsResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const load = async () => {
    setPayload(null);
    setBusy(true);
    try { setPayload((await api.cryptoSignals()) ?? { status: 'error' }); }
    catch { setPayload({ status: 'error' }); }
    finally { setBusy(false); }
  };
  return <section className="allocation-study" id="signal-archive">
    <SectionHead title={t('加密合約訊號紀錄', 'Perpetual signal archive')}
      sub={t('本機歷史紀錄，時間為台北時間。訊號不會加入配置計算。',
        'Local historical records in Taipei time. These signals are excluded from the allocation.')}
      right={<button className="btn-secondary" disabled={busy} onClick={load}>
        {busy ? t('讀取中…', 'Reading…') : t('讀取紀錄', 'Read archive')}
      </button>} />
    {!busy && payload?.status === 'success' && <div className="card">
      <p className="research-note">{t('顯示筆數', 'Records shown')} {payload.signals.length} / {payload.total_recorded}</p>
      {payload.signals.map((s, i) => <div className="study-archive-row" key={s.timestamp + s.symbol + i}>
        <time>{s.timestamp}</time><b>{s.symbol} · {s.side}</b>
        <span>{t('價格', 'Price')} {s.price}</span>
        <span>{t('停損 / 停利', 'Stop / target')} {s.sl ?? '—'} / {s.tp ?? '—'}</span>
        <span>{t('費率', 'Funding')} {s.funding_pct == null ? '—' : `${s.funding_pct.toFixed(4)}%`}</span>
        {s.degraded && <span>{t('資料不完整', 'Partial data')}</span>}
      </div>)}
    </div>}
    {payload && payload.status !== 'success' && <p role="status" className="research-note">
      {t('未取得可核對的紀錄。', 'No verifiable records available.')} {payload.reason}
    </p>}
  </section>;
}
