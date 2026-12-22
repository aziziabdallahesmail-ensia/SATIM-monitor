import type { OpsContext, OverviewSummary } from "@/lib/ops-types"
// Thin fetch client for the FastAPI backend.
// The browser always calls the same origin under /api; Vite (dev) and nginx
// (Docker) proxy it to the backend, so no CORS configuration is needed.

import type {
  ActivityFilters,
  AdminAccount,
  AlertStatus,
  AnomalyExplanation,
  Anomaly,
  AnomalyList,
  AnomalyXai,
  Breakdown,
  Context,
  Dimension,
  DetectionStatus,
  TransactionContext,
  TransactionDetection,
  FeatureSchema,
  FilterOptions,
  ForecastData,
  ForecastTarget,
  Granularity,
  InsightsStatus,
  IntradaySnapshot,
  LiveMetrics,
  LiveStatus,
  MerchantBrief,
  MerchantDetail,
  MerchantList,
  NetworkIncidents,
  Operator,
  PipelineStatus,
  ReportFilters,
  ReportSection,
  Summary,
  TransactionDetail,
  TransactionFeatures,
  TransactionList,
  Trends,
  TriageQueue,
} from "@/lib/types"
import type {
  ClusterDetail,
  MerchantProfile,
  ProfilingOverview,
} from "@/lib/profiling-types"
import type {
  DayHours,
  AnomalyRootCause,
  MerchantDirectory,
  MerchantOps,
  OverviewData,
  RootCauseData,
  ValueCaseInputs,
} from "@/lib/ops-types"
import type {
  AssistantReply,
  AssistantStatus,
  ChatMessage,
} from "@/lib/assistant-types"

import { replay } from "@/lib/replay"

export const API_BASE =
  replay?.apiBase ?? (import.meta.env.VITE_API_BASE as string | undefined) ?? "/api"

/** Error categories that drive the interface states (error / unavailable / auth). */
export type ApiErrorKind =
  | "unauthorized"
  | "not_found"
  | "invalid"
  | "unavailable"
  | "server"
  | "network"

export class ApiError extends Error {
  status: number
  kind: ApiErrorKind
  code?: string

  constructor(status: number, message: string, code?: string) {
    super(message)
    this.status = status
    this.code = code
    this.kind =
      status === 0
        ? "network"
        : status === 401
          ? "unauthorized"
          : status === 404
            ? "not_found"
            : status === 422
              ? "invalid"
              : status === 503 || status === 502 || status === 504
                ? "unavailable"
                : "server"
  }
}

type QueryValue = string | number | boolean | null | undefined
type Query = Record<string, QueryValue | readonly string[]>

function toSearch(params?: Query) {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params ?? {})) {
    if (Array.isArray(value)) {
      for (const item of value) search.append(key, item)
    } else if (value !== undefined && value !== null && value !== "")
      search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ""
}

function messageFrom(detail: unknown): { message: string; code?: string } {
  if (!detail) return { message: "Request failed" }
  if (typeof detail === "string") return { message: detail }
  if (Array.isArray(detail)) {
    // FastAPI validation errors
    const first = detail[0] as { msg?: string; loc?: unknown[] } | undefined
    const field = first?.loc?.slice(-1)[0]
    return {
      message: first?.msg
        ? `${field ? `${String(field)}: ` : ""}${first.msg}`
        : "Invalid request",
    }
  }
  if (typeof detail === "object") {
    const value = detail as { message?: string; code?: string }
    return { message: value.message ?? "Request failed", code: value.code }
  }
  return { message: String(detail) }
}

let unauthorizedHandler: (() => void) | null = null
export function onUnauthorized(handler: (() => void) | null) {
  unauthorizedHandler = handler
}

interface RequestOptions {
  token: string | null
  params?: Query
  signal?: AbortSignal
  method?: "GET" | "POST" | "PATCH" | "DELETE"
  body?: unknown
  accept?: string
}

/** Fetch with the shared error handling; resolves only for successful responses. */
async function send(
  path: string,
  { token, params, signal, method = "GET", body, accept = "application/json" }: RequestOptions
): Promise<Response> {
  let response: Response
  try {
    response = await fetch(`${API_BASE}${path}${toSearch(params)}`, {
      method,
      headers: {
        Accept: accept,
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      signal,
      ...(replay ? { redirect: "error" as const } : {}),
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch (error) {
    if ((error as Error).name === "AbortError") throw error
    throw new ApiError(0, "The monitoring service cannot be reached")
  }
  if (!response.ok) {
    let body: { detail?: unknown } | null
    try {
      body = await response.json()
    } catch {
      body = null
    }
    const { message, code } = messageFrom(body?.detail)
    const error = new ApiError(response.status, message, code)
    if (response.status === 401 && token) unauthorizedHandler?.()
    throw error
  }
  return response
}

export async function request<T>(path: string, options: RequestOptions): Promise<T> {
  const response = await send(path, options)
  // 204 No Content (e.g. deletions) has no JSON body.
  return (response.status === 204 ? undefined : await response.json()) as T
}

export interface DownloadedFile {
  blob: Blob
  filename: string
}

/** Binary download; the file name comes from the backend's Content-Disposition header. */
export async function download(
  path: string,
  options: RequestOptions & { fallbackName: string }
): Promise<DownloadedFile> {
  const response = await send(path, options)
  const disposition = response.headers.get("Content-Disposition") ?? ""
  const match = /filename="?([^";]+)"?/i.exec(disposition)
  return { blob: await response.blob(), filename: match?.[1] ?? options.fallbackName }
}

export interface Paging {
  limit?: number
  offset?: number
}

export function createApi(token: string | null) {
  const get = <T>(path: string, params?: Query, signal?: AbortSignal) =>
    request<T>(path, { token, params, signal })
  const f = (filters: ActivityFilters) => filters as Query
  // engine screens take the period (and optionally the category) only
  const ops = (filters: ActivityFilters, category = false): Query => ({
    ...(filters.start_date ? { start_date: filters.start_date } : {}),
    ...(filters.end_date ? { end_date: filters.end_date } : {}),
    ...(category && filters.merchant_category ? { merchant_category: filters.merchant_category } : {}),
  })
  return {
    assistantStatus: (signal?: AbortSignal) =>
      get<AssistantStatus>("/assistant/status", undefined, signal),
    askAssistant: (
      question: string,
      history: ChatMessage[],
      signal?: AbortSignal
    ) =>
      request<AssistantReply>("/assistant/ask", {
        token,
        method: "POST",
        body: { question, history },
        signal,
      }),
    merchantProfile: (id: string, signal?: AbortSignal) =>
      get<MerchantProfile>(
        `/profiling/merchants/${encodeURIComponent(id)}`,
        undefined,
        signal
      ),
    profilingClusters: (signal?: AbortSignal) =>
      get<ProfilingOverview>("/profiling/clusters", undefined, signal),
    profilingCluster: (
      id: number,
      runId: number,
      options: Paging & { q?: string } = {},
      signal?: AbortSignal
    ) =>
      get<ClusterDetail>(
        `/profiling/clusters/${id}`,
        { run_id: runId, ...options },
        signal
      ),
    health: (signal?: AbortSignal) =>
      get<{ status: string }>("/healthz", undefined, signal),
    me: (signal?: AbortSignal) => get<Operator>("/auth/me", undefined, signal),
    dataStatus: (filters: ActivityFilters, signal?: AbortSignal) =>
      get<Context>("/data/status", f(filters), signal),
    filterOptions: (filters: ActivityFilters, signal?: AbortSignal) =>
      get<FilterOptions>("/filters", f(filters), signal),
    summary: (filters: ActivityFilters, signal?: AbortSignal) =>
      get<Summary>("/dashboard/summary", f(filters), signal),
    trends: (
      filters: ActivityFilters,
      granularity: Granularity,
      signal?: AbortSignal
    ) =>
      get<Trends>("/dashboard/trends", { ...f(filters), granularity }, signal),
    breakdown: (
      filters: ActivityFilters,
      group_by: Dimension,
      paging: Paging = {},
      signal?: AbortSignal
    ) =>
      get<Breakdown>(
        "/dashboard/breakdown",
        { ...f(filters), group_by, ...paging },
        signal
      ),
    merchants: (
      filters: ActivityFilters,
      options: {
        q?: string
        sort_by?: string
        order?: "asc" | "desc"
      } & Paging,
      signal?: AbortSignal
    ) => get<MerchantList>("/merchants", { ...f(filters), ...options }, signal),
    merchant: (id: string, filters: ActivityFilters, signal?: AbortSignal) =>
      get<MerchantDetail>(
        `/merchants/${encodeURIComponent(id)}`,
        f({ ...filters, merchant_id: null }),
        signal
      ),
    transactions: (
      filters: ActivityFilters,
      options: { sort_by?: string; order?: "asc" | "desc" } & Paging,
      signal?: AbortSignal
    ) =>
      get<TransactionList>(
        "/transactions",
        { ...f(filters), ...options },
        signal
      ),
    transaction: (id: number, signal?: AbortSignal) =>
      get<TransactionDetail>(`/transactions/${id}`, undefined, signal),
    transactionFeatures: (id: number, signal?: AbortSignal) =>
      get<TransactionFeatures>(
        `/transactions/${id}/features`,
        undefined,
        signal
      ),
    transactionContext: (id: number, signal?: AbortSignal) =>
      get<TransactionContext>(`/transactions/${id}/context`, undefined, signal),
    transactionDetection: (id: number, signal?: AbortSignal) =>
      get<TransactionDetection>(
        `/transactions/${id}/detection`,
        undefined,
        signal
      ),
    intraday: (filters: ActivityFilters, signal?: AbortSignal) =>
      get<IntradaySnapshot>("/detection/intraday", f(filters), signal),
    liveEvents: (signal: AbortSignal) =>
      send("/live/events", { token, signal, accept: "text/event-stream" }),
    liveMetrics: (signal?: AbortSignal) =>
      get<LiveMetrics>("/live/metrics", undefined, signal),
    opsContext: (filters: ActivityFilters, signal?: AbortSignal) =>
      get<OpsContext>("/ops/context", f(filters), signal),
    overviewSummary: (filters: ActivityFilters, signal?: AbortSignal) =>
      get<OverviewSummary>("/ops/overview/summary", f(filters), signal),
    liveStatus: (signal?: AbortSignal) => get<LiveStatus>("/live/status", { shared: true }, signal),
    detectionStatus: (signal?: AbortSignal) =>
      get<DetectionStatus>("/detection/status", undefined, signal),
    anomalies: (
      filters: ActivityFilters,
      options: {
        anomaly_type?: string | null
        criticality?: string | null
      } & Paging,
      signal?: AbortSignal
    ) => get<AnomalyList>("/anomalies", { ...f(filters), ...options }, signal),
    anomaly: (id: string, signal?: AbortSignal) =>
      get<Anomaly>(`/anomalies/${encodeURIComponent(id)}`, undefined, signal),
    explanation: (id: string, signal?: AbortSignal) =>
      get<AnomalyExplanation>(
        `/anomalies/${encodeURIComponent(id)}/explanation`,
        undefined,
        signal
      ),
    anomalyXai: (id: string, near: { merchant_id: string; start: string | null; end: string | null } | null, signal?: AbortSignal) =>
      get<AnomalyXai>(`/anomalies/${encodeURIComponent(id)}/xai`, near ?? undefined, signal),
    anomalyRootCause: (id: string, near: { merchant_id: string; start: string | null; end: string | null } | null, signal?: AbortSignal) =>
      get<AnomalyRootCause>(`/anomalies/${encodeURIComponent(id)}/root-cause`, near ?? undefined, signal),
    insightsStatus: (signal?: AbortSignal) =>
      get<InsightsStatus>("/insights/status", undefined, signal),
    triage: (asOf: string | null, signal?: AbortSignal) =>
      get<TriageQueue>("/triage", asOf ? { as_of: asOf } : undefined, signal),
    networkIncidents: (signal?: AbortSignal) =>
      get<NetworkIncidents>("/network/incidents", undefined, signal),
    merchantBrief: (id: string, signal?: AbortSignal) =>
      get<MerchantBrief>(`/merchants/${encodeURIComponent(id)}/brief`, undefined, signal),
    forecast: (target: ForecastTarget, merchantId: string | null, signal?: AbortSignal) =>
      get<ForecastData>(
        "/forecast",
        { target, ...(merchantId ? { merchant_id: merchantId } : {}) },
        signal
      ),
    overview: (filters: ActivityFilters, signal?: AbortSignal) =>
      get<OverviewData>(
        "/ops/overview",
        {
          ...ops(filters, true),
          merchant_id: filters.merchant_id,
          source_split: filters.source_split,
          payment_channel: filters.payment_channel,
          transaction_status: filters.transaction_status,
        },
        signal
      ),
    rootCause: (filters: ActivityFilters, day: string | null, signal?: AbortSignal) =>
      get<RootCauseData>("/ops/root-cause", { ...ops(filters), ...(day ? { day } : {}) }, signal),
    merchantDirectory: (filters: ActivityFilters, signal?: AbortSignal, page?: { q: string; status: string; limit: number; offset: number }) =>
      get<MerchantDirectory>("/ops/merchants", { ...ops(filters, true), ...page }, signal),
    merchantExport: (filters: ActivityFilters, query: { q: string; status: string }) =>
      download("/ops/merchants.csv", {
        token, params: { ...ops(filters, true), ...query }, fallbackName: "merchants-health.csv", accept: "text/csv",
      }),
    merchantOps: (id: string, filters: ActivityFilters, signal?: AbortSignal, anomalyId?: string) =>
      get<MerchantOps>(`/ops/merchants/${encodeURIComponent(id)}`, { ...ops(filters), anomaly_id: anomalyId }, signal),
    dayHours: (id: string, day: string, signal?: AbortSignal, anomalyId?: string) =>
      get<DayHours>(`/ops/merchants/${encodeURIComponent(id)}/hours/${day}`, { anomaly_id: anomalyId }, signal),
    valueCase: (signal?: AbortSignal) => get<ValueCaseInputs>("/ops/value-case", undefined, signal),
    pipelineStatus: (signal?: AbortSignal) =>
      get<PipelineStatus>("/pipeline/status", undefined, signal),
    featureSchema: (signal?: AbortSignal) =>
      get<FeatureSchema>("/features/schema", undefined, signal),
    alertStatus: (signal?: AbortSignal) =>
      get<AlertStatus>("/alerts/status", undefined, signal),
    createAdmin: (body: { name: string; email: string; receives_alerts?: boolean }) =>
      request<AdminAccount>("/alerts/admins", { token, method: "POST", body }),
    updateAdmin: (
      id: string,
      body: Partial<Pick<AdminAccount, "name" | "email" | "receives_alerts">>
    ) =>
      request<AdminAccount>(`/alerts/admins/${encodeURIComponent(id)}`, {
        token,
        method: "PATCH",
        body,
      }),
    deleteAdmin: (id: string) =>
      request<void>(`/alerts/admins/${encodeURIComponent(id)}`, {
        token,
        method: "DELETE",
      }),
    testAdminEmail: (id: string) =>
      request<{ sent: boolean; email: string }>(
        `/alerts/admins/${encodeURIComponent(id)}/test`,
        { token, method: "POST" }
      ),
    dashboardReport: (
      filters: ReportFilters,
      sections: readonly ReportSection[],
      signal?: AbortSignal
    ) =>
      download("/reports/dashboard.pdf", {
        token,
        params: { ...filters, sections },
        signal,
        accept: "application/pdf",
        fallbackName: "satim-network-report.pdf",
      }),
  }
}

export type Api = ReturnType<typeof createApi>
