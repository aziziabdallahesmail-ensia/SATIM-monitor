import { keepPreviousData, useQuery } from "@tanstack/react-query"
import { CpuIcon, SirenIcon } from "lucide-react"
import { useNavigate } from "react-router"

import { PageHeader } from "@/components/app-shell"
import { IntradayPanel } from "@/components/intraday-panel"
import {
  AnomalyTypeBadge,
  CriticalityBadge,
  ScoreMeter,
} from "@/components/badges"
import { FilterBar } from "@/components/filter-bar"
import { DetectionFreshness } from "@/components/detection-freshness"
import {
  EmptyState,
  ErrorState,
  StaleBanner,
  TableSkeleton,
} from "@/components/states"
import { downloadCsv, ExportButton, Pager, rowProps, ShowMore, useShowMore } from "@/components/table-tools"
import { Badge } from "@/components/ui/badge"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { useApi } from "@/lib/auth"
import { useFilterLink, useFilters, useUrlState } from "@/lib/filters"
import {
  ANOMALY_TYPE_HINT,
  ANOMALY_TYPE_LABEL,
  CRITICALITY_ORDER,
  fmtDate,
  fmtInt,
  fmtMoney,
  fmtPercent,
} from "@/lib/format"
import type { AnomalyType, Criticality } from "@/lib/types"

const ALL = "__all__"
const TYPES = Object.keys(ANOMALY_TYPE_LABEL) as AnomalyType[]

/** B1 taxonomy reference shown while detection is not connected (and as a legend). */
function TaxonomyCard() {
  return (
    <Card>
      <CardHeader>
        <CardTitle>What the platform watches for</CardTitle>
        <CardDescription>
          Operational anomaly types (never a judgement on cardholders or
          merchants)
        </CardDescription>
      </CardHeader>
      <CardContent className="px-0">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="pl-4">Type</TableHead>
              <TableHead className="pr-4">Meaning for operators</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {TYPES.map((type) => (
              <TableRow key={type}>
                <TableCell className="pl-4">
                  <AnomalyTypeBadge value={type} />
                </TableCell>
                <TableCell className="pr-4 whitespace-normal">
                  {ANOMALY_TYPE_HINT[type]}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  )
}

export function AnomaliesPage() {
  const api = useApi()
  const navigate = useNavigate()
  const link = useFilterLink()
  const { filters } = useFilters()
  const [type, setType] = useUrlState<string>("type", "")
  const [criticality, setCriticality] = useUrlState<string>("criticality", "")
  const [pageText, setPage] = useUrlState<string>("page", "1")
  const page = Math.max(1, Number(pageText) || 1)
  const size = 50
  // engine period (default: whole dataset, or the chosen split's period) shared with the Overview, so both screens agree
  const ctx = useQuery({
    queryKey: ["ops-overview", filters],
    queryFn: ({ signal }) => api.overview(filters, signal),
    placeholderData: keepPreviousData,
  })
  const period = ctx.data?.context.filters
  const scoped = period ? { ...filters, start_date: period.start_date ?? undefined, end_date: period.end_date ?? undefined } : filters

  const exportAll = async () => {
    const options = { anomaly_type: type || null, criticality: criticality || null, limit: 200 }
    const all = await api.anomalies(scoped, { ...options, offset: 0 })
    for (let offset = options.limit; offset < (all.total ?? 0); offset += options.limit) {
      const more = await api.anomalies(scoped, { ...options, offset })
      all.items.push(...more.items)
    }
    downloadCsv(
      "anomalies.csv",
      all.items.map((a) => ({
        anomaly_id: a.id,
        merchant_id: a.merchant_id,
        category: a.merchant_category,
        start_date: a.period.start_date,
        end_date: a.period.end_date,
        days: a.days,
        type: ANOMALY_TYPE_LABEL[a.anomaly_type],
        type_confidence: a.type_confidence,
        also_resembles: a.type_runner_up ? ANOMALY_TYPE_LABEL[a.type_runner_up] : "",
        criticality: a.criticality,
        score: a.score,
        estimated_impact_dzd: a.impact_dzd,
        owner_team: a.owner,
        what_happened: a.headline,
      }))
    )
  }

  const query = useQuery({
    enabled: Boolean(period) || ctx.isError,
    queryKey: [
      "anomalies",
      scoped,
      type || null,
      criticality || null,
      page,
      size,
    ],
    queryFn: ({ signal }) =>
      api.anomalies(
        scoped,
        {
          anomaly_type: type || null,
          criticality: criticality || null,
          limit: size,
          offset: (page - 1) * size,
        },
        signal
      ),
    placeholderData: keepPreviousData,
  })
  const data = query.data
  const unavailable = data?.availability === "not_configured"
  const items = [...(data?.items ?? [])].sort(
    (a, b) =>
      CRITICALITY_ORDER.indexOf(a.criticality) -
        CRITICALITY_ORDER.indexOf(b.criticality) || b.score - a.score
  )
  const reveal = useShowMore(items, JSON.stringify([scoped, type, criticality, page]))

  return (
    <>
      <PageHeader
        title="Anomalies"
        description="Unusual merchant activity detected by the AI engine, most critical first"
        actions={
          unavailable ? (
            <Badge variant="outline">Detection not connected</Badge>
          ) : data?.total != null ? (
            <Badge variant="secondary">{fmtInt(data.total)} detected</Badge>
          ) : null
        }
      >
        <div className="flex flex-wrap items-center gap-2">
          <FilterBar context={ctx.data?.context} hide={["transaction_status", "payment_channel", "source_split"]} />
          <Select
            items={[
              { value: ALL, label: "All types" },
              ...TYPES.map((t) => ({ value: t, label: ANOMALY_TYPE_LABEL[t] })),
            ]}
            value={type || ALL}
            onValueChange={(v) =>
              setType(!v || v === ALL ? null : String(v), { resetPage: true })
            }
          >
            <SelectTrigger
              size="sm"
              aria-label="Anomaly type"
              className="min-w-40"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent alignItemWithTrigger={false} align="start">
              <SelectItem value={ALL}>All types</SelectItem>
              {TYPES.map((t) => (
                <SelectItem key={t} value={t}>
                  {ANOMALY_TYPE_LABEL[t]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select
            items={[
              { value: ALL, label: "All criticalities" },
              ...CRITICALITY_ORDER.map((c) => ({
                value: c,
                label: c[0].toUpperCase() + c.slice(1),
              })),
            ]}
            value={criticality || ALL}
            onValueChange={(v) =>
              setCriticality(!v || v === ALL ? null : String(v), {
                resetPage: true,
              })
            }
          >
            <SelectTrigger
              size="sm"
              aria-label="Criticality"
              className="min-w-36"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent alignItemWithTrigger={false} align="start">
              <SelectItem value={ALL}>All criticalities</SelectItem>
              {CRITICALITY_ORDER.map((c: Criticality) => (
                <SelectItem key={c} value={c}>
                  {c[0].toUpperCase() + c.slice(1)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </PageHeader>

      <StaleBanner query={query} />
      <IntradayPanel filters={filters} />
      <DetectionFreshness />
      {query.isPending ? (
        <Card>
          <CardContent>
            <TableSkeleton />
          </CardContent>
        </Card>
      ) : query.isError && !data ? (
        <ErrorState error={query.error} onRetry={() => query.refetch()} />
      ) : unavailable ? (
        <>
          <Empty className="border border-dashed" role="status">
            <EmptyHeader>
              <EmptyMedia variant="icon">
                <CpuIcon />
              </EmptyMedia>
              <EmptyTitle>No confirmed results yet</EmptyTitle>
              <EmptyDescription>
                Same-day predictions appear in the intraday panel as they become available.
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
          <TaxonomyCard />
        </>
      ) : !items.length ? (
        <EmptyState
          icon={SirenIcon}
          title="No anomalies for these filters"
          description="Nothing unusual was detected. Try a wider period or other filters."
        />
      ) : (
        <Card>
          <CardContent className="flex flex-col gap-3">
            <div className="flex items-center justify-between gap-2">
              <p className="text-sm text-muted-foreground">Impact = estimated money at stake (lost or rejected payments) over the episode. Click a row for the full explanation.</p>
              <ExportButton onClick={() => void exportAll()} disabled={!items.length} />
            </div>
            <div
              className={
                query.isPlaceholderData
                  ? "opacity-60 transition-opacity"
                  : undefined
              }
            >
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Criticality</TableHead>
                    <TableHead>Merchant</TableHead>
                    <TableHead>Period</TableHead>
                    <TableHead>Type</TableHead>
                    <TableHead className="min-w-72">What happened · owner team</TableHead>
                    <TableHead className="text-right">Est. impact</TableHead>
                    <TableHead>Score</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {reveal.visible.map((a) => (
                    <TableRow
                      key={a.id}
                      {...rowProps(() =>
                        navigate(link(`/anomalies/${encodeURIComponent(a.id)}`))
                      )}
                      aria-label={`Open anomaly for ${a.merchant_id}`}
                    >
                      <TableCell>
                        <CriticalityBadge value={a.criticality} />
                      </TableCell>
                      <TableCell className="font-medium">
                        {a.merchant_id}
                      </TableCell>
                      <TableCell className="whitespace-nowrap">
                        {fmtDate(a.period.start_date)}
                        {a.period.end_date &&
                        a.period.end_date !== a.period.start_date
                          ? ` – ${fmtDate(a.period.end_date)}`
                          : ""}
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-col items-start gap-0.5">
                          <AnomalyTypeBadge value={a.anomaly_type} />
                          {a.type_confidence != null && (
                            <span className="text-xs text-muted-foreground tabular-nums">
                              {fmtPercent(a.type_confidence, 0)} sure
                              {a.type_runner_up ? ` · also ${ANOMALY_TYPE_LABEL[a.type_runner_up].toLowerCase()}` : ""}
                            </span>
                          )}
                        </div>
                      </TableCell>
                      <TableCell className="max-w-96 text-sm whitespace-normal">
                        <span className="line-clamp-2 text-muted-foreground">{a.headline ?? "—"}</span>
                        {a.owner && <span className="mt-0.5 block text-xs font-medium">→ {a.owner}</span>}
                      </TableCell>
                      <TableCell className="text-right font-mono whitespace-nowrap tabular-nums">{a.impact_dzd ? fmtMoney(a.impact_dzd) : "—"}</TableCell>
                      <TableCell>
                        <ScoreMeter score={a.score} />
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
            <ShowMore state={reveal} noun={data?.total != null && data.total > size ? "anomalies on this page" : "anomalies"} />
            {data?.total != null && data.total > size && (
              <Pager
                total={data.total}
                page={page}
                pageSize={size}
                onPage={(p) => setPage(String(p))}
              />
            )}
          </CardContent>
        </Card>
      )}
    </>
  )
}
