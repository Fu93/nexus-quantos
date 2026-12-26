import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type { EChartsOption, SeriesOption } from 'echarts';
import { useData, useRealtimeMarket, useTrustState } from '../store/DataProvider';
import { Card, SummaryLine } from '../components/primitives';
import CountUp from '../components/CountUp';
import EChart from '../components/EChart';
import { useTheme, getChartThemeColors } from '../theme/useTheme';
import { useLocale } from '../i18n/useLocale';

function TrustBanner() {
  const { problems, ok, unknown, circuitBreakerTriggered, demoMode } = useTrustState();
  const { t } = useLocale();
  // 凍結官方示範快照模式：以冷靜資訊列誠實呈現歷史壓測狀態，而非誤報實盤故障
  if (demoMode.isDemo && ok && !unknown) {
    return (
      <div
        className="trust-banner"
        style={{
          borderColor: 'rgba(56, 189, 248, 0.35)',
          background: 'rgba(56, 189, 248, 0.08)',
        }}
      >
        <span className="dot" style={{ background: '#38bdf8' }} />
        <span className="txt">
          <b>
            {t(
              `官方凍結示範快照（DEMO SNAPSHOT · AS OF ${demoMode.asOfDate || 'FROZEN'}）`,
              `FROZEN OFFICIAL DEMO SNAPSHOT (AS OF ${demoMode.asOfDate || 'FROZEN'})`,
            )}
          </b>
          {' — '}
          {t(
            circuitBreakerTriggered
              ? '真實 TWSE 歷史行情與引擎實算輸出；此區間含 TAIEX 空頭回撤壓測，DecayMonitor 與 0% 空頭曝險防線已真實觸發。'
              : '真實 TWSE 歷史行情與引擎實算輸出；執行 scripts/seed_demo_snapshot.py --clean 可切換回實盤冷啟動模式。',
            circuitBreakerTriggered
              ? 'Real historical TWSE bars & authentic engine outputs; includes Oct-Dec 2026 bear drawdown stress test with DecayMonitor & 0% bear exposure guardrails active.'
              : 'Real historical TWSE bars & authentic engine outputs; run scripts/seed_demo_snapshot.py --clean for live cold-start mode.',
          )}
        </span>
      </div>
    );
  }
  // 基礎設施正常且未觸發斷路器時不佔用首屏空間
  if (ok && !unknown && !circuitBreakerTriggered) return null;
  if (ok && !unknown && circuitBreakerTriggered) {
    return (
      <div className="trust-banner">
        <span className="dot" style={{ background: 'var(--warn)' }} />
        <span className="txt">
          <b>{t('策略衰減保護已啟動（DecayMonitor）', 'Strategy Decay Protection Active (DecayMonitor)')}</b>
          {' — '}
          {t(
            '系統與官方資料鏈運作正常，滾動 20T Sharpe / 勝率低於門檻，已觸發風控防線。',
            'Infrastructure & official data chain healthy; rolling 20-trade Sharpe/win-rate breached guardrail threshold.',
          )}
        </span>
      </div>
    );
  }
  return (
    <div className="trust-banner">
      <span className="dot" style={{ background: unknown ? 'var(--warn)' : 'var(--bad)' }} />
      <span className="txt">
        <b>{unknown ? t('系統狀態未知', 'System Status Unknown') : t('系統需注意', 'System Attention Required')}</b>
        {' — '}
        {problems.join('；')}。
      </span>
    </div>
  );
}

/** 數值變動時觸發微動畫的元件 */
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
  const { theme } = useTheme();
  const { t } = useLocale();
  const colors = useMemo(() => getChartThemeColors(theme), [theme]);

  const twseClose = rt?.data?.index != null ? rt.data.index : data.overview?.twse_close;
  const twseChange = rt?.data?.changePct != null ? rt.data.changePct : data.overview?.twse_change;
  const volumeBillion =
    rt?.data?.volumeBillion != null
      ? t(`成交量 ${rt.data.volumeBillion} 億`, `Vol ${rt.data.volumeBillion}00M TWD`)
      : data.overview?.volume_billion != null
        ? t(`成交量 ${data.overview.volume_billion} 億`, `Vol ${data.overview.volume_billion}00M TWD`)
        : t('成交量 ... 億', 'Vol ... TWD');

  const exposure = data.overview?.exposure ?? null;
  const signals = data.signals;
  const knownConfs = (signals ?? [])
    .map((s) => s.confidence_effective ?? s.confidence)
    .filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
  const sumConf =
    knownConfs.length > 0
      ? knownConfs.reduce((acc, v) => acc + v, 0) / knownConfs.length
      : null;

  const dm = data.factors?.decay_monitor;
  const winRateStr =
    dm?.win_rate != null && !Number.isNaN(dm.win_rate)
      ? `${(dm.win_rate * 100).toFixed(1)}%`
      : t('無損益資料', 'No PnL data');
  const sharpeStr =
    dm?.sharpe != null && !Number.isNaN(dm.sharpe)
      ? dm.sharpe.toFixed(2)
      : t('無損益資料', 'No PnL data');
  const reasonStr = dm?.reason || t('無評估資料', 'Not evaluated');

  const loading = !data.overview;
  const latestRun = data.pipelineRuns && data.pipelineRuns.length > 0 ? data.pipelineRuns[0] : null;

  // 真實 TAIEX vs 策略淨值迷你圖（直接復用 data.performance.equity_curve）
  const curve = data.performance?.equity_curve ?? [];
  const equityOpt = useMemo<EChartsOption | null>(() => {
    if (!curve || curve.length === 0) return null;
    const dates = curve.map((c) => c.date);
    const benchmarks = curve.map((c) => c.benchmark);
    const hasStrat = curve.some((c) => c.strategy !== null && c.strategy !== undefined);
    const strategies = hasStrat ? curve.map((c) => (c.strategy != null ? c.strategy : null)) : [];

    const bmName = t('TAIEX 累積報酬 (%)', 'TAIEX Cum. Return (%)');
    const stName = t('策略真實淨值', 'Strategy Realized NAV');
    const series: SeriesOption[] = [
      {
        name: bmName,
        type: 'line',
        data: benchmarks,
        smooth: true,
        symbol: 'none',
        itemStyle: { color: '#ef4444' },
        lineStyle: { color: '#ef4444', width: 1.6 },
        areaStyle: {
          color: {
            type: 'linear',
            x: 0,
            y: 0,
            x2: 0,
            y2: 1,
            colorStops: [
              { offset: 0, color: 'rgba(239, 68, 68, 0.16)' },
              { offset: 1, color: 'rgba(239, 68, 68, 0.0)' },
            ],
          },
        },
      },
    ];

    if (hasStrat) {
      series.push({
        name: stName,
        type: 'line',
        data: strategies,
        smooth: true,
        symbol: 'none',
        itemStyle: { color: '#f5a623' },
        lineStyle: { color: '#f5a623', width: 2.2 },
        areaStyle: {
          color: {
            type: 'linear',
            x: 0,
            y: 0,
            x2: 0,
            y2: 1,
            colorStops: [
              { offset: 0, color: 'rgba(245, 166, 35, 0.22)' },
              { offset: 1, color: 'rgba(245, 166, 35, 0.0)' },
            ],
          },
        },
      });
    }

    return {
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'cross' },
        backgroundColor: colors.tooltipBg,
        borderColor: colors.tooltipBorder,
        textStyle: { color: colors.tooltipText, fontSize: 12 },
        valueFormatter: (val: unknown) => (val != null ? Number(val).toFixed(2) : '--'),
      },
      legend: {
        data: hasStrat ? [bmName, stName] : [bmName],
        textStyle: { color: colors.legendText, fontSize: 11 },
        top: 0,
        right: 0,
      },
      grid: { left: 42, right: 24, top: 30, bottom: 24 },
      xAxis: {
        type: 'category',
        data: dates,
        boundaryGap: false,
        axisLabel: { color: colors.axisLabel, fontSize: 10 },
        axisLine: { lineStyle: { color: colors.splitLine } },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: colors.axisLabel, fontSize: 10 },
        splitLine: { lineStyle: { color: colors.splitLine, type: 'dashed' } },
      },
      series,
    };
  }, [curve, colors, t]);

  const sizeLabel =
    data.stratHealth == null
      ? t('載入中...', 'Loading...')
      : data.stratHealth.has_closed_data
        ? `${data.stratHealth.position_size_factor ?? 1}x`
        : t('待首筆平倉', 'Standby');
  const sizeState =
    data.stratHealth?.has_closed_data
      ? `DD: ${data.stratHealth.drawdown_state || 'NORMAL'}`
      : 'DD: STANDBY';

  return (
    <div className="view">
      <TrustBanner />

      {/* Row 1: 高密度單列量化指標帶（取代 3 塊空曠大卡片） */}
      <div className="desk-strip">
        <div className="desk-cell">
          <div className="desk-label">{t('TAIEX 加權指數', 'TAIEX BENCHMARK')}</div>
          <div className="desk-val-row">
            <span className="desk-val">
              {loading ? (
                <span className="skel-line skeleton" style={{ display: 'inline-block', width: 120 }} />
              ) : (
                <CountUp value={twseClose} decimals={2} />
              )}
            </span>
            {!loading && (
              <FlashText
                value={
                  twseChange != null
                    ? `${twseChange >= 0 ? '+' : ''}${twseChange}%`
                    : '--'
                }
                className={`kpi-delta ${twseChange != null && twseChange >= 0 ? 'up' : 'down'}`}
              />
            )}
          </div>
          <div className="desk-sub">{volumeBillion}</div>
        </div>

        <div className="desk-cell">
          <div className="desk-label">{t('策略建議曝險水位', 'RECOMMENDED EXPOSURE')}</div>
          <div className="desk-val-row">
            <span className="desk-val">{loading ? '--' : exposure != null ? `${exposure}%` : '--'}</span>
            <span className="desk-sub">{t('空 0% · 中 50% · 多 100%', 'Bear 0% · Neutral 50% · Bull 100%')}</span>
          </div>
          <div
            className="exposure-bar"
            style={{ margin: '4px 0 0', height: 6 }}
            role="progressbar"
            aria-label={t('策略曝險水位', 'Recommended Exposure Level')}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={exposure ?? 0}
          >
            <div
              className="exposure-fill"
              style={{ width: `${exposure != null ? exposure : 0}%` }}
            />
          </div>
        </div>

        <div className="desk-cell">
          <div className="desk-label">{t('今日掃描訊號', 'ACTIVE SIGNALS')}</div>
          <div className="desk-val-row">
            <span className="desk-val">
              {loading ? '--' : signals ? `${signals.length}` : '--'}
            </span>
            <span className="desk-sub">{t('檔通過門檻', 'passed gate')}</span>
          </div>
          <div className="desk-sub">
            {t('平均信心：', 'Avg Conf: ')}{loading ? '...' : sumConf != null ? `${sumConf.toFixed(1)} ${t('分', 'pts')}` : t('未取得', 'N/A')}
          </div>
        </div>

        <div className="desk-cell">
          <div className="desk-label">{t('動態部位與斷路器', 'DYNAMIC SIZING & GUARD')}</div>
          <div className="desk-val-row">
            <span
              className="desk-val"
              style={{
                color:
                  dm?.is_triggered === true
                    ? 'var(--crit)'
                    : dm?.is_triggered === false
                      ? 'var(--ok)'
                      : 'var(--text-bright)',
              }}
            >
              {sizeLabel}
            </span>
            <span className="desk-sub">{sizeState}</span>
          </div>
          <div
            className="desk-sub"
            style={{
              color:
                dm?.is_triggered === true
                  ? 'var(--crit)'
                  : dm?.is_triggered === false
                    ? 'var(--ok)'
                    : 'var(--text-mid)',
            }}
          >
            {dm == null
              ? t('衰減監控載入中...', 'Loading DecayMonitor...')
              : dm.is_triggered === true
                ? '[!] Decay: TRIGGERED'
                : dm.is_triggered === false
                  ? '[OK] Decay: NORMAL'
                  : t('DecayMonitor 未評估', 'Decay: UNEVALUATED')}
          </div>
        </div>
      </div>

      {/* Row 2: 淨值基準視覺核心 (左) + 今日訊號與最近交易動態 (右) */}
      <div className="grid grid-desk-main" style={{ marginBottom: 16, alignItems: 'stretch' }}>
        <Card title={t('TAIEX 基準 vs 策略真實淨值 (120D)', 'TAIEX Benchmark vs Realized Strategy NAV (120D)')} style={{ display: 'flex', flexDirection: 'column' }}>
          {equityOpt ? (
            <div style={{ flex: 1, minHeight: 260 }}>
              <EChart option={equityOpt} height={265} />
            </div>
          ) : (
            <div
              style={{
                height: 265,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                color: 'var(--text-dim)',
                fontSize: 12.5,
              }}
            >
              {t(
                '尚無回測淨值曲線資料（可於系統維運執行每日管線或匯入官方快照）',
                'No equity curve yet (run daily pipeline in System Ops or load official demo snapshot)',
              )}
            </div>
          )}
        </Card>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          <div className="table-card">
            <div className="card-title" style={{ padding: '14px 16px 10px', marginBottom: 0 }}>
              {t('今日強勢訊號速覽', 'Top Active Signals')}
            </div>
            {signals == null ? (
              <div style={{ fontSize: 12.5, color: 'var(--text-mid)', padding: '12px 16px' }}>
                {t('載入今日訊號中...', 'Loading signals...')}
              </div>
            ) : signals.length > 0 ? (
              <table className="compact-table">
                <thead>
                  <tr>
                    <th>{t('標的', 'Symbol')}</th>
                    <th>{t('方向', 'Side')}</th>
                    <th style={{ textAlign: 'right' }}>{t('收盤', 'Close')}</th>
                    <th style={{ textAlign: 'right' }}>{t('評分', 'Score')}</th>
                    <th style={{ textAlign: 'right' }}>{t('圖表', 'Chart')}</th>
                  </tr>
                </thead>
                <tbody>
                  {signals.slice(0, 5).map((s, idx) => {
                    const code = s.stock_id.trim().split(/\s+/)[0];
                    const c = s.confidence_effective ?? s.confidence;
                    const du = (s.direction || '').toUpperCase();
                    const isLong = du === 'LONG' || (!du && s.short === 1);
                    const isShort = du === 'SHORT' || (!du && s.short === -1);
                    const dir = isShort ? t('空', 'S') : isLong ? t('多', 'L') : '--';
                    return (
                      <tr key={`${s.stock_id}-${idx}`}>
                        <td className="ticker">{s.stock_id}</td>
                        <td>
                          <span className={`badge${isLong ? ' long' : isShort ? ' short' : ''}`}>
                            {dir}
                          </span>
                        </td>
                        <td className="mono price" style={{ textAlign: 'right' }}>
                          {s.signal_details?.close != null ? s.signal_details.close.toLocaleString() : '--'}
                        </td>
                        <td className="mono" style={{ color: 'var(--accent)', fontWeight: 700, textAlign: 'right' }}>
                          {c != null ? Math.round(c) : '--'}
                        </td>
                        <td style={{ textAlign: 'right' }}>
                          <button
                            type="button"
                            className="btn-secondary"
                            style={{ padding: '3px 9px', fontSize: 11, whiteSpace: 'nowrap' }}
                            onClick={() => navigate(`/charts?symbol=${encodeURIComponent(code)}`)}
                          >
                            {t('2K 圖', '2K')}
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            ) : (
              <div style={{ fontSize: 12.5, color: 'var(--text-mid)', padding: '14px 16px' }}>
                {t('今日掃描無符合進場門檻之標的。', 'No symbols passed today entry gate.')}
              </div>
            )}
          </div>

          <div className="table-card" style={{ flex: 1 }}>
            <div className="card-title" style={{ padding: '14px 16px 10px', marginBottom: 0 }}>
              {t('最近 T+1 實單動態', 'Recent T+1 Executions')}
            </div>
            {data.execution && data.execution.length > 0 ? (
              <table className="compact-table">
                <thead>
                  <tr>
                    <th>{t('標的', 'Symbol')}</th>
                    <th>{t('進場日', 'Entry')}</th>
                    <th style={{ textAlign: 'right' }}>{t('進 / 出場價', 'In / Out')}</th>
                    <th style={{ textAlign: 'right' }}>{t('損益', 'PnL')}</th>
                  </tr>
                </thead>
                <tbody>
                  {data.execution.slice(0, 4).map((rec, idx) => {
                    const colorClass =
                      rec.slip_type === 'gain'
                        ? 'var(--gain)'
                        : rec.slip_type === 'crit'
                          ? 'var(--crit)'
                          : rec.slip_type === 'pending'
                            ? 'var(--warn)'
                            : 'var(--loss)';
                    return (
                      <tr key={`${rec.stock_id}-${rec.date}-${idx}`}>
                        <td className="ticker">{rec.stock_id}</td>
                        <td className="mono" style={{ color: 'var(--text-mid)' }}>{rec.date}</td>
                        <td className="mono" style={{ textAlign: 'right' }}>
                          {rec.price != null ? rec.price : '--'} / {rec.exec_price != null ? rec.exec_price : '--'}
                        </td>
                        <td className="mono" style={{ color: colorClass, fontWeight: 600, textAlign: 'right' }}>
                          {rec.slip_pct === 'OPEN' ? t('未平倉', 'Open') : rec.slip_pct}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            ) : (
              <div style={{ fontSize: 12.5, color: 'var(--text-mid)', padding: '14px 16px' }}>
                {t('近期尚無 T+1 執行紀錄。', 'No recent T+1 executions.')}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Row 3: 對稱雙欄遙測 (風控明細 + 官方資料鏈與管線) */}
      <div className="grid grid-2-eq">
        <Card title={t('DecayMonitor 滾動風控遙測', 'DecayMonitor Rolling Risk Telemetry')}>
          <SummaryLine
            k={t('斷路器狀態', 'Circuit Breaker')}
            v={
              dm == null
                ? t('載入中...', 'Loading...')
                : dm.is_triggered === true
                  ? '[!] TRIGGERED'
                  : dm.is_triggered === false
                    ? '[OK] NORMAL'
                    : t('未評估（資料不足）', 'Unevaluated (insufficient samples)')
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
          <SummaryLine k={t('滾動勝率 (20T)', 'Rolling Win Rate (20T)')} v={winRateStr} />
          <SummaryLine k={t('滾動 Sharpe', 'Rolling Sharpe')} v={sharpeStr} />
          <SummaryLine k={t('風控觸發說明', 'Diagnostic Reason')} v={reasonStr} vClass="var(--text-mid)" />
        </Card>

        <Card title={t('官方資料鏈與管線遙測', 'Official Data Chain & Pipeline Telemetry')}>
          <SummaryLine
            k={t('最近管線執行', 'Latest Pipeline Run')}
            v={
              latestRun
                ? `${latestRun.run_date || '--'} (${latestRun.regime || '--'}) · ${latestRun.status} · ${latestRun.universe_size} ${t('檔', 'syms')}`
                : t('尚無管線執行紀錄', 'No pipeline runs recorded')
            }
          />
          <SummaryLine
            k={t('官方資料鏈 (8 域)', 'Official Data Chain (8 Domains)')}
            v={
              data.health?.data_health?.daily_chain?.status === 'ok'
                ? t('正常 (TWSE / TPEx / TAIFEX)', 'OK (TWSE / TPEx / TAIFEX)')
                : data.health?.data_health?.daily_chain?.status ?? t('載入中...', 'Loading...')
            }
            vClass={data.health?.data_health?.daily_chain?.status === 'ok' ? 'var(--ok)' : 'var(--warn)'}
          />
          <SummaryLine
            k={t('基本面覆蓋', 'Fundamentals Coverage')}
            v={
              data.health?.data_health?.fundamentals?.coverage_pct != null
                ? `${data.health.data_health.fundamentals.coverage_pct}% (${data.health.data_health.fundamentals.both_covered}/${data.health.data_health.fundamentals.universe_size})`
                : data.health?.data_health?.fundamentals?.status ?? t('載入中...', 'Loading...')
            }
            vClass={data.health?.data_health?.fundamentals?.status === 'ok' ? 'var(--ok)' : 'var(--warn)'}
          />
          <SummaryLine
            k={t('ML 引擎 / 排程', 'ML Engine / Schedules')}
            v={`${data.health?.ml_model_status ?? '...'} · ${
              data.schedules == null
                ? t('按需載入（系統維運）', 'On-demand (System Ops)')
                : data.schedules.length > 0
                  ? t(`${data.schedules.length} 項已註冊`, `${data.schedules.length} registered`)
                  : t('手動模式', 'Manual mode')
            }`}
            vClass={data.health?.ml_model_status === 'Loaded' ? 'var(--ok)' : 'var(--warn)'}
          />
        </Card>
      </div>
    </div>
  );
}
