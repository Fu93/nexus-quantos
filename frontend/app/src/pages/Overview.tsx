import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useData, useRealtimeMarket, useTrustState } from '../store/DataProvider';
import { Card, SummaryLine } from '../components/primitives';
import CountUp from '../components/CountUp';

function TrustBanner() {
  const { problems, ok, unknown } = useTrustState();
  return (
    <div className={`trust-banner${ok && !unknown ? ' is-ok' : ''}`}>
      <span className="dot" style={{ background: unknown ? 'var(--warn)' : ok ? 'var(--ok)' : 'var(--bad)' }} />
      <span className="txt">
        {unknown ? (
          <b>系統狀態未知</b>
        ) : ok ? (
          <b>系統運作正常</b>
        ) : (
          <b>系統需注意</b>
        )}
        {' — '}
        {unknown
          ? problems.join('；') + '。'
          : ok
            ? '資料源、DB、ML 模型與測試皆正常。'
            : problems.join('；') + '。'}
      </span>
    </div>
  );
}

/** 數值變動時觸發微動畫的元件（對應原 flash-anim） */
function FlashText({ value, className }: { value: string; className?: string }) {
  const [flash, setFlash] = useState(false);
  const prev = useRef(value);
  useEffect(() => {
    if (prev.current !== value) {
      setFlash(true);
      const t = setTimeout(() => setFlash(false), 1000);
      prev.current = value;
      return () => clearTimeout(t);
    }
    return undefined;
  }, [value]);
  return (
    <span className={`${flash ? 'flash-anim' : ''}${className ? ` ${className}` : ''}`}>
      {value}
    </span>
  );
}

export default function Overview() {
  const { data } = useData();
  const rt = useRealtimeMarket();
  const navigate = useNavigate();

  const twseClose = rt?.data ? rt.data.index : data.overview?.twse_close;
  const twseChange = rt?.data ? rt.data.changePct : data.overview?.twse_change;
  const volumeBillion = rt?.data
    ? `量 ${rt.data.volumeBillion} 億`
    : data.overview
      ? `成交量 ${data.overview.volume_billion} 億`
      : '成交量 ... 億';

  const exposure = data.overview?.exposure ?? null;
  const signals = data.signals;
  // 2026-10-25: 未知信心（null）不得以 70 冒充真分數，也不得拉低平均。
  const knownConfs = (signals ?? []).
    map((s) => s.confidence_effective ?? s.confidence).
    filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
  const sumConf = knownConfs.length > 0
    ? knownConfs.reduce((acc, v) => acc + v, 0) / knownConfs.length
    : null;

  const dm = data.factors?.decay_monitor;
  const winRateStr =
    dm?.win_rate != null && !Number.isNaN(dm.win_rate)
      ? `${(dm.win_rate * 100).toFixed(1)}%`
      : '無損益資料';
  const sharpeStr = dm?.sharpe != null && !Number.isNaN(dm.sharpe)
    ? dm.sharpe.toFixed(2)
    : '無損益資料';
  const reasonStr = dm?.reason || '無評估資料';

  const loading = !data.overview;

  return (
    <div className="view">
      <TrustBanner />

      <div className="grid grid-3" style={{ marginBottom: 18 }}>
        <Card title="加權指數">
          <div className="kpi-row">
            <span className="kpi-num">
              {loading
                ? <span className="skel-kpi skeleton" style={{ display: 'inline-block', width: 140 }} />
                : <CountUp value={twseClose} decimals={2} />}
            </span>
            {loading ? (
              <span className="skel-line skeleton" style={{ display: 'inline-block', width: 60 }} />
            ) : (
              <FlashText
                value={
                  twseChange != null
                    ? `${twseChange >= 0 ? '+' : ''}${twseChange}%`
                    : '...'
                }
                className={`kpi-delta ${twseChange != null && twseChange >= 0 ? 'up' : 'down'}`}
              />
            )}
          </div>
          <div className="kpi-note">{volumeBillion}</div>
        </Card>

        <Card title="策略建議曝險水位">
          <div className="kpi-row">
            <span className="kpi-num">
              {loading
                ? <span className="skel-kpi skeleton" style={{ display: 'inline-block', width: 80 }} />
                : <>{exposure != null ? `${exposure}%` : '...%'}</>}
            </span>
          </div>
          <div className="exposure-bar" role="progressbar" aria-label="策略曝險水位" aria-valuemin={0} aria-valuemax={100} aria-valuenow={exposure ?? 0}>
            <div
              className={`exposure-fill${exposure != null && exposure >= 70 ? ' high' : exposure != null && exposure >= 40 ? ' mid' : ''}`}
              style={{ width: `${exposure != null ? exposure : 0}%` }}
            />
          </div>
          <div className="exposure-labels">
            <span>空頭 30%</span>
            <span>中性 70%</span>
            <span>多頭 100%</span>
          </div>
        </Card>

        <Card title="今日策略摘要">
          <SummaryLine k="選出" v={loading ? '' : (signals ? `${signals.length} 檔` : '... 檔')} />
          <SummaryLine
            k="平均信心"
            v={loading ? '' : signals == null ? '...' : sumConf != null ? sumConf.toFixed(1) : '未取得'}
          />
          <SummaryLine
            k="動態部位規模"
            v={
              data.stratHealth == null
                ? '載入中...'
                : data.stratHealth.has_closed_data
                  ? `${data.stratHealth.position_size_factor ?? 1}x (${data.stratHealth.drawdown_state || 'NORMAL'})`
                  : '待首筆平倉後評估'
            }
          />
        </Card>
      </div>

      <div className="grid grid-2-eq">
        <Card title="DrawdownGuard & 斷路器">
          <SummaryLine
            k="斷路器狀態"
            v={
              dm == null
                ? '載入中...'
                : dm.is_triggered === true
                  ? '[!] TRIGGERED'
                  : dm.is_triggered === false
                    ? '[OK] NORMAL'
                    : '未評估（資料不足）'
            }
            vClass={
              dm == null
                ? undefined
                : dm.is_triggered === true
                  ? 'var(--crit)'
                  : dm.is_triggered === false
                    ? 'var(--ok)'
                    : 'var(--text-mid)'
            }
          />
          <SummaryLine k="滾動勝率 (20T)" v={winRateStr} />
          <SummaryLine k="Sharpe 比率" v={sharpeStr} />
          <SummaryLine
            k="斷路器原因"
            v={reasonStr}
            vClass="var(--text-mid)"
          />
        </Card>

        <Card title="今日選股與強勢訊號速覽">
          {signals == null ? (
            <div style={{ fontSize: 12.5, color: 'var(--text-mid)', padding: '6px 0' }}>載入今日訊號中...</div>
          ) : signals.length > 0 ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {signals.slice(0, 5).map((s, idx) => {
                const code = s.stock_id.trim().split(/\s+/)[0];
                const c = s.confidence_effective ?? s.confidence;
                const dir = s.short === 1 ? '空' : s.short === 0 ? '多' : '--';
                return (
                  <div
                    key={`${s.stock_id}-${idx}`}
                    style={{
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      padding: '6px 8px',
                      borderRadius: 6,
                      background: 'var(--bg-raised)',
                      border: '1px solid var(--line)',
                      fontSize: 12.5,
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                      <strong className="mono">{s.stock_id}</strong>
                      <span className={`badge${s.short === 0 ? ' long' : ''}`}>{dir}</span>
                    </div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                      <span className="mono" style={{ color: 'var(--text-mid)' }}>
                        {s.signal_details?.close != null ? `$${s.signal_details.close.toLocaleString()}` : '--'}
                      </span>
                      <span className="mono" style={{ color: 'var(--gain)', fontWeight: 600 }}>
                        {c != null ? `${Math.round(c)} 分` : '--'}
                      </span>
                      <button
                        type="button"
                        className="btn-secondary"
                        style={{ padding: '2px 8px', fontSize: 11 }}
                        onClick={() => navigate(`/charts?symbol=${encodeURIComponent(code)}`)}
                      >
                        2K 圖
                      </button>
                    </div>
                  </div>
                );
              })}
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 4 }}>
                <button
                  type="button"
                  className="btn-secondary"
                  style={{ padding: '4px 10px', fontSize: 12 }}
                  onClick={() => navigate('/signals')}
                >
                  前往訊號中心
                </button>
                <button
                  type="button"
                  className="btn-primary"
                  style={{ padding: '4px 10px', fontSize: 12 }}
                  onClick={() => navigate('/charts')}
                >
                  開啟 2K 生圖工作坊
                </button>
              </div>
            </div>
          ) : (
            <div style={{ fontSize: 12.5, color: 'var(--text-mid)', padding: '6px 0' }}>
              今日掃描無符合進場門檻之標的。
            </div>
          )}
        </Card>
      </div>

      <div className="grid grid-2-eq" style={{ marginTop: 18 }}>
        <Card title="最近管線執行紀錄 (pipeline_runs)">
          {data.pipelineRuns && data.pipelineRuns.length > 0 ? (
            data.pipelineRuns.slice(0, 4).map((r, idx) => (
              <SummaryLine
                key={`${r.run_id ?? r.run_date ?? idx}`}
                k={`${r.run_date || '--'} (${r.regime || '--'})`}
                v={`${r.status} · 宇宙 ${r.universe_size} 檔 · 訊號 ${r.signal_count} 檔`}
              />
            ))
          ) : (
            <div style={{ fontSize: 12.5, color: 'var(--text-mid)', padding: '4px 0' }}>
              尚無管線執行紀錄，可於控制中心觸發每日資料鏈與選股管線。
            </div>
          )}
          <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 12 }}>
            <button
              type="button"
              className="btn-secondary"
              style={{ padding: '4px 10px', fontSize: 12 }}
              onClick={() => navigate('/command')}
            >
              開啟控制中心
            </button>
          </div>
        </Card>

        <Card title="系統資料健康與排程狀態">
          <SummaryLine
            k="官方資料鏈 (8 大領域)"
            v={
              data.health?.data_health?.daily_chain?.status === 'ok'
                ? '正常 (TWSE / TPEx / TAIFEX)'
                : data.health?.data_health?.daily_chain?.status ?? '載入中...'
            }
            vClass={data.health?.data_health?.daily_chain?.status === 'ok' ? 'var(--ok)' : 'var(--warn)'}
          />
          <SummaryLine
            k="基本面覆蓋 (ROE / F-Score)"
            v={
              data.health?.data_health?.fundamentals?.coverage_pct != null
                ? `${data.health.data_health.fundamentals.coverage_pct}% (${data.health.data_health.fundamentals.both_covered}/${data.health.data_health.fundamentals.universe_size})`
                : data.health?.data_health?.fundamentals?.status ?? '載入中...'
            }
            vClass={data.health?.data_health?.fundamentals?.status === 'ok' ? 'var(--ok)' : 'var(--warn)'}
          />
          <SummaryLine
            k="ML 模型引擎"
            v={data.health?.ml_model_status ?? '載入中...'}
            vClass={data.health?.ml_model_status === 'Loaded' ? 'var(--ok)' : 'var(--warn)'}
          />
          <SummaryLine
            k="作業系統排程"
            v={
              data.schedules == null
                ? '查詢中...'
                : data.schedules.length > 0
                  ? `${data.schedules.length} 項已註冊 (${data.schedules[0].next_run || data.schedules[0].state})`
                  : '手動模式 (未註冊 OS 排程)'
            }
          />
        </Card>
      </div>
    </div>
  );
}
