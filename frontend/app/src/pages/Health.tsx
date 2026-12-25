import { useEffect } from 'react';
import { useData } from '../store/DataProvider';
import { Card, SectionHead } from '../components/primitives';
import type { DataHealthComponent } from '../api/types';

type HealthTone = 'ok' | 'warn' | 'crit';

const STATUS_LABELS: Record<string, string> = {
  ok: '正常',
  complete: '完整',
  partial: '部分',
  stale: '過期',
  degraded: '降級',
  error: '錯誤',
  unavailable: '不可用',
  unknown: '未知',
};

function statusLabel(status?: string | null): string {
  if (!status) return '未知';
  return STATUS_LABELS[status] ?? status;
}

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

function visibleReason(component: DataHealthComponent | null | undefined, status: string): string | null {
  if (!component) return '未回報';
  if (status === 'ok') return null;
  return component.reason || `狀態 ${status}`;
}

/** 根據 pytest 狀態回傳對應的 CSS 變數 token */
function pulseToken(h?: any): { cls: string; label: string } {
  if (!h?.pytest) return { cls: 'var(--text-mid)', label: '載入中' };
  const p = h.pytest;
  if (p.running) return { cls: 'var(--warn)', label: '執行中' };
  if (p.ok) return { cls: 'var(--ok)', label: `通過 ${p.passed}/${p.total}` };
  return { cls: 'var(--crit)', label: `失敗 ${p.failed}/${p.total}` };
}

export default function Health() {
  const { data, ensureSlice } = useData();
  useEffect(() => {
    ensureSlice('schedules');
  }, [ensureSlice]);
  const h = data.health;
  const pt = pulseToken(h);

  const dh = h?.data_health;
  const chain = dh?.daily_chain;
  const fund = dh?.fundamentals;
  const chainStatus = chain?.status ?? 'unknown';
  const fundStatus = fund?.status ?? 'unknown';
  // Fail closed: if the aggregate says ok but a component is not, show degraded.
  const overallStatus = !h || !dh
    ? 'unknown'
    : (dh.status === 'ok' && (dh.stale || chainStatus !== 'ok' || fundStatus !== 'ok'))
      ? 'degraded'
      : (dh.status ?? 'unknown');
  const overallTone = toneFor(overallStatus);
  const overallReason = h && !dh ? '後端未提供 data_health；不得視為正常' : null;
  const chainReason = visibleReason(chain, chainStatus);
  const fundReason = visibleReason(fund, fundStatus);
  const fundCoverage = fund?.both_covered != null && fund?.universe_size != null
    ? `${fund.both_covered}/${fund.universe_size} (${fund.coverage_pct != null ? fund.coverage_pct : '?'}%)`
    : null;

  return (
    <div className="view">
      <SectionHead title="基礎維護與營運狀態" sub="系統環境與排程追蹤" />

      <Card style={{ marginBottom: 18 }}>
        <div className="card-title">CI/CD Pipeline (pytest 真實執行)</div>
        <div
          id="health-pytest-pulses"
          role="status"
          aria-label={`最近 pytest 狀態：${pt.label}`}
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
            {h?.pytest
              ? h.pytest.running
                ? (h.pytest.detail ?? 'pytest 執行中...')
                : h.pytest.ok
                  ? `最近執行：${h.pytest.last_run}`
                  : `${h.pytest.failed} 失敗 / ${h.pytest.passed} 通過 (${h.pytest.last_run}) — ${h.pytest.detail ?? ''}`
              : '載入中...'}
          </span>
        </div>
      </Card>

      <Card>
        <div className="card-title">資料來源與管線狀態 (Data Freshness)</div>
        <div className="fresh-row">
          <span className="tbl">price_cache 最新</span>
          <span className="date">{h?.price_cache_time ?? '載入中...'}</span>
        </div>
        <div className="fresh-row">
          <span className="tbl">price_cache 檔數</span>
          <span
            className={`date ${
              (h?.price_cache_count ?? 0) > 1000 ? 'ok' : 'warn'
            }`}
          >
            {h?.price_cache_count ? `${h.price_cache_count} 檔` : '載入中...'}
          </span>
        </div>
        <div className="fresh-row">
          <span className="tbl">ML 模型狀態</span>
          <span className={`date ${h?.ml_model_status === 'Loaded' ? 'ok' : 'warn'}`}>
            {h?.ml_model_status ?? '載入中...'}
          </span>
        </div>
        <div className="fresh-row">
          <span className="tbl">DB 連線</span>
          <span className={`date ${h?.db_status === 'connected' ? 'ok' : 'crit'}`}>
            {h?.db_status ?? '載入中...'}
          </span>
        </div>
        <div className="fresh-row" style={{ marginTop: 12 }}>
          <span className="tbl">資料健康</span>
          <span id="health-data-overall" className="date" style={{ color: toneColor(overallTone), fontWeight: 600 }}>
            {h ? statusLabel(overallStatus) : '載入中...'}
          </span>
        </div>
        {overallReason && (
          <div id="health-data-overall-reason" className="kpi-note" style={{ fontFamily: 'var(--mono)', lineHeight: 1.6 }}>
            {overallReason}
          </div>
        )}
        <div className="fresh-row">
          <span className="tbl">每日資料鏈</span>
          <span id="health-data-chain-status" className="date" style={{ color: toneColor(toneFor(chainStatus)), fontWeight: 600 }}>
            {h ? statusLabel(chainStatus) : '載入中...'}
          </span>
        </div>
        {chainReason && (
          <div id="health-data-chain-reason" className="kpi-note" style={{ fontFamily: 'var(--mono)', lineHeight: 1.6 }}>
            {chainReason}
          </div>
        )}
        <div className="fresh-row">
          <span className="tbl">基本面覆蓋</span>
          <span id="health-data-fundamentals-status" className="date" style={{ color: toneColor(toneFor(fundStatus)), fontWeight: 600 }}>
            {h ? statusLabel(fundStatus) : '載入中...'}
          </span>
        </div>
        {(fundCoverage || fundReason) && (
          <div id="health-data-fundamentals-reason" className="kpi-note" style={{ fontFamily: 'var(--mono)', lineHeight: 1.6 }}>
            {fundCoverage && <div>{`覆蓋 ${fundCoverage}`}</div>}
            {fundReason && <div>{fundReason}</div>}
          </div>
        )}
        <div className="fresh-row" style={{ marginTop: 12 }}>
          <span className="tbl" style={{ color: 'var(--text-mid)' }}>管線最後執行</span>
          <span className="date" style={{ color: 'var(--text-mid)' }}>{h?.pipeline_last_run ?? '載入中...'}</span>
        </div>
        <div className="fresh-row">
          <span className="tbl">管線狀態</span>
          <span
            className={`date ${
              h?.pipeline_status === 'completed'
                ? 'ok'
                : h?.pipeline_status === 'partial'
                  ? 'warn'
                  : ''
            }`}
          >
            {h?.pipeline_status ?? '載入中...'}
          </span>
        </div>
        <div className="fresh-row">
          <span className="tbl">執行當日大盤</span>
          <span
            className={`date ${
              h?.pipeline_regime === 'bull'
                ? 'ok'
                : h?.pipeline_regime === 'bear'
                  ? 'crit'
                  : 'warn'
            }`}
          >
            {h?.pipeline_regime ?? '載入中...'}
          </span>
        </div>
        <div className="fresh-row">
          <span className="tbl">選股宇宙大小</span>
          <span className="date">
            {h?.pipeline_universe_size != null ? `${h.pipeline_universe_size} 檔` : '0 檔'}
          </span>
        </div>
        <div className="fresh-row">
          <span className="tbl">發出訊號數</span>
          <span
            className={`date ${
              (h?.pipeline_signal_count ?? 0) > 0 ? 'ok' : ''
            }`}
          >
            {h?.pipeline_signal_count != null ? `${h.pipeline_signal_count} 檔` : '0 檔'}
          </span>
        </div>
      </Card>
    </div>
  );
}
