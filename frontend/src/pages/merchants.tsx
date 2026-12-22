import { useEffect, useState } from "react"
import { toast } from "sonner"
import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query"
import { format, parseISO } from "date-fns"
import { HeartPulseIcon, SearchIcon, StoreIcon, XIcon } from "lucide-react"
import { useNavigate } from "react-router"

import { PageHeader } from "@/components/app-shell"
import { FilterBar } from "@/components/filter-bar"
import { EmptyState, ErrorState, StaleBanner, TableSkeleton } from "@/components/states"
import { ExportButton, Pager, rowProps } from "@/components/table-tools"
import { Button } from "@/components/ui/button"
import { Card, CardContent } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { useApi } from "@/lib/auth"
import { useFilterLink, useFilters, useUrlState } from "@/lib/filters"
import { fmtDate, fmtInt, fmtMoney } from "@/lib/format"
import type { HealthStatus } from "@/lib/ops-types"
import { cn } from "cn"

export const HEALTH_COLOR: Record<HealthStatus, string> = {
  Healthy: "var(--status-good)",
  "Under watch": "var(--status-warning)",
  "Needs action": "var(--status-critical)",
  Unknown: "var(--muted-foreground)",
}

/** Health ring: 100 = behaves exactly as usual; the arc and colour drop with unusual activity. */
export function HealthRing({ value, status, size = 40 }: { value: number | null; status: HealthStatus; size?: number }) {
  const r = (size - 6) / 2
  const c = 2 * Math.PI * r
  const pct = Math.max(0, Math.min(100, value ?? 0)) / 100
  return (
    <span className="relative inline-flex shrink-0 items-center justify-center" style={{ width: size, height: size }} role="img" aria-label={`Health ${value ?? "unknown"} of 100, ${status}`}>
      <svg width={size} height={size} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="currentColor" strokeOpacity={0.12} strokeWidth={4} />
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke={HEALTH_COLOR[status]} strokeWidth={4} strokeLinecap="round" strokeDasharray={`${c * pct} ${c}`} className="transition-[stroke-dasharray] duration-700" />
      </svg>
      <span className="absolute text-[11px] font-bold tabular-nums">{value === null ? "—" : Math.round(value)}</span>
    </span>
  )
}

/** Daily transactions as a small line; flagged days as red dots. */
export function Sparkline({ values, flagged, width = 132, height = 30 }: { values: (number | null)[]; flagged: number[]; width?: number; height?: number }) {
  const nums = values.map((v) => v ?? 0)
  const max = Math.max(...nums, 1)
  const step = values.length > 1 ? width / (values.length - 1) : width
  const y = (v: number) => height - 3 - (v / max) * (height - 6)
  const path = nums.map((v, i) => `${i ? "L" : "M"}${(i * step).toFixed(1)} ${y(v).toFixed(1)}`).join(" ")
  return (
    <svg width={width} height={height} className="overflow-visible" aria-hidden>
      <path d={`${path} L${width} ${height} L0 ${height} Z`} fill="var(--chart-1)" fillOpacity={0.12} />
      <path d={path} fill="none" stroke="var(--chart-1)" strokeWidth={1.6} strokeLinejoin="round" />
      {nums.map((v, i) => (flagged[i] ? <circle key={i} cx={i * step} cy={y(v)} r={2.6} fill="var(--status-critical)" stroke="var(--card)" strokeWidth={1} /> : null))}
    </svg>
  )
}

const STATUSES: HealthStatus[] = ["Needs action", "Under watch", "Healthy", "Unknown"]

export function MerchantsPage() {
  const api = useApi()
  const { filters } = useFilters()
  const link = useFilterLink()
  const navigate = useNavigate()
  const [q, setQ] = useUrlState<string>("q", "")
  const [status, setStatus] = useUrlState<string>("status", "")
  const [pageText, setPage] = useUrlState<string>("page", "1")
  const page = Math.max(1, Number.parseInt(pageText, 10) || 1)
  const [search, setSearch] = useState(q)
  useEffect(() => {
    const timer = setTimeout(() => setSearch(q), 300)
    return () => clearTimeout(timer)
  }, [q])
  const size = 50
  const query = useQuery({
    queryKey: ["ops-merchants", filters.start_date, filters.end_date, filters.merchant_category, search, status, page],
    queryFn: ({ signal }) => api.merchantDirectory(filters, signal, {
      q: search, status, limit: size, offset: (page - 1) * size,
    }),
    placeholderData: keepPreviousData,
  })
  const exporter = useMutation({
    mutationFn: () => api.merchantExport(filters, { q: search, status }),
    onSuccess: ({ blob, filename }) => {
      const url = URL.createObjectURL(blob)
      const link = document.createElement("a")
      link.href = url
      link.download = filename
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    },
    onError: () => toast.error("Merchant export failed"),
  })
  const d = query.data
  const items = d?.items ?? []
  const total = d?.total ?? 0
  const first = d?.days[0]
  const last = d?.days[d.days.length - 1]
  return (
    <>
      <PageHeader title="Merchants" description="Every merchant's health at a glance: 100 means it behaves exactly as usual. The least healthy merchants come first.">
        <FilterBar context={d?.context} hide={["merchant_id", "payment_channel", "transaction_status", "source_split"]} />
      </PageHeader>
      <StaleBanner query={query} />
      {d && (
        <section className="grid grid-cols-2 gap-3 md:grid-cols-4">
          {STATUSES.map((s) => {
            const active = status === s
            return (
              <button
                key={s}
                type="button"
                onClick={() => setStatus(active ? null : s, { resetPage: true })}
                aria-pressed={active}
                className={cn("flex items-center gap-3 rounded-xl bg-tile p-3.5 text-left transition hover:ring-1 hover:ring-border", active && "ring-2 ring-foreground/60")}
              >
                <span className="size-3 rounded-full" style={{ background: HEALTH_COLOR[s] }} />
                <span className="flex flex-col">
                  <span className="text-[0.7rem] font-semibold tracking-[0.08em] text-muted-foreground uppercase">{s}</span>
                  <span className="text-xl font-bold tabular-nums">{d.counts[s as keyof typeof d.counts] ?? 0}</span>
                </span>
              </button>
            )
          })}
        </section>
      )}
      <Card>
        <CardContent className="flex flex-col gap-4">
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative w-full max-w-xs">
              <SearchIcon className="absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
              <Input value={q} onChange={(e) => setQ(e.target.value || null, { resetPage: true })} placeholder="Search merchant or category" className="pl-8" aria-label="Search merchants" />
            </div>
            {(q || status) && (
              <Button variant="ghost" size="sm" onClick={() => (setQ(null), setStatus(null))}>
                <XIcon data-icon="inline-start" />
                Clear
              </Button>
            )}
            <span className="ml-auto text-sm text-muted-foreground">{fmtInt(total)} merchants</span>
            <ExportButton disabled={!total || exporter.isPending} onClick={() => exporter.mutate()} label="Export matches" />
          </div>
          {query.isPending ? (
            <TableSkeleton />
          ) : query.isError && !d ? (
            <ErrorState error={query.error} onRetry={() => query.refetch()} />
          ) : items.length === 0 ? (
            <EmptyState icon={StoreIcon} title="No merchants match" description="Try another search or status." />
          ) : (
            <>
              <div className="overflow-x-auto rounded-lg border">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-4">Health</TableHead>
                    <TableHead>Merchant</TableHead>
                    <TableHead>
                      Daily transactions{" "}
                      {first && last && (
                        <span className="font-normal text-muted-foreground">
                          ({format(parseISO(first), "d MMM")} – {format(parseISO(last), "d MMM")})
                        </span>
                      )}
                    </TableHead>
                    <TableHead className="text-right">Transactions</TableHead>
                    <TableHead className="text-right">Accepted value</TableHead>
                    <TableHead className="text-right">Unusual days</TableHead>
                    <TableHead>Latest problem</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {items.map((m) => (
                    <TableRow key={m.merchant_id} {...rowProps(() => navigate(link(`/merchants/${encodeURIComponent(m.merchant_id)}`)))}>
                      <TableCell className="pl-4">
                        <HealthRing value={m.health} status={m.status} />
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-col">
                          <span className="font-medium">{m.merchant_id}</span>
                          <span className="text-xs text-muted-foreground">{m.category}</span>
                          <span className="mt-0.5 inline-flex items-center gap-1 text-xs" style={{ color: HEALTH_COLOR[m.status] }}>
                            <HeartPulseIcon className="size-3" />
                            {m.status}
                          </span>
                        </div>
                      </TableCell>
                      <TableCell>
                        <Sparkline values={m.spark} flagged={m.spark_flagged} />
                      </TableCell>
                      <TableCell className="text-right font-mono tabular-nums">{fmtInt(m.transactions)}</TableCell>
                      <TableCell className="text-right font-mono tabular-nums">{fmtMoney(m.accepted_value)}</TableCell>
                      <TableCell className="text-right font-mono tabular-nums">{m.anomaly_days ? fmtInt(m.anomaly_days) : <span className="text-muted-foreground">0</span>}</TableCell>
                      <TableCell className="text-sm">
                        {m.last_flagged ? (
                          <div className="flex flex-col">
                            <span>{m.worst_type}</span>
                            <span className="text-xs text-muted-foreground">last on {fmtDate(m.last_flagged)}</span>
                          </div>
                        ) : (
                          <span className="text-muted-foreground">None</span>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
              </div>
              <Pager total={total} page={page} pageSize={size} onPage={(p) => setPage(String(p))} />
            </>
          )}
        </CardContent>
      </Card>
    </>
  )
}
