import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type * as echarts from 'echarts';
import { useData } from '../store/DataProvider';
import { api } from '../api/client';
import { Card, Kpi, SectionHead } from '../components/primitives';
import EChart from '../components/EChart';
import type {
  CryptoSignalsResponse,
  ExecutionRecord,
  UnifiedPortfolioResponse,
} from '../api/types';
import EmptyState from '../components/EmptyState';

function ExecutionRow({ t, onOpenChart }: { t: ExecutionRecord; onOpenChart: (code: string) => void }) {
  const colorClass =
    t.slip_type === 'gain'
      ? 'var(--gain)'
      : t.slip_type === 'crit'
        ? 'var(--crit)'
        : t.slip_type === 'pending'
          ? 'var(--warn)'
          : t.slip_type === 'neutral'
            ? 'var(--text-mid)'
            : 'var(--loss)';
  const isLong = t.direction !== -1;
  const dirLabel = isLong ? '多' : '空';
  const periodLabel =
    t.period === 'long' ? '長線' : t.period === 'mid' ? '中線' : t.period === 'short' ? '短線' : '';
  return (
    <tr>
      <td className="ticker">
        <span style={{ marginRight: 8 }}>{t.stock_id}</span>
        <button
          type="button"
          className="btn-secondary"
          style={{ padding: '1px 6px', fontSize: 11 }}
          onClick={() => onOpenChart(t.stock_id.trim().split(/\s+/)[0])}
        >
          2K 圖
        </button>
      </td>
      <td>
        <span className={`badge ${isLong ? 'long' : 'short'}`}>
          {dirLabel}
          {periodLabel ? `·${periodLabel}` : ''}
        </span>
      </td>
      <td className="mono">{t.date}</td>
      <td className="mono price">{t.price != null ? t.price : '—'}</td>
      <td className="mono price">{t.exec_price != null ? t.exec_price : '—'}</td>
      <td className="mono" style={{ color: colorClass }}>
        {t.slip_pct}
      </td>
      <td className="section-sub">{t.reason}</td>
    </tr>
  );
}

export default function Execution() {
  const { data } = useData();
  const navigate = useNavigate();
  const [records, setRecords] = useState<ExecutionRecord[] | null>(null);
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [countText, setCountText] = useState('');
  const [unified, setUnified] = useState<UnifiedPortfolioResponse | null>(null);
  const [cryptoSig, setCryptoSig] = useState<CryptoSignalsResponse | null>(null);
  const [crossLoading, setCrossLoading] = useState(true);

  const loadCrossAsset = useCallback(async () => {
    setCrossLoading(true);
    const [uRes, cRes] = await Promise.all([
      api.unifiedPortfolio(),
      api.cryptoSignals(),
    ]);
    setUnified(uRes);
    setCryptoSig(cRes);
    setCrossLoading(false);
  }, []);

  useEffect(() => {
    void loadCrossAsset();
  }, [loadCrossAsset]);

  const donutOption = useMemo<echarts.EChartsOption>(() => {
    const allocs = unified?.status === 'success' ? (unified.allocations ?? []) : [];
    return {
      backgroundColor: 'transparent',
      tooltip: { trigger: 'item', formatter: '{b}: {c}%' },
      legend: { show: false },
      series: [
        {
          type: 'pie',
          radius: ['48%', '78%'],
          avoidLabelOverlap: true,
          itemStyle: { borderRadius: 5, borderWidth: 2 },
          label: { show: false },
          data: allocs.map((a) => ({ name: a.name, value: a.weight_pct ?? 0 })),
        },
      ],
    };
  }, [unified]);

  // 使用區域 state 或 provider data
  const exec = records ?? data.execution;

  const loadFiltered = useCallback(async () => {
    const result = await api.execution(startDate || undefined, endDate || undefined);
    setRecords(result);
    const n = result?.length ?? 0;
    const rangeText =
      startDate && endDate
        ? `${startDate} ~ ${endDate}`
        : startDate
          ? `${startDate} 起`
          : endDate
            ? `截至 ${endDate}`
            : '全部';
    setCountText(`顯示 ${n} 筆（${rangeText}）`);
  }, [startDate, endDate]);

  const handleClear = useCallback(() => {
    setStartDate('');
    setEndDate('');
    setRecords(null);
    setCountText('');
  }, []);

  // 初始顯示全部筆數
  const totalCount =
    countText ||
    (data.execution ? `顯示 ${data.execution.length} 筆（全部）` : '');

  return (
    <div className="view">
      <SectionHead
        title="實單執行追蹤"
        sub="Paper Trade 模擬下單：訊號隔日 T+1 進場，自動記錄策略進出場與損益"
      />

      <div className="card exec-filter-row">
        <span style={{ fontSize: 13, color: 'var(--text-mid)' }}>日期篩選（含兩端）：</span>
        <label>
          從
          <input
            type="date"
            value={startDate}
            onChange={(e) => setStartDate(e.target.value)}
          />
        </label>
        <label>
          到
          <input
            type="date"
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
          />
        </label>
        <button className="btn-primary" style={{ padding: '6px 14px', fontSize: 12 }} onClick={loadFiltered}>
          套用
        </button>
        <button className="btn-secondary" style={{ padding: '6px 14px', fontSize: 12 }} onClick={handleClear}>
          清除
        </button>
        <span className="exec-filter-count">{totalCount}</span>
      </div>

      <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
        <table>
          <thead>
            <tr>
              <th>股號</th>
              <th>方向 / 週期</th>
              <th>進場日</th>
              <th>進場價</th>
              <th>出場價</th>
              <th>狀態 / 損益</th>
              <th>說明</th>
            </tr>
          </thead>
          <tbody>
            {exec && exec.length > 0 ? (
              exec.map((t, i) => (
                <ExecutionRow
                  key={`${t.stock_id}-${t.date}-${i}`}
                  t={t}
                  onOpenChart={(code) => navigate(`/charts?symbol=${encodeURIComponent(code)}`)}
                />
              ))
            ) : (
              <tr>
                <td colSpan={7}>
                  {exec ? (
                    <EmptyState
                      icon="[EMPTY]"
                      title="近期無交易紀錄"
                      description="paper_only 模式下無實際訂單，或管線尚未產生交易紀錄。"
                    />
                  ) : (
                    <div style={{ textAlign: 'center', color: 'var(--text-dim)', padding: '20px' }}>載入中...</div>
                  )}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <details className="exec-help">
        <summary>狀態說明</summary>
        <p>
          <span className="badge long">多·短線</span>＝多頭倉位；
          <span className="badge short">空·短線</span>＝放空倉位；
          <span className="exec-help-warn">待進場</span>
          ＝已達 T+1 但當日收盤價尚未寫入（等每日管線收盤後補價）；
          <span className="exec-help-muted">未出場</span>
          ＝已進場、尚未觸發停損/停利；
          <span className="exec-help-gain">正值 %</span>
          ＝已出場獲利；
          <span className="exec-help-loss">負值 %</span>
          ＝已出場虧損（模擬盈虧，空單損益已反轉計算）。
        </p>
      </details>

      {/* 跨資產 Black-Litterman 最佳配置 & 加密對沖訊號（整合原 VIP 跨資產模組，零外部 CDN） */}
      <div style={{ marginTop: 28 }}>
        <SectionHead
          title="跨資產 Black-Litterman 配置 & 加密對沖訊號"
          sub="台股多因子現貨與加密永續合約之貝葉斯最優權重邊界（Fail-Closed：未載入真實候選池前不顯示模擬權重）"
          right={
            <button
              type="button"
              className="btn-secondary"
              style={{ padding: '5px 12px', fontSize: 12 }}
              onClick={() => void loadCrossAsset()}
              disabled={crossLoading}
            >
              {crossLoading ? '更新中...' : '重新整理配置'}
            </button>
          }
        />

        {(() => {
          const isOk = unified?.status === 'success';
          const s = isOk ? unified?.summary : null;
          const allocs = isOk ? (unified?.allocations ?? []) : [];
          const sigs = cryptoSig?.signals ?? [];
          const sigUnavailable =
            !cryptoSig ||
            (cryptoSig.status != null && cryptoSig.status !== 'success') ||
            !!cryptoSig.error;
          const sigReason = cryptoSig?.reason || cryptoSig?.error || '端點無回應或資料不可用';

          return (
            <>
              <div className="grid grid-4" style={{ marginBottom: 18 }}>
                <Card title="跨資產投組夏普值 (Sharpe)">
                  <Kpi
                    value={crossLoading ? '...' : s?.sharpe_ratio != null ? String(s.sharpe_ratio) : 'N/A'}
                    note={`多元化比率：${s?.diversification_ratio != null ? `${s.diversification_ratio}x` : '--'}`}
                  />
                </Card>
                <Card title="台股 Alpha 權重 (TWSE)">
                  <Kpi
                    value={
                      crossLoading
                        ? '...'
                        : s?.tw_equity_allocation_pct != null
                          ? `${s.tw_equity_allocation_pct}%`
                          : '--'
                    }
                    note="多因子漏斗精選標的"
                  />
                </Card>
                <Card title="加密合約避險權重 (Crypto)">
                  <Kpi
                    value={
                      crossLoading
                        ? '...'
                        : s?.crypto_perp_allocation_pct != null
                          ? `${s.crypto_perp_allocation_pct}%`
                          : '--'
                    }
                    note="SMC 聰明錢結構對沖"
                  />
                </Card>
                <Card title="單日 95% CVaR 風控">
                  <Kpi
                    value={
                      crossLoading
                        ? '...'
                        : s?.cvar_95_daily_pct != null
                          ? `${s.cvar_95_daily_pct}%`
                          : '--'
                    }
                    note={isOk ? `已配置 ${allocs.length} 檔標的` : '候選池未就緒 (Fail-Closed)'}
                  />
                </Card>
              </div>

              <div className="grid grid-2" style={{ alignItems: 'start' }}>
                <Card style={{ padding: 0, overflow: 'hidden' }}>
                  <div className="card-title" style={{ padding: '16px 20px 12px', marginBottom: 0 }}>
                    Black-Litterman 動態配置權重表
                  </div>
                  <table>
                    <thead>
                      <tr>
                        <th>類別</th>
                        <th>標的</th>
                        <th>現價</th>
                        <th>量化評分</th>
                        <th>波動率</th>
                        <th>最佳權重</th>
                      </tr>
                    </thead>
                    <tbody>
                      {crossLoading ? (
                        <tr>
                          <td colSpan={6} style={{ textAlign: 'center', color: 'var(--text-dim)', padding: 20 }}>
                            載入 Black-Litterman 配置中...
                          </td>
                        </tr>
                      ) : isOk && allocs.length > 0 ? (
                        allocs.map((a, idx) => (
                          <tr key={`${a.asset_id}-${idx}`}>
                            <td>
                              <span className={`badge ${a.asset_class === 'TW_EQUITY' ? 'long' : 'short'}`}>
                                {a.asset_class === 'TW_EQUITY' ? '台股現貨' : '加密合約'}
                              </span>
                            </td>
                            <td className="ticker">
                              {a.name}{' '}
                              <span className="section-sub" style={{ fontWeight: 400 }}>
                                {a.asset_id}
                              </span>
                            </td>
                            <td className="mono price">
                              {a.close_price != null && a.close_price > 0
                                ? a.close_price.toLocaleString()
                                : '--'}
                            </td>
                            <td className="mono">{a.score != null ? a.score : '--'}</td>
                            <td className="mono">
                              {a.volatility_pct != null ? `${a.volatility_pct}%` : '--'}
                            </td>
                            <td className="mono" style={{ fontWeight: 700 }}>
                              {a.weight_pct != null ? `${a.weight_pct}%` : '--'}
                            </td>
                          </tr>
                        ))
                      ) : (
                        <tr>
                          <td colSpan={6} style={{ padding: 16 }}>
                            <EmptyState
                              icon="[FAIL-CLOSED]"
                              title="尚無有效跨資產候選池"
                              description={
                                unified?.message ||
                                '目前未取得真實跨資產候選池（DATA_UNAVAILABLE），不顯示模擬或等權重假配置。'
                              }
                            />
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </Card>

                <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                  {isOk && allocs.length > 0 && (
                    <Card title="投組權重分佈 (Weight Distribution)">
                      <EChart option={donutOption} height={220} />
                    </Card>
                  )}

                  <Card style={{ padding: 0, overflow: 'hidden' }}>
                    <div className="card-title" style={{ padding: '16px 20px 12px', marginBottom: 0 }}>
                      即時加密合約訊號 ({sigUnavailable ? '不可用' : `${sigs.length} 筆`})
                    </div>
                    <table>
                      <thead>
                        <tr>
                          <th>標的</th>
                          <th>方向</th>
                          <th>價格</th>
                          <th>停損 / 停利</th>
                          <th>資金費率</th>
                        </tr>
                      </thead>
                      <tbody>
                        {crossLoading ? (
                          <tr>
                            <td colSpan={5} style={{ textAlign: 'center', color: 'var(--text-dim)', padding: 16 }}>
                              載入加密即時訊號中...
                            </td>
                          </tr>
                        ) : sigUnavailable ? (
                          <tr>
                            <td colSpan={5} style={{ textAlign: 'center', color: 'var(--loss)', padding: 16, fontSize: 12 }}>
                              加密訊號讀取失敗 — {sigReason}（Fail-Closed，非「目前無訊號」）
                            </td>
                          </tr>
                        ) : sigs.length === 0 ? (
                          <tr>
                            <td colSpan={5} style={{ textAlign: 'center', color: 'var(--text-dim)', padding: 16, fontSize: 12 }}>
                              目前無觸發中之加密合約訊號
                            </td>
                          </tr>
                        ) : (
                          sigs.slice(0, 8).map((cs, i) => (
                            <tr key={`${cs.symbol}-${i}`}>
                              <td className="ticker">{cs.symbol}</td>
                              <td>
                                <span className={`badge ${cs.side === 'LONG' ? 'long' : 'short'}`}>
                                  {cs.side}
                                </span>
                              </td>
                              <td className="mono price">{cs.price != null ? cs.price : '--'}</td>
                              <td className="mono" style={{ fontSize: 11 }}>
                                {cs.sl != null ? cs.sl : '--'} / {cs.tp != null ? cs.tp : '--'}
                              </td>
                              <td className="mono">
                                {cs.funding != null ? `${(Number(cs.funding) * 100).toFixed(4)}%` : '--'}
                              </td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </Card>
                </div>
              </div>
            </>
          );
        })()}
      </div>
    </div>
  );
}