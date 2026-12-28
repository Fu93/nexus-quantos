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
import { useLocale } from '../i18n/useLocale';
import type {
  ExecutionRecord,
  ExecStatsData,
  FactorExposureRow,
  FactorsData,
  HealthData,
  OverviewData,
  RealtimeMarketData,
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
  sliceErrors: Partial<Record<LazySliceKey, boolean>>;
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
  sliceErrors: {},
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

export type LazySliceKey = 'walkforward' | 'factorExposure' | 'execStats' | 'schedules';

interface DataContextValue {
  data: DataState;
  refresh: () => Promise<RefreshResult>;
  ensureSlice: (key: LazySliceKey, force?: boolean) => void;
}

const DataContext = createContext<DataContextValue>({
  data: EMPTY,
  refresh: async () => ({ succeededCount: 0, failedEndpoints: [] }),
  ensureSlice: () => undefined,
});

const POLL_MS = 60_000;
const VISIBILITY_COOLDOWN_MS = 15_000;
const SSE_DEBOUNCE_MS = 3_000;
const SLICE_TTL_MS = 60_000;

export function DataProvider({ children }: { children: ReactNode }) {
  const [data, setData] = useState<DataState>(EMPTY);
  const mounted = useRef(true);
  const inFlightRef = useRef<Promise<RefreshResult> | null>(null);
  const lastFetchAtRef = useRef(0);
  const sseTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const sliceFetchedAtRef = useRef<Partial<Record<LazySliceKey, number>>>({});
  const sliceInFlightRef = useRef<Partial<Record<LazySliceKey, boolean>>>({});

  // 分層懶載入：高成本研究/排程端點（150s WFO、PowerShell schedules、factor_exposure、exec_stats）
  // 僅在進入對應分頁時按需抓取，避免首頁冷啟動 14 併發風暴。
  const ensureSlice = useCallback((key: LazySliceKey, force = false) => {
    const now = Date.now();
    if (sliceInFlightRef.current[key]) return;
    const lastTs = sliceFetchedAtRef.current[key] ?? 0;
    if (!force && now - lastTs < SLICE_TTL_MS) return;

    sliceInFlightRef.current[key] = true;
    setData((prev) => prev.sliceErrors[key]
      ? { ...prev, sliceErrors: { ...prev.sliceErrors, [key]: false } }
      : prev);
    const loader =
      key === 'walkforward'
        ? api.walkforward()
        : key === 'factorExposure'
          ? api.factorExposure()
          : key === 'execStats'
            ? api.execStats()
            : api.schedules();

    Promise.resolve(loader)
      .then((res) => {
        if (!mounted.current) return;
        if (res == null) throw new Error("Slice unavailable");
        sliceFetchedAtRef.current[key] = Date.now();
        setData((prev) => ({ ...prev, [key]: res, sliceErrors: { ...prev.sliceErrors, [key]: false } }));
      })
      .catch(() => {
        if (mounted.current) {
          setData((prev) => ({ ...prev, sliceErrors: { ...prev.sliceErrors, [key]: true } }));
        }
      })
      .finally(() => {
        sliceInFlightRef.current[key] = false;
      });
  }, []);

  const fetchAll = useCallback(async (): Promise<RefreshResult> => {
    if (inFlightRef.current) return inFlightRef.current;

    const job = (async (): Promise<RefreshResult> => {
      const results = await Promise.allSettled([
        api.overview(),
        api.signals(),
        api.health(),
        api.performance(),
        api.execution(),
        api.pipelineRuns(),
        api.factors(),
        api.strategyHealth(),
      ]);
      if (!mounted.current) return { succeededCount: 0, failedEndpoints: [] };

      const val = <T,>(idx: number, fallback: T): T => {
        const r = results[idx];
        return r && r.status === 'fulfilled' ? (r.value as T) : fallback;
      };

      const overview = val(0, null);
      const sig = val<Awaited<ReturnType<typeof api.signals>>>(1, { data: null, meta: null });
      const scanSkipped = sig.meta?.scan_skipped === true;
      const health = val(2, null);
      const perf = val(3, null);
      const exec = val(4, null);
      const pipelineRuns = val(5, null);
      const factors = val(6, null);
      const stratHealth = val(7, null);

      const failedEndpoints: string[] = [];
      if (!overview) failedEndpoints.push('overview');
      if (!sig.data && (!scanSkipped || sig.meta?.scan_failed)) failedEndpoints.push('signals');
      if (!health) failedEndpoints.push('health');
      if (!perf) failedEndpoints.push('performance');
      if (!exec) failedEndpoints.push('execution');
      if (!pipelineRuns) failedEndpoints.push('pipeline_runs');
      if (!factors) failedEndpoints.push('factors');
      if (!stratHealth) failedEndpoints.push('strategy_health');
      const succeededCount = 8 - failedEndpoints.length;
      lastFetchAtRef.current = Date.now();

      setData((prev) => ({
        ...prev,
        overview: overview ?? prev.overview,
        signals: scanSkipped ? null : sig.data ?? prev.signals,
        signalsMeta: sig.meta,
        health: health ?? prev.health,
        performance: perf ?? prev.performance,
        execution: exec ?? prev.execution,
        pipelineRuns: pipelineRuns ?? prev.pipelineRuns,
        factors: factors ?? prev.factors,
        stratHealth: stratHealth ?? prev.stratHealth,
        failedEndpoints,
        succeededCount,
        lastUpdated: succeededCount > 0 ? new Date() : prev.lastUpdated,
      }));
      return { succeededCount, failedEndpoints };
    })().finally(() => {
      inFlightRef.current = null;
    });

    inFlightRef.current = job;
    return job;
  }, []);

  useEffect(() => {
    mounted.current = true;
    fetchAll();

    // 1. 接入後端 SSE 即時事件廣播 (/api/stream/events)，含 3 秒防抖避免事件風暴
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
      if (sseTimerRef.current) clearTimeout(sseTimerRef.current);
      sseTimerRef.current = setTimeout(() => {
        if (mounted.current) fetchAll();
      }, SSE_DEBOUNCE_MS);
    };

    try {
      es = new EventSource(withStreamAuth('/api/stream/events'));
      es.onmessage = (event) => {
        try {
          const payload = JSON.parse(event.data);
          if (sseEventTypes.includes(payload.type)) {
            handleSseUpdate();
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

    // 3. 分頁重新可見時刷新（含 15 秒冷卻，避免切換分頁頻繁重打 API）
    const onVisible = () => {
      if (!document.hidden && Date.now() - lastFetchAtRef.current >= VISIBILITY_COOLDOWN_MS) {
        fetchAll();
      }
    };
    document.addEventListener('visibilitychange', onVisible);

    return () => {
      mounted.current = false;
      if (sseTimerRef.current) clearTimeout(sseTimerRef.current);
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

  const value = useMemo(() => ({ data, refresh: fetchAll, ensureSlice }), [data, fetchAll, ensureSlice]);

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
  const { isEn } = useLocale();
  return useMemo(() => {
    const tr = (zh: string, en: string) => (isEn ? en : zh);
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
          ? tr(`健康檢查未取得（${data.failedEndpoints.length} 個 API 失敗）`, `Health unavailable (${data.failedEndpoints.length} API failed)`)
          : tr('健康檢查尚未回報', 'Health check pending'),
      );
      return { problems, ok: false, unknown: true, circuitBreakerTriggered, demoMode };
    }
    if (h.db_status !== 'connected') problems.push(tr(`DB 連線異常 (${h.db_status})`, `DB error (${h.db_status})`));
    if (h.ml_model_status !== 'Loaded') problems.push(tr('選用的 ML 模型未載入', 'Optional ML model unavailable'));
    const dh = h.data_health;
    if (!dh) {
      problems.push(tr('資料健康未回報（data_health 缺失）', 'Data health unreported (missing data_health)'));
    } else {
      if (dh.stale) problems.push(tr('資料健康：報告已過期', 'Data health: stale report'));
      if (
        dh.status !== 'ok'
        || dh.daily_chain?.status !== 'ok'
        || dh.fundamentals?.status !== 'ok'
      ) {
        const reasons = dh.reasons?.length
          ? dh.reasons
          : [tr('資料健康狀態非正常', 'Data health degraded')];
        for (const reason of reasons) {
          if (reason === 'daily_chain:REPORT_MISSING') {
            problems.push(tr('尚無每日資料檢查報告', 'Daily data report missing'));
          } else if (reason.startsWith('fundamentals:FILING_COVERAGE:') && dh.fundamentals?.universe_size) {
            const counts = `${dh.fundamentals.both_covered}/${dh.fundamentals.universe_size}`;
            problems.push(tr(`當期 ROE 與季度財務分數齊備 ${counts}`, `Current ROE and quarterly score available for ${counts} equities`));
          } else if (reason === 'fundamentals:REPORT_MISSING') {
            problems.push(tr('尚無基本面覆蓋報告', 'Fundamentals report missing'));
          } else {
            problems.push(`${tr('資料健康', 'Data health')} · ${reason}`);
          }
        }
      }
    }
    if (h.pytest && !h.pytest.running && h.pytest.ok === false) {
      const msg =
        (h.pytest.failed ?? 0) > 0
          ? tr(`pytest ${h.pytest.failed} 失敗`, `pytest ${h.pytest.failed} failed`)
          : tr(
              `pytest 執行錯誤: ${h.pytest.detail?.split(':')[0] ?? '不明原因'}`,
              `pytest error: ${h.pytest.detail?.split(':')[0] ?? 'unknown'}`,
            );
      problems.push(msg);
    }
    if (data.failedEndpoints.length > 0) {
      problems.push(`${tr('API 未取得', 'Failed APIs')}: ${data.failedEndpoints.join(', ')}`);
    }
    return { problems, ok: problems.length === 0, unknown: false, circuitBreakerTriggered, demoMode };
  }, [data.health, data.factors, data.failedEndpoints, isEn]);
}

/** Undefined while the first request is pending, null after a failed request. */
export function useRealtimeMarket(enabled = true) {
  const [value, setValue] = useState<RealtimeMarketData | null>();
  useEffect(() => {
    setValue(undefined);
    if (!enabled) return;
    let mounted = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      const next = await api.realtimeMarket().catch(() => null);
      if (!mounted) return;
      setValue(next);
      timer = setTimeout(poll, 60_000);
    };
    void poll();
    return () => {
      mounted = false;
      clearTimeout(timer);
    };
  }, [enabled]);
  return { data: enabled ? value : undefined };
}
