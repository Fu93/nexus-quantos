// ============================================================
// 全域資料層 — 取代原單體 fetchData()
// 掛載時平行抓取全部端點（Promise.allSettled 語意，單端點失敗不阻塞），
// 每 60 秒輪詢一次；各 View 以 hook 訂閱所需切片。
// ============================================================
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { api, withStreamAuth } from '../api/client';
import type {
  ExecutionRecord,
  ExecStatsData,
  FactorExposureRow,
  FactorsData,
  HealthData,
  OverviewData,
  PerformanceData,
  PipelineRun,
  ScheduleItem,
  Signal,
  SignalsMeta,
  StratHealthData,
  WalkforwardData,
} from '../api/types';

export interface DataState {
  overview: OverviewData | null;
  schedules: ScheduleItem[] | null;
  signals: Signal[] | null;
  signalsMeta: SignalsMeta | null;
  health: HealthData | null;
  performance: PerformanceData | null;
  execution: ExecutionRecord[] | null;
  execStats: ExecStatsData | null;
  pipelineRuns: PipelineRun[] | null;
  walkforward: WalkforwardData | null;
  factors: FactorsData | null;
  stratHealth: StratHealthData | null;
  factorExposure: FactorExposureRow[] | null;
  /** 最近一次抓取未取得資料的端點（null / 非 2xx / schema 不符） */
  failedEndpoints: string[];
  /** 最近一次抓取成功取得資料的端點數 */
  succeededCount: number;
  /** 最後一次「真的取得資料」的時間；全數失敗時不會推進 */
  lastUpdated: Date | null;
}

const EMPTY: DataState = {
  overview: null,
  schedules: null,
  signals: null,
  signalsMeta: null,
  health: null,
  performance: null,
  execution: null,
  execStats: null,
  pipelineRuns: null,
  walkforward: null,
  factors: null,
  stratHealth: null,
  factorExposure: null,
  failedEndpoints: [],
  succeededCount: 0,
  lastUpdated: null,
};

export interface RefreshResult {
  succeededCount: number;
  failedEndpoints: string[];
}

interface DataContextValue {
  data: DataState;
  refresh: () => Promise<RefreshResult>;
}

const DataContext = createContext<DataContextValue>({
  data: EMPTY,
  refresh: async () => ({ succeededCount: 0, failedEndpoints: [] }),
});

const POLL_MS = 60_000;

export function DataProvider({ children }: { children: ReactNode }) {
  const [data, setData] = useState<DataState>(EMPTY);
  const mounted = useRef(true);

  const fetchAll = useCallback(async (): Promise<RefreshResult> => {
    const results = await Promise.allSettled([
      api.overview(),
      api.signals(),
      api.health(),
      api.performance(),
      api.execution(),
      api.execStats(),
      api.pipelineRuns(),
      api.walkforward(),
      api.factors(),
      api.strategyHealth(),
      api.factorExposure(),
      api.schedules(),
    ]);
    if (!mounted.current) return { succeededCount: 0, failedEndpoints: [] };

    const val = <T,>(idx: number, fallback: T): T => {
      const r = results[idx];
      return r && r.status === 'fulfilled' ? (r.value as T) : fallback;
    };

    const overview = val(0, null);
    const sig = val(1, { data: null, meta: null });
    const health = val(2, null);
    const perf = val(3, null);
    const exec = val(4, null);
    const execStats = val(5, null);
    const pipelineRuns = val(6, null);
    const wf = val(7, null);
    const factors = val(8, null);
    const stratHealth = val(9, null);
    const factorExposure = val(10, null);
    const schedules = val(11, null);

    // 健康狀態與時間戳只能由「這次真的拿到資料」的端點推導。
    // 全部失敗（例如後端 12 個 API 全 404）時，lastUpdated 不得推進。
    const failedEndpoints: string[] = [];
    if (!overview) failedEndpoints.push('overview');
    if (!sig?.data) failedEndpoints.push('signals');
    if (!health) failedEndpoints.push('health');
    if (!perf) failedEndpoints.push('performance');
    if (!exec) failedEndpoints.push('execution');
    if (!execStats) failedEndpoints.push('exec_stats');
    if (!pipelineRuns) failedEndpoints.push('pipeline_runs');
    if (!wf) failedEndpoints.push('walkforward');
    if (!factors) failedEndpoints.push('factors');
    if (!stratHealth) failedEndpoints.push('strategy_health');
    if (!factorExposure) failedEndpoints.push('factor_exposure');
    const succeededCount = 11 - failedEndpoints.length;

    setData((prev) => ({
      overview: overview ?? prev.overview,
      schedules: schedules ?? prev.schedules,
      signals: sig?.data ?? prev.signals,
      signalsMeta: sig?.meta ?? prev.signalsMeta,
      health: health ?? prev.health,
      performance: perf ?? prev.performance,
      execution: exec ?? prev.execution,
      execStats: execStats ?? prev.execStats,
      pipelineRuns: pipelineRuns ?? prev.pipelineRuns,
      walkforward: wf ?? prev.walkforward,
      factors: factors ?? prev.factors,
      stratHealth: stratHealth ?? prev.stratHealth,
      factorExposure: factorExposure ?? prev.factorExposure,
      failedEndpoints,
      succeededCount,
      lastUpdated: succeededCount > 0 ? new Date() : prev.lastUpdated,
    }));
    return { succeededCount, failedEndpoints };
  }, []);

  useEffect(() => {
    mounted.current = true;
    fetchAll();

    // 1. 接入後端 SSE 即時事件廣播 (/api/stream/events)
    let es: EventSource | null = null;
    const sseEventTypes = [
      'terminal_updated',
      'task_terminated',
      'task_started',
      'signal_updated',
      'pipeline_finished',
      'task_completed',
      'order_filled',
    ];
    const handleSseUpdate = () => {
      fetchAll();
    };

    try {
      es = new EventSource(withStreamAuth('/api/stream/events'));
      es.onmessage = (event) => {
        try {
          const payload = JSON.parse(event.data);
          if (sseEventTypes.includes(payload.type)) {
            fetchAll();
          }
        } catch {
          // 非 JSON 事件維持心跳
        }
      };
      for (const ev of sseEventTypes) {
        es.addEventListener(ev, handleSseUpdate);
      }
    } catch {
      // EventSource 不支援或連線失敗時安全降級
    }

    // 2. 定時輪詢兜底 (60 秒)
    const timer = setInterval(() => {
      if (!document.hidden) fetchAll();
    }, POLL_MS);

    // 3. 分頁重新可見時立即刷新
    const onVisible = () => {
      if (!document.hidden) fetchAll();
    };
    document.addEventListener('visibilitychange', onVisible);

    return () => {
      mounted.current = false;
      if (es) {
        for (const ev of sseEventTypes) {
          es.removeEventListener(ev, handleSseUpdate);
        }
        es.close();
      }
      clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [fetchAll]);

  const value = useMemo(() => ({ data, refresh: fetchAll }), [data, fetchAll]);

  return <DataContext.Provider value={value}>{children}</DataContext.Provider>;
}

export function useData(): DataContextValue {
  return useContext(DataContext);
}

/**
 * 信任橫幅：由「這次是否真的取得 health」+ health 內容 + decay_monitor 推導。
 * 沒拿到健康資料（含 health 端點失敗）一律視為 unknown，不得預設正常。
 * 回傳 { problems, ok, unknown }。
 */
export function useTrustState(): {
  problems: string[];
  ok: boolean;
  unknown: boolean;
  circuitBreakerTriggered: boolean;
  demoMode: { isDemo: boolean; asOfDate: string | null };
} {
  const { data } = useData();
  return useMemo(() => {
    const problems: string[] = [];
    const h = data.health;
    const dm = data.factors?.decay_monitor;
    const circuitBreakerTriggered = dm?.is_triggered === true;
    const sm = h?.data_health?.snapshot_mode;
    const demoMode = {
      isDemo: sm?.is_demo === true,
      asOfDate: sm?.as_of_date ?? null,
    };
    const healthUnavailable = !h || data.failedEndpoints.includes('health');
    if (healthUnavailable) {
      problems.push(
        data.failedEndpoints.length > 0
          ? `健康檢查未取得（${data.failedEndpoints.length} 個 API 失敗）`
          : '健康檢查尚未回報',
      );
      return { problems, ok: false, unknown: true, circuitBreakerTriggered, demoMode };
    }
    if (h.db_status !== 'connected') problems.push(`DB 連線異常 (${h.db_status})`);
    if (h && h.ml_model_status !== 'Loaded') problems.push('ML 模型未載入');
    const dh = h.data_health;
    if (!dh) {
      // Older backend or a stripped response: never treat this as healthy.
      problems.push('資料健康未回報（data_health 缺失）');
    } else {
      if (dh.stale) problems.push('資料健康：報告已過期');
      if (
        dh.status !== 'ok'
        || dh.daily_chain?.status !== 'ok'
        || dh.fundamentals?.status !== 'ok'
      ) {
        const reasons = dh.reasons?.length
          ? dh.reasons
          : ['資料健康狀態非正常']; // status is not ok; never render a green fallback
        for (const reason of reasons) problems.push(`資料健康：${reason}`);
      }
    }
    if (h.pytest && !h.pytest.running && !h.pytest.ok) {
      const msg =
        (h.pytest.failed ?? 0) > 0
          ? `pytest ${h.pytest.failed} 失敗`
          : `pytest 執行錯誤: ${h.pytest.detail?.split(':')[0] ?? '不明原因'}`;
      problems.push(msg);
    }
    if (data.failedEndpoints.length > 0) {
      problems.push(`API 未取得: ${data.failedEndpoints.join(', ')}`);
    }
    return { problems, ok: problems.length === 0, unknown: false, circuitBreakerTriggered, demoMode };
  }, [data.health, data.factors, data.failedEndpoints]);
}

/** 即時大盤輪詢（60 秒），回傳 { data, loading } */
export function useRealtimeMarket(): { data: RealtimeMarketValue | null } {
  const [value, setValue] = useState<RealtimeMarketValue | null>(null);
  useEffect(() => {
    let mounted = true;
    const poll = async () => {
      const d = await api.realtimeMarket();
      if (mounted && d) setValue({ index: d.index, changePct: d.change_pct, volumeBillion: d.volume_100m });
    };
    poll();
    const timer = setInterval(poll, 60_000);
    return () => {
      mounted = false;
      clearInterval(timer);
    };
  }, []);
  return { data: value };
}

export interface RealtimeMarketValue {
  index: number;
  changePct: number;
  volumeBillion: number;
}
