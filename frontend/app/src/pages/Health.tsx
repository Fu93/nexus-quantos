import { useEffect } from 'react';
import { useData } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';
import { Card, SectionHead } from '../components/primitives';
import { IconAlertTriangle } from '../components/Icons';
import type { DataHealthComponent, HealthData } from '../api/types';

type HealthTone = 'ok' | 'warn' | 'crit';

function toneFor(status?: string | null): HealthTone {
  if (status === 'ok' || status === 'complete') return 'ok';
  if (status === 'degraded' || status === 'error' || status === 'unavailable') return 'crit';
  return 'warn';
}

function toneColor(tone: HealthTone): string {
  if (tone === 'ok') return 'var(--ok)';
  if (tone === 'crit') return 'var(--crit)';
  return 'var(--warn)';
}

export default function Health() {
  const { data, ensureSlice } = useData();
  const { t } = useLocale();

  useEffect(() => {
    ensureSlice('schedules');
  }, [ensureSlice]);

  const statusLabel = (status?: string | null): string => {
    const map: Record<string, string> = {
      ok: t('正常', 'OK'),
      complete: t('完整', 'Complete'),
      partial: t('部分', 'Partial'),
      stale: t('過期', 'Stale'),
      degraded: t('降級', 'Degraded'),
      error: t('錯誤', 'Error'),
      unavailable: t('不可用', 'Unavailable'),
      unknown: t('未知', 'Unknown'),
    };
    if (!status) return map.unknown;
    return map[status] ?? status;
  };

  const visibleReason = (component: DataHealthComponent | null | undefined, status: string): string | null => {
    if (!component) return t('未回報', 'Not reported');
    if (status === 'ok') return null;
    return component.reason || t(`狀態 ${status}`, `Status: ${status}`);
  };

  const pulseToken = (h?: HealthData | null): { cls: string; label: string } => {
    if (!h?.pytest) return { cls: 'var(--text-mid)', label: h ? t('未回報', 'Unavailable') : t('載入中', 'Loading') };
    const p = h.pytest;
    if (p.running) return { cls: 'var(--warn)', label: t('執行中', 'Running') };
    if (p.ok == null) return { cls: 'var(--text-mid)', label: t('未執行', 'Not run') };
    if (p.ok) return { cls: 'var(--ok)', label: t(`通過 ${p.passed}/${p.total}`, `Pass ${p.passed}/${p.total}`) };
    if (!p.total) return { cls: 'var(--crit)', label: t('執行錯誤', 'Check error') };
    return { cls: 'var(--crit)', label: t(`失敗 ${p.failed}/${p.total}`, `Fail ${p.failed}/${p.total}`) };
  };

  const h = data.health;
  const pt = pulseToken(h);
  const probe = h?.pytest;
  const probeDetail = () => {
    if (!probe) return h ? t('尚無回報', 'No result') : t('載入中…', 'Loading…');
    if (probe.running) return t('正在檢查本機核心功能。', 'Running local checks.');
    if (probe.ok == null) {
      if (probe.reason === 'DEMO_MODE') return t('歷史示範不執行測試。', 'Historical demos skip local tests.');
      if (probe.reason === 'OFFLINE_MODE') return t('離線模式不自動執行測試。', 'Offline mode skips automatic tests.');
      if (probe.reason === 'TEST_SUITE_NOT_INSTALLED') {
        return t('這份安裝未含完整測試環境。可在專案原始碼目錄執行 pytest。', 'Local tests require the source checkout and pytest.');
      }
      return t('尚無測試結果。', 'No test results yet.');
    }
    if (probe.ok) return probe.last_run ? t(`最近執行於 ${probe.last_run}`, `Last run ${probe.last_run}`) : '';
    return [probe.last_run, probe.detail].filter(Boolean).join(' · ');
  };

  const dh = h?.data_health;
  const chain = dh?.daily_chain;
  const fund = dh?.fundamentals;
  const chainStatus = chain?.status ?? 'unknown';
  const fundStatus = fund?.status ?? 'unknown';
  const overallStatus = !h || !dh
    ? 'unknown'
    : (dh.status === 'ok' && (dh.stale || chainStatus !== 'ok' || fundStatus !== 'ok'))
      ? 'degraded'
      : (dh.status ?? 'unknown');
  const overallTone = toneFor(overallStatus);
  const overallReason = h && !dh
    ? t('尚未收到資料健康報告，請重新整理。', 'Data health report pending. Refresh to check again.')
    : null;
  const chainReason = visibleReason(chain, chainStatus);
  const detailReason = visibleReason(fund, fundStatus)?.split('; FILING_COVERAGE:')[0];
  const fundReason = detailReason?.startsWith('FILING_COVERAGE:') ? null
    : detailReason === 'REPORT_MISSING' ? t('缺少每日覆蓋報告。', 'Daily coverage report missing.') : detailReason;
  const scopeName = fund?.universe === 'demo_equities' ? t('範例普通股', 'Demo equities')
    : fund?.universe === 'local_equities' ? t('本機普通股', 'Local equities')
    : fund?.universe === 'tracked_equities' ? t('追蹤普通股', 'Tracked equities') : t('基本面', 'Fundamentals');
  const separateHolding = fund?.universe === 'demo_equities' && fund.missing_fscore_codes?.length === 1 &&
    fund.missing_fscore_codes[0] === '2881' && fund.missing_fscore === 1;
  const missing = (codes?: string[] | null, total?: number | null) => {
    if (!codes?.length) return null;
    const more = (total ?? 0) - codes.length;
    return codes.join(', ') + (more > 0 ? t(`，另有 ${more} 檔`, ` and ${more} more`) : '');
  };
  const fundCoverage = fund?.both_covered != null && fund?.universe_size != null && fund.universe_size > 0
    ? `${fund.both_covered}/${fund.universe_size} (${fund.coverage_pct != null ? fund.coverage_pct : '?'}%)`
    : null;

  useEffect(() => {
    if (window.location.hash !== '#filing-coverage' || !fundCoverage) return;
    const panel = document.getElementById('health-data-fundamentals-reason');
    panel?.focus({ preventScroll: true });
    panel?.scrollIntoView?.({ block: 'center' });
  }, [Boolean(fundCoverage)]);

  const prov = h?.ml_model_provenance;
  const schedules = data.schedules ?? [];

  return (
    <div className="view">
      <SectionHead
        title={t('基礎維護與營運狀態', 'Infrastructure & Data Chain Health')}
        sub={t('系統環境、ML 模型血統稽核與排程追蹤', 'Runtime telemetry, Purged-CV ML provenance & scheduler')}
      />

      <Card style={{ marginBottom: 18 }}>
        <div className="card-title">{t('本機核心測試 · pytest', 'Local checks · pytest')}</div>
        <div
          id="health-pytest-pulses"
          role="status"
          aria-label={t(`最近 pytest 狀態：${pt.label}`, `Latest pytest status: ${pt.label}`)}
          style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}
        >
          <span
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 8,
              padding: '5px 12px',
              borderRadius: 6,
              border: `1px solid ${pt.cls}`,
              color: pt.cls,
              fontFamily: 'var(--mono)',
              fontSize: 13,
              fontWeight: 600,
            }}
          >
            <span
              style={{
                width: 8,
                height: 8,
                borderRadius: '50%',
                background: pt.cls,
                display: 'inline-block',
              }}
            />
            {pt.label}
          </span>
          <span className="kpi-note" style={{ marginTop: 0 }}>
            {probeDetail()}
          </span>
        </div>
      </Card>

      {/* v1.2.0 Pillar 6D: ML Model Provenance & Drift Guard */}
      <Card style={{ marginBottom: 18 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
          <div className="card-title" style={{ marginBottom: 0 }}>
            {t('ML 模型血統與漂移守門 (Purged-CV Provenance)', 'ML Model Provenance & Drift Guard (Purged-CV)')}
          </div>
          <span className={`badge ${prov && !prov.stale_warning && prov.meta_present ? 'nominal' : 'alert'}`}>
            {!prov
              ? t('未回報', 'UNREPORTED')
              : prov.stale_warning
                ? t('需重訓 / 血統缺失', 'STALE / UNVERIFIED')
                : t('血統已驗章', 'PROVENANCE_OK')}
          </span>
        </div>
        <div className="fresh-row">
          <span className="tbl">{t('推論引擎狀態', 'Model Capability')}</span>
          <span className={`date ${h?.ml_model_status === 'Loaded' ? 'ok' : 'warn'}`}>
            {h?.ml_model_status ?? t('載入中...', 'Loading...')}
          </span>
        </div>
        <div className="fresh-row">
          <span className="tbl">{t('交叉驗證方法 / 訓練區間', 'CV Method / Train Window')}</span>
          <span className="date mono">
            {prov?.meta_present
              ? `${prov.cv_method ?? 'CPCV'} (${prov.train_start ?? '?'} -> ${prov.train_end ?? '?'})`
              : t('尚未建立 sidecar 血統檔', 'No sidecar .meta.json recorded')}
          </span>
        </div>
        <div className="fresh-row">
          <span className="tbl">{t('樣本外 Rank IC / 模型齡期', 'OOS Rank IC / Model Age')}</span>
          <span className="date mono">
            {prov?.meta_present
              ? `${prov.oos_rank_ic_mean != null ? prov.oos_rank_ic_mean.toFixed(4) : '--'} / ${prov.age_days != null ? `${prov.age_days}d` : '--'}`
              : '--'}
          </span>
        </div>
        <div className="fresh-row">
          <span className="tbl">{t('產物 SHA-256 校驗', 'Artifact SHA-256 Integrity')}</span>
          <span
            className={`date mono ${prov?.integrity_ok === true ? 'ok' : prov?.integrity_ok === false ? 'crit' : 'warn'}`}
          >
            {prov?.model_sha256
              ? `${prov.model_sha256.slice(0, 16)}... (${prov.integrity_ok === true ? 'VERIFIED' : prov.integrity_ok === false ? 'MISMATCH' : 'UNCHECKED'})`
              : t('尚未校驗', 'Unverified')}
          </span>
        </div>
        {prov?.warning && (
          <div className="kpi-note mono" style={{ color: 'var(--regime-defense)', marginTop: 8, display: 'inline-flex', alignItems: 'center', gap: 5 }}>
            <IconAlertTriangle size={12.5} /> {prov.warning}
          </div>
        )}
      </Card>

      <Card style={{ marginBottom: 18 }}>
        <div className="card-title">{t('資料來源與管線狀態 (Data Freshness)', 'Data Sources & Pipeline Freshness')}</div>
        <div className="fresh-row">
          <span className="tbl">{t('price_cache 最新', 'price_cache Latest')}</span>
          <span className="date">{h?.price_cache_time ?? t('載入中...', 'Loading...')}</span>
        </div>
        <div className="fresh-row">
          <span className="tbl">{t('price_cache 檔數', 'price_cache Files')}</span>
          <span className={`date ${(h?.price_cache_count ?? 0) > 1000 ? 'ok' : 'warn'}`}>
            {h?.price_cache_count ? `${h.price_cache_count}` : t('載入中...', 'Loading...')}
          </span>
        </div>
        <div className="fresh-row">
          <span className="tbl">{t('DB 連線', 'Database Connection')}</span>
          <span className={`date ${h?.db_status === 'connected' ? 'ok' : 'crit'}`}>
            {h?.db_status ?? t('載入中...', 'Loading...')}
          </span>
        </div>
        <div className="fresh-row" style={{ marginTop: 12 }}>
          <span className="tbl">{t('資料健康', 'Overall Data Health')}</span>
          <span id="health-data-overall" className="date" style={{ color: toneColor(overallTone), fontWeight: 600 }}>
            {h ? statusLabel(overallStatus) : t('載入中...', 'Loading...')}
          </span>
        </div>
        {overallReason && (
          <div id="health-data-overall-reason" className="kpi-note" style={{ fontFamily: 'var(--mono)', lineHeight: 1.6 }}>
            {overallReason}
          </div>
        )}
        <div className="fresh-row">
          <span className="tbl">{t('每日資料鏈', 'Daily Data Chain')}</span>
          <span id="health-data-chain-status" className="date" style={{ color: toneColor(toneFor(chainStatus)), fontWeight: 600 }}>
            {h ? statusLabel(chainStatus) : t('載入中...', 'Loading...')}
          </span>
        </div>
        {chainReason && (
          <div id="health-data-chain-reason" className="kpi-note" style={{ fontFamily: 'var(--mono)', lineHeight: 1.6 }}>
            {chainReason}
          </div>
        )}
        <div className="fresh-row">
          <span className="tbl">{t('基本面覆蓋', 'Fundamentals Coverage')}</span>
          <span id="health-data-fundamentals-status" className="date" style={{ color: toneColor(toneFor(fundStatus)), fontWeight: 600 }}>
            {h ? statusLabel(fundStatus) : t('載入中...', 'Loading...')}
          </span>
        </div>
        {(fundCoverage || fundReason) && (
          <div id="health-data-fundamentals-reason" className="kpi-note" tabIndex={-1}
            style={{ color: 'var(--text-mid)', fontFamily: 'var(--mono)', fontSize: '.8rem', lineHeight: 1.6 }}>
            {fundCoverage && <div style={{ color: 'var(--text)' }}>{scopeName} · {t('兩項齊備', 'Both measures')} {fundCoverage}</div>}
            {fundCoverage && fund?.local_coverage_status && (
              <div id="filing-coverage" style={{ overflowWrap: 'anywhere', lineHeight: 1.75 }}>
                <div>{t('申報月份', 'Filing month')} {fund.required_filing_month}</div>
                {[
                  { label: 'ROE', n: fund.roe_covered, missing: missing(fund.missing_roe_codes, fund.missing_roe) },
                  { label: t('九項財務分數', 'Quarterly score'), n: fund.fscore_covered, separateHolding,
                    missing: missing(fund.missing_fscore_codes, fund.missing_fscore) },
                ].map(row => <div key={row.label}>
                  {row.label} {row.n}/{row.separateHolding && fund.universe_size ? fund.universe_size - 1 : fund.universe_size}
                  {row.separateHolding && t(' · 2881 富邦金採金控報表，不適用一般企業九項檢查。見收盤研究的權益占資產比。', ' · 2881 files as a financial holding. See equity / assets in the closing report instead of industrial checks.')}
                  {!row.separateHolding && row.missing && <span style={{ color: 'var(--warn)' }}> · {t('缺少', 'Missing')} {row.missing}</span>}
                </div>)}
                {fund.universe === 'demo_equities' && <div>{t(
                  '範圍涵蓋回放中的普通股，排除 ETF。以申報期限估算可用日期。',
                  'Counts include the replay equities and exclude ETFs. Filing deadlines approximate availability.'
                )}</div>}
              </div>
            )}
            {fundReason && <div>{fundReason}</div>}
          </div>
        )}
        <div className="fresh-row" style={{ marginTop: 12 }}>
          <span className="tbl" style={{ color: 'var(--text-mid)' }}>{t('管線最後執行', 'Last Pipeline Run')}</span>
          <span className="date" style={{ color: 'var(--text-mid)' }}>{h?.pipeline_last_run ?? t('載入中...', 'Loading...')}</span>
        </div>
        <div className="fresh-row">
          <span className="tbl">{t('管線狀態', 'Pipeline Status')}</span>
          <span
            className={`date ${
              h?.pipeline_status === 'completed' || String(h?.pipeline_status || '').startsWith('SUCCESS')
                ? 'ok'
                : h?.pipeline_status === 'partial'
                  ? 'warn'
                  : ''
            }`}
          >
            {h?.pipeline_status ?? t('載入中...', 'Loading...')}
          </span>
        </div>
        <div className="fresh-row">
          <span className="tbl">{t('執行當日大盤', 'Run-Day Regime')}</span>
          <span
            className={`date ${
              h?.pipeline_regime === 'bull'
                ? 'ok'
                : 'warn'
            }`}
          >
            {h?.pipeline_regime ?? t('載入中...', 'Loading...')}
          </span>
        </div>
        <div className="fresh-row">
          <span className="tbl">{t('選股宇宙大小', 'Universe Size')}</span>
          <span className="date mono">{h?.pipeline_universe_size ?? t('未取得', 'Unavailable')}</span>
        </div>
        <div className="fresh-row">
          <span className="tbl">{t('發出訊號數', 'Emitted Signals')}</span>
          <span className={`date mono ${(h?.pipeline_signal_count ?? 0) > 0 ? 'ok' : ''}`}>
            {h?.pipeline_signal_count ?? t('未取得', 'Unavailable')}
          </span>
        </div>
      </Card>

      {/* Registered OS / Cron Schedules Table (previously fetched by ensureSlice('schedules') but unrendered) */}
      <div className="table-card">
        <div className="card-title" style={{ padding: '16px 20px 12px', marginBottom: 0 }}>
          {t('系統自動化排程追蹤 (Registered Schedules)', 'Registered Automation Schedules')} ({schedules.length})
        </div>
        <table>
          <thead>
            <tr>
              <th>{t('排程任務', 'Task')}</th>
              <th>{t('名稱', 'Label')}</th>
              <th>{t('狀態', 'State')}</th>
              <th>{t('上次執行', 'Last Run')}</th>
              <th>{t('下次執行', 'Next Run')}</th>
            </tr>
          </thead>
          <tbody>
            {schedules.length > 0 ? (
              schedules.map((sc) => (
                <tr key={sc.task}>
                  <td className="mono">{sc.task}</td>
                  <td>{sc.label}</td>
                  <td className="mono">{sc.state ?? '--'}</td>
                  <td className="mono">{sc.last_run ?? '--'}</td>
                  <td className="mono">{sc.next_run ?? '--'}</td>
                </tr>
              ))
            ) : (
              <tr>
                <td colSpan={5} style={{ textAlign: 'center', color: 'var(--text-dim)', padding: 16, fontSize: 12 }}>
                  {t(
                    '尚未在本機作業系統註冊背景排程（可使用 python cron_runner.py 手動啟動）',
                    'No OS-level background schedules registered (run python cron_runner.py manually)',
                  )}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
