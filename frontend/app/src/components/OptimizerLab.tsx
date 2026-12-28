import { useState, type FormEvent } from 'react';
import { api } from '../api/client';
import type { PortfolioCoverage } from '../api/schemas';
import type { PortfolioOptimizeResponse } from '../api/types';
import { localizeSector } from '../i18n/localizeData';
import { useLocale } from '../i18n/useLocale';
import { SectionHead } from './primitives';

type Objective = Parameters<typeof api.optimizePortfolio>[0]['objective'];
const pct = (x?: number | null) => x == null ? '—' : `${(100 * x).toFixed(2)}%`;

export default function OptimizerLab() {
  const { t, isEn } = useLocale();
  const [result, setResult] = useState<PortfolioOptimizeResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [coverage, setCoverage] = useState<PortfolioCoverage | null>(null);
  const [loading, setLoading] = useState(false);

  const clear = () => {
    setResult(null);
    setCoverage(null);
    setError(null);
  };

  async function optimize(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (loading) return;
    clear();
    const form = new FormData(event.currentTarget);
    const symbols = String(form.get('symbols')).toUpperCase().split(/[,，\s]+/).filter(Boolean);
    if (symbols.length < 2 || new Set(symbols).size !== symbols.length) {
      setError(t('請輸入至少兩檔不重複的股票代號。', 'Enter at least two distinct symbols.'));
      return;
    }
    setLoading(true);
    try {
      const response = await api.optimizePortfolio({
        symbols,
        objective: form.get('objective') as Objective,
        max_single_weight: Number(form.get('single')),
        max_sector_weight: Number(form.get('sector')),
      });
      setResult(response.data);
      setCoverage(response.coverage ?? null);
      setError(response.error ?? null);
    } finally {
      setLoading(false);
    }
  }

  const ref = result?.hrp_comparison;
  return (
    <section className="optimizer-lab" id="allocation">
      <SectionHead
        title={t('組合配置實驗室', 'Allocation lab')}
        sub={t(
          '主組合同時限制單檔與產業權重。HRP 對照組只限制單檔權重。未配置資金留在現金，計算集中度時現金算一個部位。',
          'The primary portfolio caps both names and sectors. The HRP reference caps names only. Residual cash counts as one holding in both concentration measures.',
        )}
      />
      <div className="card">
        <form onSubmit={optimize} onChange={clear}>
          <fieldset className="allocation-controls" disabled={loading}>
            <label>{t('標的清單', 'Symbols')}
              <input name="symbols" required defaultValue="2330, 2454, 2317, 2382, 2603" aria-label="Optimizer symbols" />
            </label>
            <label>{t('主組合目標', 'Primary objective')}
              <select name="objective" aria-label="Optimizer objective">
                <option value="MAX_SHARPE">MAX_SHARPE</option>
                <option value="HRP">HRP</option>
                <option value="MIN_VARIANCE">MIN_VARIANCE</option>
                <option value="RISK_PARITY">RISK_PARITY</option>
              </select>
            </label>
            <label>{t('單檔上限 (0–1)', 'Name cap (0–1)')}
              <input type="number" min="0.01" max="1" step="0.01" name="single" required defaultValue="0.30" aria-label="Max single weight" />
            </label>
            <label>{t('產業上限 (0–1)', 'Sector cap (0–1)')}
              <input type="number" min="0.01" max="1" step="0.01" name="sector" required defaultValue="0.45" aria-label="Max sector weight" />
            </label>
            <button type="submit" className="btn-primary">
              {loading ? t('計算中…', 'Solving…') : t('比較配置', 'Compare weights')}
            </button>
          </fieldset>
        </form>
        {coverage && (
          <div className="allocation-error" role="status">
            <b>{t(
              `共同收盤日只有 ${coverage.common_closes} 天，配置至少需要 ${coverage.required_closes} 天。`,
              `Only ${coverage.common_closes} shared closes. At least ${coverage.required_closes} are needed.`,
            )}</b>
            <p>{t('每檔收盤筆數', 'Closes by symbol')} · {Object.entries(coverage.per_symbol)
              .map(([s, n]) => `${s} (${n})`).join(' · ')}</p>
            {t('請補齊相同交易日的股價。所有股票都會保留在清單中。',
              'Load the same trading dates for each symbol. The full selection is preserved.')}
          </div>
        )}
        {error && <p role="alert" className="allocation-error">{error}</p>}
        {result && (
          <div className="allocation-results" aria-live="polite">
            <p className="kpi-note mono">
              {result.sample_start} – {result.sample_end} · {result.overlapping_bars} {t('個共同報酬區間', 'aligned returns')} · {result.solver}
            </p>
            <div className="table-card" role="region" aria-label={t('配置比較', 'Allocation comparison')} tabIndex={0}>
              <table>
                <thead>
                  <tr>
                    <th>{t('標的', 'Holding')}</th>
                    <th>{t('產業', 'Sector')}</th>
                    <th><span className="compact-limit">{t('主組合', 'Primary')}</span><span className="full-limit">{result.objective} · {t('含產業上限', 'Sector cap')} {pct(result.max_sector_weight_limit)}</span></th>
                    <th><span className="compact-limit">{t('HRP 對照', 'HRP ref.')}</span><span className="full-limit">HRP · {t('僅單檔上限', 'Name cap only')} {pct(result.max_single_weight_limit)}</span></th>
                    <th>{t('對照減主組合', 'Ref. − primary')} (pp)</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(result.weights).map(([sym, weight]) => {
                    const other = ref?.weights[sym];
                    return (
                      <tr key={sym}>
                        <td className="ticker">{sym}<small className="compact-limit">{localizeSector(result.sector_map?.[sym], isEn)}</small></td>
                        <td>{localizeSector(result.sector_map?.[sym], isEn)}</td>
                        <td className="mono">{pct(weight)}</td>
                        <td className="mono">{pct(other)}</td>
                        <td className="mono">{other != null ? ((other - weight) * 100).toFixed(2) : '—'}</td>
                      </tr>
                    );
                  })}
                  <tr className="allocation-cash">
                    <td colSpan={2}>{t('現金', 'Cash')}</td>
                    <td>{pct(result.cash_weight)}</td>
                    <td>{pct(ref?.cash_weight)}</td>
                    <td>{result.cash_weight != null && ref?.cash_weight != null
                      ? ((ref.cash_weight - result.cash_weight) * 100).toFixed(2) : '—'}</td>
                  </tr>
                  <tr>
                    <td colSpan={2}>{t('集中度 HHI', 'HHI')}</td>
                    <td>{result.herfindahl_index ?? '—'}</td>
                    <td>{ref?.herfindahl_index ?? '—'}</td>
                    <td />
                  </tr>
                  <tr>
                    <td colSpan={2}>{t('有效部位數', 'Eff. holdings')}</td>
                    <td>{result.effective_n ?? '—'}</td>
                    <td>{ref?.effective_n ?? '—'}</td>
                    <td />
                  </tr>
                  <tr>
                    <td colSpan={2}>{t('年化波動率', 'Annual volatility')}</td>
                    <td>{result.annual_volatility_pct != null ? `${result.annual_volatility_pct}%` : '—'}</td>
                    <td>{ref?.annual_volatility_pct != null ? `${ref.annual_volatility_pct}%` : '—'}</td>
                    <td />
                  </tr>
                </tbody>
              </table>
            </div>
            <p className="kpi-note">
              {t('主組合夏普比率', 'Primary Sharpe')} {result.sharpe_ratio ?? '—'} · {t('HRP 多元化比率', 'HRP diversification')} {ref?.diversification_ratio ?? '—'}
              {ref?.ordered_symbols && <> · {t('分群順序', 'Cluster order')} {ref.ordered_symbols.join(' → ')}</>}
            </p>
          </div>
        )}
      </div>
    </section>
  );
}
