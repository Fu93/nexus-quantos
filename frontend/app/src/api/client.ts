// ============================================================
// API 資料層 — fetchWithTimeout + 各端點函式
// 保留原始前端行為：逾時端點以 null 處理，不阻塞其他端點
// 型別安全：回應進 UI 前一律經 Zod schema 執行期驗證
// ============================================================
import type {
  ApiEnvelope,
  ChartMetaResponse,
  CryptoSignalsResponse,
  ExecutionRecord,
  ExecStatsData,
  FactorExposureRow,
  FactorsData,
  FrictionQuoteData,
  HealthData,
  MarketSpecItem,
  OmsAuditJournalData,
  OverviewData,
  PerformanceData,
  PipelineRun,
  PortfolioOptimizeResponse,
  RealtimeMarketData,
  ScheduleItem,
  Signal,
  SignalsMeta,
  ScreenInputs,
  StratHealthData,
  TaskStatusData,
  TriggerResponse,
  UnifiedPortfolioResponse,
  WalkforwardData,
  MACDCandidate,
} from './types';
import type { ZodTypeAny } from 'zod';
import * as sch from './schemas';

export const API_BASE = import.meta.env.VITE_API_BASE ?? '';

// ============================================================
// API token（2026-10-03 新增）
// ------------------------------------------------------------
// 後端在設定 QUANTOS_API_TOKEN 後會要求所有 /api/* 帶 token。
// 本機日常使用不需要設 token，故預設完全透明 —— 這是刻意的：
// 若未設 token 時前端就多一層邏輯，使用者會覺得「多此一舉」。
//
// 需要跨機存取時，把 token 存在 localStorage 即可：
//   localStorage.setItem('QUANTOS_API_TOKEN', '<你的 token>')
// ============================================================

const TOKEN_STORAGE_KEY = 'QUANTOS_API_TOKEN';

// 支援從 URL 參數 ?token=... 一次性寫入 localStorage 並從網址列清除，方便 Docker / 遠端開啟
(function bootstrapApiTokenFromQuery(): void {
  try {
    if (typeof window === 'undefined' || !window.location?.search) return;
    const params = new URLSearchParams(window.location.search);
    const token = params.get('token');
    if (token && token.trim()) {
      localStorage.setItem(TOKEN_STORAGE_KEY, token.trim());
      params.delete('token');
      const qs = params.toString();
      const nextUrl = window.location.pathname + (qs ? `?${qs}` : '') + window.location.hash;
      window.history.replaceState(null, '', nextUrl);
    }
  } catch {
    /* ignore */
  }
})();

export function getApiToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_STORAGE_KEY) || null;
  } catch {
    // Safari 隱私模式等情境下 localStorage 可能拋錯
    return null;
  }
}

export function setApiToken(token: string): void {
  try {
    if (token) localStorage.setItem(TOKEN_STORAGE_KEY, token);
    else localStorage.removeItem(TOKEN_STORAGE_KEY);
  } catch {
    /* ignore */
  }
}

/** 為瀏覽器原生 EventSource / WebSocket URL 補齊 API_BASE 並附加 ?token=（僅於設定 QUANTOS_API_TOKEN 時生效） */
export function withStreamAuth(url: string): string {
  const fullUrl = url.startsWith('/') ? `${API_BASE}${url}` : url;
  const token = getApiToken();
  if (!token) return fullUrl;
  const sep = fullUrl.includes('?') ? '&' : '?';
  return `${fullUrl}${sep}token=${encodeURIComponent(token)}`;
}

export const AUTH_REQUIRED_EVENT = 'quantos:auth-required';

function notifyAuthRequired(): void {
  try {
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent(AUTH_REQUIRED_EVENT));
    }
  } catch {
    /* ignore */
  }
}

function authHeaders(existing?: HeadersInit): Headers {
  const h = new Headers(existing);
  const token = getApiToken();
  if (token) h.set('X-API-Token', token);
  return h;
}

export async function fetchWithTimeout(
  url: string,
  options: RequestInit = {},
  timeoutMs = 30000,
): Promise<Response> {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    return await fetch(`${API_BASE}${url}`, {
      ...options,
      signal: ctrl.signal,
      headers: authHeaders(options.headers),
    });
  } finally {
    clearTimeout(t);
  }
}

// 安全解析：失敗回傳 null（該端點改用預設值 / 空狀態）。
// 若提供 schema，則先執行期驗證回應結構，契約漂移時記錄並回傳 null。
async function safeJson<T>(res: Promise<Response>, schema?: ZodTypeAny): Promise<T | null> {
  try {
    const r = await res;
    if (r.status === 401) {
      // 明確區分「認證失敗」與「端點回空」並廣播給 UI 彈出 Token 輸入視窗
      notifyAuthRequired();
      console.error(
        '[api] 401 Unauthorized. QUANTOS_API_TOKEN is enabled on the backend; please enter your token in the Auth dialog.',
      );
      return null;
    }
    if (!r.ok) return null;
    const body: unknown = await r.json();
    if (schema) {
      const parsed = schema.safeParse(body);
      if (!parsed.success) {
        console.warn('[api] 回應未通過 Zod schema 驗證', r.url || '', parsed.error.issues);
        return null;
      }
      return parsed.data as T;
    }
    return body as T;
  } catch {
    return null;
  }
}

// 抓取 envelope 後，對其中的 data 做 Zod 執行期驗證（schema 為 data 的契約）
async function getEnvelope<T>(
  url: string,
  schema: ZodTypeAny,
  timeoutMs = 30000,
): Promise<T | null> {
  const env = await safeJson<ApiEnvelope<unknown>>(fetchWithTimeout(url, {}, timeoutMs));
  if (!env) return null;
  const parsed = schema.safeParse(env.data);
  if (!parsed.success) {
    console.warn('[api] envelope.data 未通過 Zod schema 驗證', url, parsed.error.issues);
    return null;
  }
  return parsed.data as T;
}

export const api = {
  screenInputs: (code: string) =>
    getEnvelope<ScreenInputs>(`/api/screen/inputs?code=${encodeURIComponent(code)}`, sch.ScreenInputsSchema),
  overview: () => getEnvelope<OverviewData>('/api/overview', sch.OverviewSchema),
  schedules: () => getEnvelope<ScheduleItem[]>('/api/schedules', sch.ScheduleSchema),
  signals: async (): Promise<{ data: Signal[] | null; meta: SignalsMeta | null }> => {
    const env = await safeJson<ApiEnvelope<unknown>>(
      fetchWithTimeout(`/api/signals?cached_only=true&_=${Date.now()}`),
    );
    if (!env) {
      return { data: null, meta: null };
    }
    // 掃描失敗時 data 為 null；meta 仍要保留 timed_out / scan_failed / reason，
    // 否則前端無法區分「掃描掛掉」與「今日真的沒訊號」。
    const parsedMeta = env.meta != null ? sch.SignalsMetaSchema.safeParse(env.meta) : null;
    const meta = parsedMeta?.success
      ? (parsedMeta.data as SignalsMeta)
      : ((env.meta as SignalsMeta | undefined) ?? null);
    if (env.data === null && (meta?.scan_skipped || meta?.scan_failed || meta?.timed_out)) {
      return { data: null, meta };
    }
    const data = sch.SignalSchema.array().safeParse(env.data);
    if (!data.success) {
      console.warn('[api] /api/signals data 未通過 Zod schema 驗證', data.error.issues);
      return { data: null, meta };
    }
    // schema 為容忍後端缺欄/null 的寬鬆契約；回傳時收束回既有 Signal[] 型別
    return { data: data.data as Signal[], meta };
  },
  macdCandidates: (status?: string) => {
    const qs = status ? `?status=${encodeURIComponent(status)}` : '';
    return getEnvelope<MACDCandidate[]>(
      `/api/signals/macd_candidates${qs}`,
      sch.MACDCandidateSchema.array(),
      15000,
    );
  },
  // 2026-10-21: 保留 status/meta，讓「掃描全數失敗」與「今天沒有候選」在 UI 上可區分。
  macdCandidatesEnvelope: async (
    status?: string,
  ): Promise<{ data: MACDCandidate[] | null; meta: Record<string, unknown> | null; status: string }> => {
    const qs = status ? `?status=${encodeURIComponent(status)}` : '';
    const env = await safeJson<ApiEnvelope<unknown>>(
      fetchWithTimeout(`/api/signals/macd_candidates${qs}`, {}, 15000),
    );
    if (!env) return { data: null, meta: null, status: 'TRANSPORT_ERROR' };
    const parsed = sch.MACDCandidateSchema.array().safeParse(env.data);
    return {
      data: parsed.success ? (parsed.data as MACDCandidate[]) : null,
      meta: env.meta ?? null,
      status: env.status ?? 'success',
    };
  },
  health: () => getEnvelope<HealthData>('/api/health', sch.HealthSchema),
  performance: () => getEnvelope<PerformanceData>('/api/performance', sch.PerformanceSchema),
  execution: (start?: string, end?: string) => {
    const params = new URLSearchParams();
    if (start) params.set('start', start);
    if (end) params.set('end', end);
    const qs = params.toString();
    return getEnvelope<ExecutionRecord[]>(
      `/api/execution${qs ? `?${qs}` : ''}`,
      sch.ExecutionRecordSchema.array(),
    );
  },
  execStats: () => getEnvelope<ExecStatsData>('/api/exec_stats', sch.ExecStatsSchema),
  pipelineRuns: () => getEnvelope<PipelineRun[]>('/api/pipeline_runs', sch.PipelineRunSchema.array()),
  walkforward: () => getEnvelope<WalkforwardData>('/api/walkforward', sch.WalkforwardSchema, 150000),
  factors: () => getEnvelope<FactorsData>('/api/factors', sch.FactorsSchema),
  strategyHealth: () => getEnvelope<StratHealthData>('/api/strategy_health', sch.StratHealthSchema),
  factorExposure: () =>
    getEnvelope<FactorExposureRow[]>('/api/factor_exposure', sch.FactorExposureRowSchema.array()),

  realtimeMarket: () =>
    getEnvelope<RealtimeMarketData>('/api/realtime_market', sch.RealtimeMarketSchema, 10000),
  taskStatus: () =>
    getEnvelope<TaskStatusData>('/api/task/status', sch.TaskStatusSchema, 10000),

  trigger: (kind: 'pipeline' | 'premarket' | 'backfill' | 'weekend' | 'data_chain' | 'fundamentals' | 'scan_macd') =>
    safeJson<TriggerResponse>(
      fetchWithTimeout(`/api/trigger/${kind}`, { method: 'POST' }, 15000),
      sch.TriggerResponseSchema,
    ),
  stopTask: () =>
    safeJson<TriggerResponse>(
      fetchWithTimeout('/api/trigger/stop', { method: 'POST' }, 15000),
      sch.TriggerResponseSchema,
    ),
  submitOrder: (order: {
    code: string;
    action: string;
    price: number;
    lots?: number;
    shares?: number;
    order_type?: string;
    algo_type?: string;
  }) =>
    safeJson<{ status: string; order_id?: string; detail?: string }>(
      fetchWithTimeout(
        '/api/terminal/order',
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(order),
        },
        15000,
      ),
    ),

  chartMeta: async (
    code: string,
    days = 120,
    dark = true,
    refresh = false,
    lang = 'zh-TW',
  ): Promise<ChartMetaResponse | null> => {
    const clean = encodeURIComponent(code.trim());
    const qs = `days=${days}&dark=${dark ? 'true' : 'false'}&refresh=${refresh ? 'true' : 'false'}&lang=${encodeURIComponent(lang)}&format=meta`;
    try {
      const r = await fetchWithTimeout(`/api/terminal/chart/${clean}?${qs}`, {}, 90000);
      if (r.status === 401) {
        notifyAuthRequired();
        return null;
      }
      if (r.status === 404) {
        let reason = 'SYMBOL_NOT_IDENTIFIED';
        try {
          const errBody = (await r.json()) as { reason?: string; detail?: string };
          reason = errBody.reason || errBody.detail || reason;
        } catch {
          /* ignore */
        }
        return {
          status: 'NOT_FOUND',
          available: false,
          code: code.trim(),
          days,
          dark,
          reason,
        };
      }
      if (!r.ok) return null;
      const body: unknown = await r.json();
      const parsed = sch.ChartMetaSchema.safeParse(body);
      return parsed.success ? (parsed.data as ChartMetaResponse) : null;
    } catch {
      return null;
    }
  },

  fetchChartBlob: async (url: string): Promise<Blob | null> => {
    try {
      const r = await fetchWithTimeout(url, {}, 90000);
      if (r.status === 401) {
        notifyAuthRequired();
        return null;
      }
      if (!r.ok) return null;
      return await r.blob();
    } catch {
      return null;
    }
  },

  unifiedPortfolio: (symbols?: string, days = 60, capPct = 40) => {
    const params = new URLSearchParams({days: String(days), cap_pct: String(capPct)});
    if (symbols != null) params.set('symbols', symbols);
    return safeJson<UnifiedPortfolioResponse>(
      fetchWithTimeout('/api/portfolio/unified?' + params.toString(), {}, 15000),
      sch.UnifiedPortfolioSchema,
    );
  },

  cryptoSignals: () =>
    safeJson<CryptoSignalsResponse>(
      fetchWithTimeout('/api/crypto/signals', {}, 15000),
      sch.CryptoSignalsSchema,
    ),

  marketSpecs: async (): Promise<MarketSpecItem[] | null> => {
    const res = await safeJson<{ markets: MarketSpecItem[] }>(
      fetchWithTimeout('/api/market/specs', {}, 10000),
      sch.MarketSpecsResponseSchema,
    );
    return res?.markets ?? null;
  },

  frictionQuote: (params: {
    market: string;
    side: string;
    price: number;
    shares: number;
    is_etf?: boolean;
    is_day_trade?: boolean;
    is_maker?: boolean;
  }) => {
    const qs = new URLSearchParams({
      market: params.market,
      side: params.side,
      price: String(params.price),
      shares: String(params.shares),
      is_etf: String(Boolean(params.is_etf)),
      is_day_trade: String(Boolean(params.is_day_trade)),
      is_maker: String(Boolean(params.is_maker)),
    });
    return getEnvelope<FrictionQuoteData>(
      `/api/market/friction_quote?${qs.toString()}`,
      sch.FrictionQuoteSchema,
      10000,
    );
  },

  omsAuditJournal: (limit = 25) =>
    getEnvelope<OmsAuditJournalData>(
      `/api/terminal/oms/audit_journal?limit=${encodeURIComponent(String(limit))}`,
      sch.OmsAuditJournalSchema,
      10000,
    ),

  optimizePortfolio: async (payload: {
    symbols: string[];
    objective: 'MAX_SHARPE' | 'MIN_VARIANCE' | 'RISK_PARITY' | 'HRP';
    max_sector_weight?: number;
    max_single_weight?: number;
    linkage_method?: string;
  }): Promise<{ data: PortfolioOptimizeResponse | null; error?: string; coverage?: sch.PortfolioCoverage }> => {
    try {
      const r = await fetchWithTimeout(
        '/api/terminal/optimize_portfolio?coverage=true',
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        },
        20000,
      );
      const body: unknown = await r.json().catch(() => null);
      if (!r.ok) {
        const detail = body && typeof body === 'object' && 'detail' in body ? body.detail : body;
        const msg = typeof detail === 'string' ? detail
          : detail && typeof detail === 'object' && 'message' in detail ? String(detail.message)
          : detail ? JSON.stringify(detail) : `HTTP ${r.status}`;
        return { data: null, error: msg };
      }
      const coverage = sch.PortfolioCoverageSchema.safeParse(body);
      if (coverage.success) return { data: null, coverage: coverage.data };
      const parsed = sch.PortfolioOptimizeResponseSchema.safeParse(body);
      if (!parsed.success) {
        return { data: null, error: 'Schema validation failed' };
      }
      return { data: parsed.data as PortfolioOptimizeResponse };
    } catch (err) {
      return { data: null, error: err instanceof Error ? err.message : 'Network error' };
    }
  },
};
