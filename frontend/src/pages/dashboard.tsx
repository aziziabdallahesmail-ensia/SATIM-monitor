import { keepPreviousData, useQuery } from "@tanstack/react-query"
import { ActivityIcon, BanknoteIcon, ChevronRightIcon, FilterIcon, PercentIcon, StoreIcon } from "lucide-react"
import { lazy, Suspense, useEffect, useRef, useState } from "react"
import { Link } from "react-router"

import { PageHeader } from "@/components/app-shell"
import { IntradayPanel, useIntraday } from "@/components/intraday-panel"
import { ExportReportButton } from "@/components/export-report-button"
import { FilterBar } from "@/components/filter-bar"
import { compareWith, KpiCard } from "@/components/kpi"
import { GlowCard } from "@/components/motion"
import { ErrorState, StaleBanner } from "@/components/states"
import { StatusBadge } from "@/components/badges"
import { useLiveStatus } from "@/hooks/use-live-refresh"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"
import { useApi } from "@/lib/auth"
import { useFilterLink, useFilters } from "@/lib/filters"
import { displayKey, fmtBigAmount, fmtDate, fmtDateTime, fmtInt, fmtMoney, fmtPercent, humanize } from "@/lib/format"
import type { ActivityFilters } from "@/lib/types"
import type { HealthStatus, OverviewSummary } from "@/lib/ops-types"
const NetworkExpected = lazy(() => import("./dashboard-activity").then((m) => ({ default: m.NetworkExpected })))
const TransactionSheet = lazy(() => import("@/components/transaction-sheet").then((m) => ({ default: m.TransactionSheet })))

/* ------------------------------------------------------------------ */
/* Overview (AI engine results)                                        */
/* ------------------------------------------------------------------ */

const LEVEL = {
  calm: { color: "var(--status-good)", title: "All quiet" },
  watch: { color: "var(--status-warning)", title: "Some merchants need a look" },
  incident: { color: "var(--status-critical)", title: "Action needed" },
} as const

const STATUS_COLOR: Record<string, string> = {
  Ongoing: "var(--status-critical)",
  Recovering: "var(--status-warning)",
  Resolved: "var(--status-good)",
}

function SituationBanner({ data, filters }: { data: OverviewSummary; filters: ActivityFilters }) {
  const link = useFilterLink()
  const intraday = useIntraday(filters).data
  const signals = intraday?.items.filter((item) => item.signal).length ?? 0
  const delayed = intraday?.state === "stale" || intraday?.state === "ingestion_delayed"
  const pending = (!intraday && data.context.evaluated_through === null) || intraday?.state === "waiting"
  const limited = intraday?.items.some((item) => item.state === "insufficient_history")
  const level = delayed || (signals > 0 && data.situation.level === "calm") || pending || limited
    ? LEVEL.watch : LEVEL[data.situation.level]
  const details = data.situation.details
  const { evaluated_through } = data.context
  const awaiting = evaluated_through !== undefined &&
    (!evaluated_through || Boolean(filters.start_date && evaluated_through < filters.start_date))
  return (
    <GlowCard index={0}>
      <CardContent className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
        <div className="flex min-w-0 flex-col gap-1">
          <span className="inline-flex items-center gap-2 text-sm font-semibold">
            <span className="size-2.5 rounded-full" style={{ background: level.color }} aria-hidden />
            {delayed ? "Results may be outdated" : signals ? `${signals} provisional warning${signals === 1 ? "" : "s"}` : awaiting || pending ? "Detection pending" : limited ? "Limited baseline coverage" : level.title}
          </span>
          <p className="text-lg font-semibold tracking-tight">{data.situation.level === "calm" && (signals || delayed || limited || pending) ? "Review detection coverage and current warnings" : data.situation.headline}</p>
          {details.map((detail) => <p key={detail} className="text-sm text-muted-foreground">{detail}</p>)}
        </div>
        <Button size="sm" variant="outline" nativeButton={false} render={<Link to={link("/triage")} />} className="shrink-0">
          Triage queue
          <ChevronRightIcon data-icon="inline-end" />
        </Button>
      </CardContent>
    </GlowCard>
  )
}

function Kpis({ data }: { data: OverviewSummary }) {
  const { current: c, previous: p, change, comparison } = data.kpis
  const prev = "previous period"
  const cmp = (v: number | null | undefined, text: () => string) => compareWith(comparison, v, () => `${prev}: ${text()}`, fmtDate)
  return (
    <section className="grid grid-cols-2 gap-4 lg:grid-cols-4" aria-label="Key indicators">
      <KpiCard index={1} icon={ActivityIcon} label="Transactions" value={c.transactions} format={fmtInt} {...cmp(change.transactions, () => fmtInt(p?.transactions))} />
      <KpiCard index={2} icon={BanknoteIcon} label="Accepted value" value={c.accepted_value} format={(v) => `${fmtBigAmount(v)} DZD`} {...cmp(change.accepted_value, () => `${fmtBigAmount(p?.accepted_value)} DZD`)} goodDirection="up" />
      <KpiCard index={3} icon={PercentIcon} label="Rejection rate" value={c.rejection_rate} format={(v) => fmtPercent(v)} {...cmp(change.rejection_rate, () => fmtPercent(p?.rejection_rate))} goodDirection="down" hint="Share of payments rejected by the network or the bank." />
      <KpiCard index={4} icon={StoreIcon} label="Merchants with confirmed anomalies" value={data.context.evaluated_through === null ? null : c.merchants_affected} format={fmtInt} {...cmp(change.merchants_affected, () => fmtInt(p?.merchants_affected))} goodDirection="down" hint="Merchants with at least one day flagged as unusual by the AI engine." />
    </section>
  )
}

function NeedsAttention({ data }: { data: OverviewSummary }) {
  const link = useFilterLink()
  const open = data.priorities.filter((p) => p.status !== "Resolved").slice(0, 3)
  return (
    <GlowCard index={5} className="xl:col-span-5">
      <CardHeader>
        <CardTitle>Needs attention</CardTitle>
        <CardDescription>The most important open incidents</CardDescription>
        <CardAction>
          <Button variant="ghost" size="sm" nativeButton={false} render={<Link to={link("/triage")} />}>
            All
            <ChevronRightIcon data-icon="inline-end" />
          </Button>
        </CardAction>
      </CardHeader>
      <CardContent>
        {open.length === 0 ? (
          <p className="py-6 text-center text-sm text-muted-foreground">
            {data.context.evaluated_through === null ? "Waiting for the first completed detection run." : "No confirmed open incidents in this period."}
          </p>
        ) : (
          <ul className="flex flex-col divide-y">
            {open.map((p) => (
              <li key={p.incident_id}>
                <Link to={p.anomaly_ids[0] ? link(`/anomalies/${encodeURIComponent(p.anomaly_ids[0])}`) : link("/triage")} className="group flex items-center gap-3 py-3">
                  <span className="size-2.5 shrink-0 rounded-full" style={{ background: STATUS_COLOR[p.status] ?? "var(--muted-foreground)" }} aria-label={p.status} />
                  <span className="flex min-w-0 flex-1 flex-col">
                    <span className="truncate text-sm font-semibold group-hover:underline">{p.title}</span>
                    <span className="truncate text-xs text-muted-foreground">
                      {p.status} · {p.owner}
                    </span>
                  </span>
                  <span className="shrink-0 font-mono text-sm tabular-nums">{fmtMoney(p.impact_dzd)}</span>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </GlowCard>
  )
}

/** Channel and status cannot split merchant-day engine scores: say what the page shows instead. */
function ScopeNote({ scope }: { scope: NonNullable<OverviewSummary["transaction_scope"]> }) {
  const what = [scope.payment_channel && displayKey(scope.payment_channel), scope.transaction_status && `${displayKey(scope.transaction_status).toLowerCase()} transactions`]
    .filter(Boolean)
    .join(" · ")
  return (
    <Alert>
      <FilterIcon />
      <AlertTitle>
        Showing the {fmtInt(scope.merchants)} merchant{scope.merchants === 1 ? "" : "s"} with {what} in this period
      </AlertTitle>
      <AlertDescription>
        The AI engine scores each merchant-day as a whole, so the figures below cover these merchants' full activity, not only the selected channel or status. See Transactions for
        figures limited to them.
      </AlertDescription>
    </Alert>
  )
}

function ProcessingStatus() {
  // The shell owns polling. This observer consumes the same cached status.
  const status = useLiveStatus(false, false)
  const api = useApi()
  const metrics = useQuery({
    queryKey: ["live-metrics"],
    queryFn: ({ signal }) => api.liveMetrics(signal),
    refetchInterval: 15_000,
    staleTime: 15_000,
  })
  const data = status.data
  if (!data) return null
  const { ingestion, detection, replay } = data
  return (
    <div className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-lg border px-4 py-3 text-sm">
      <span>Processing <strong>{humanize(ingestion.ingestion_worker ?? "waiting")}</strong></span>
      {ingestion.processed && <span>Processed {fmtDateTime(ingestion.processed)}</span>}
      {ingestion.published && <span>Published {fmtDateTime(ingestion.published)}</span>}
      <span>
        {detection.mode === "artifacts" ? "Saved evaluation results" :
          detection.completed_through ? `Evaluated through ${fmtDate(detection.completed_through)} (Algiers)` :
          "Waiting for the first completed detection run"}
      </span>
      {detection.mode === "database" && detection.pending && detection.completed_through && (
        <span className="text-muted-foreground">Updated detection pending</span>
      )}
      {!replay && metrics.data && (
        <>
          <span>{metrics.data.payments_per_second.toFixed(1)} live payments/s</span>
          {metrics.data.publication_p95_ms !== null && (
            <span>{(metrics.data.publication_p95_ms / 1000).toFixed(1)} s publication delay (p95)</span>
          )}
          <span>{fmtInt(metrics.data.pending_publications)} awaiting publication</span>
        </>
      )}
      {replay && <strong>{humanize(replay.phase)} · {fmtInt(replay.cursor)} / {fmtInt(Number(replay.total))} replayed</strong>}
    </div>
  )
}

function RecentTransactions({ filters }: { filters: ActivityFilters }) {
  const api = useApi()
  const link = useFilterLink()
  const [selected, setSelected] = useState<number | null>(null)
  const [paused, setPaused] = useState(false)
  const [held, setHeld] = useState<number[]>([])
  const query = useQuery({
    queryKey: ["recent-transactions", filters],
    enabled: !paused,
    queryFn: ({ signal }) => api.transactions(filters, {
      sort_by: "transaction_id", order: "desc", limit: 10,
    }, signal),
  })
  const latest = query.data?.items ?? []
  return (
    <GlowCard index={7} className="xl:col-span-7">
      <CardHeader>
        <CardTitle>Recent transactions</CardTitle>
        <CardDescription>Latest payments processed in this view</CardDescription>
        <CardAction className="flex flex-wrap">
          <Button variant="ghost" size="sm" onClick={() => {
            setHeld(latest.map((tx) => tx.transaction_id))
            setPaused(!paused)
          }}>
            {paused ? "Show new payments" : "Pause updates"}
          </Button>
          <Button variant="ghost" size="sm" nativeButton={false} render={<Link to={link("/transactions")} />}>
            View all <ChevronRightIcon data-icon="inline-end" />
          </Button>
        </CardAction>
      </CardHeader>
      <CardContent>
        <StaleBanner query={query} />
        {query.isPending && <Skeleton className="h-44" />}
        {query.isError && !query.data && <ErrorState error={query.error} onRetry={() => query.refetch()} compact />}
        {query.data?.items.length === 0 && <p className="py-4 text-sm text-muted-foreground">No processed payments match these filters.</p>}
        {query.data && (
          <ul className="divide-y">
            {latest.filter((tx) => !paused || held.includes(tx.transaction_id)).map((tx) => (
              <li key={tx.transaction_id}>
                <button type="button" onClick={() => setSelected(tx.transaction_id)}
                  className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 py-2 text-left text-sm hover:bg-muted/40">
                  <span className="flex-1">
                    <strong>{tx.merchant_id}</strong>
                    <span className="block text-xs text-muted-foreground">{fmtDateTime(tx.timestamp)} · {displayKey(tx.payment_channel)}</span>
                  </span>
                  <StatusBadge status={tx.transaction_status} />
                  {tx.processing_state === "pending" && <span className="text-xs text-muted-foreground">Pending publication</span>}
                  <span className="font-mono tabular-nums">{fmtMoney(tx.amount)}</span>
                  <ChevronRightIcon className="size-4 text-muted-foreground" />
                </button>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
      {selected !== null && <Suspense><TransactionSheet id={selected} onClose={() => setSelected(null)} /></Suspense>}
    </GlowCard>
  )
}

function DashboardActivity({ data }: { data: OverviewSummary }) {
  const target = useRef<HTMLDivElement>(null)
  const [visible, setVisible] = useState(typeof IntersectionObserver === "undefined")
  useEffect(() => {
    if (visible || !target.current) return
    const observer = new IntersectionObserver(([entry]) => {
      if (entry?.isIntersecting) setVisible(true)
    })
    observer.observe(target.current)
    return () => observer.disconnect()
  }, [visible])
  const placeholder = <Skeleton className="h-64" />
  return (
    <div ref={target} className="min-w-0 xl:col-span-7">
      {visible ? <Suspense fallback={placeholder}><NetworkExpected data={data} /></Suspense> : placeholder}
    </div>
  )
}

function MerchantHealth({ data }: { data: OverviewSummary }) {
  const link = useFilterLink()
  const statuses: HealthStatus[] = ["Healthy", "Under watch", "Needs action", "Unknown"]
  return (
    <GlowCard index={8} className="xl:col-span-5">
      <CardHeader><CardTitle>Merchant health</CardTitle></CardHeader>
      <CardContent className="grid grid-cols-2 gap-3">
        {statuses.map((status) => {
          const url = link("/merchants")
          return (
            <Link key={status} to={`${url}${url.includes("?") ? "&" : "?"}status=${encodeURIComponent(status)}`} className="rounded-lg border p-3 hover:bg-muted">
              <span className="block text-sm">{status}</span>
              <strong>{fmtInt(data.merchant_health?.[status] ?? 0)}</strong>
            </Link>
          )
        })}
      </CardContent>
    </GlowCard>
  )
}

export function DashboardPage() {
  const api = useApi()
  const { filters } = useFilters()
  const query = useQuery({
    queryKey: ["ops-overview", filters],
    queryFn: ({ signal }) => api.overviewSummary(filters, signal),
    placeholderData: keepPreviousData,
  })
  const d = query.data
  return (
    <>
      <PageHeader
        title="Network overview"
        description="How the payment network is doing and what needs attention"
        actions={<ExportReportButton />}
      >
        <FilterBar context={d?.context} />
      </PageHeader>
      <ProcessingStatus />
      <StaleBanner query={query} />
      {query.isPending ? (
        <div className="flex flex-col gap-5">
          <Skeleton className="h-24 rounded-2xl" />
          <Skeleton className="h-32 rounded-2xl" />
          <Skeleton className="h-80 rounded-2xl" />
        </div>
      ) : query.isError && !d ? (
        <ErrorState error={query.error} onRetry={() => query.refetch()} />
      ) : (
        d && (
          <div className="flex flex-col gap-5">
            {d.transaction_scope && <ScopeNote scope={d.transaction_scope} />}
            <SituationBanner data={d} filters={filters} />
            <IntradayPanel filters={filters} />
            <Kpis data={d} />
            <section className="grid grid-cols-1 gap-5 xl:grid-cols-12">
              <DashboardActivity data={d} />
              <NeedsAttention data={d} />
              <RecentTransactions key={JSON.stringify(d.context.filters)} filters={d.context.filters} />
              <MerchantHealth data={d} />
            </section>
          </div>
        )
      )}
    </>
  )
}
