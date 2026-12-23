import { useQuery } from "@tanstack/react-query"
import { Link } from "react-router"
import { useFilterLink } from "@/lib/filters"

import { StaleBanner } from "@/components/states"
import { Badge } from "@/components/ui/badge"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { useApi } from "@/lib/auth"
import { fmtDate, fmtDateTime, fmtInt, fmtPercent } from "@/lib/format"
import type { ActivityFilters, IntradayAssessment, IntradaySnapshot } from "@/lib/types"

const SIGNALS = {
  DROP_VOLUME: "Unusual drop in volume",
  SURGE_VOLUME: "Unusual surge in volume",
  SPIKE_DECLINED: "Unusual rejection rate",
}

const BASELINES = {
  recent_same_weekday: "Recent matching weekdays",
  extended_same_weekday: "Older matching weekdays",
  recent_day_type: "Recent workdays or weekend days",
}

function baseline(item: IntradayAssessment) {
  const count = `${fmtInt(item.reference_days)} comparable days`
  if (!item.baseline_source || !item.reference_start || !item.reference_end) {
    return count
  }
  return `${BASELINES[item.baseline_source]} · ${count} · ${fmtDate(item.reference_start)}–${fmtDate(item.reference_end)}`
}

function observation(item: IntradayAssessment) {
  if (item.state === "insufficient_history") return "Fewer than five comparable days."
  if (item.signal === "SPIKE_DECLINED") {
    const observed = item.count ? item.declined / item.count : null
    return `${fmtPercent(observed)} declined · ${fmtPercent(item.expected_rejection_rate)} expected`
  }
  return `${fmtInt(item.count)} transactions · ${fmtInt(item.expected_count)} expected`
}

function predictionStatus(data: IntradaySnapshot) {
  if (data.state === "stale") return "Scoring is stale. Showing the last available check."
  if (data.state === "ingestion_delayed") {
    return data.evaluated_through
      ? "Ingestion is delayed. Showing the last available check."
      : "Ingestion is delayed. Predictions will resume when processing catches up."
  }
  if (data.state === "waiting") return "Waiting for the next intraday check."
  return null
}

export function IntradayReadout({ data }: { data: IntradaySnapshot }) {
  const item = data.items[0]
  const status = predictionStatus(data)
  return (
    <div className="space-y-2 text-sm">
      <Badge variant="outline">Provisional · merchant activity</Badge>
      {status && <p className="text-muted-foreground">{status}</p>}
      {item && (
        <>
          <p className="font-medium">
            {item.signal ? SIGNALS[item.signal] : item.state === "insufficient_history"
              ? "Insufficient history" : "No unusual activity so far"}
          </p>
          <p className="text-muted-foreground">{observation(item)}</p>
          {item.state === "scored" && <p className="text-muted-foreground">{baseline(item)}</p>}
        </>
      )}
      {!item && !status && <p className="text-muted-foreground">No assessment for this merchant yet.</p>}
      {data.evaluated_through && (
        <p className="text-xs text-muted-foreground">Evaluated through {fmtDateTime(data.evaluated_through)} (Algiers)</p>
      )}
    </div>
  )
}

export function useIntraday(filters: ActivityFilters) {
  const api = useApi()
  return useQuery({
    queryKey: ["intraday", filters],
    queryFn: ({ signal }) => api.intraday(filters, signal),
  })
}

export function IntradayPanel({ filters }: { filters: ActivityFilters }) {
  const query = useIntraday(filters)
  const link = useFilterLink()
  const data = query.data
  if (!data && !query.isError) return null
  if (data?.state === "outside_period" || data?.state === "disabled") return null
  const signals = data?.items.filter((item) => item.signal) ?? []
  const insufficient = data?.items.filter((item) => item.state === "insufficient_history").length ?? 0
  const status = data && predictionStatus(data)
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          Intraday predictions <Badge variant="outline">Provisional</Badge>
        </CardTitle>
        <CardDescription>
          {data?.evaluated_through
            ? `Evaluated through ${fmtDateTime(data.evaluated_through)} (Algiers)`
            : "Merchant activity compared with the same time on comparable days."}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <StaleBanner query={query} />
        {!data && <p role="status" className="text-muted-foreground">Intraday predictions are unavailable.</p>}
        {status && <p role="status" className="text-muted-foreground">{status}</p>}
        {signals.length > 0 && (
          <ul className="max-h-72 divide-y overflow-y-auto">
            {signals.map((item) => (
              <li key={item.merchant_id} className="flex flex-wrap gap-x-3 gap-y-1 py-2">
                <Link className="font-semibold underline-offset-4 hover:underline" to={link(`/merchants/${encodeURIComponent(item.merchant_id)}`)}>
                  {item.merchant_id}
                </Link>
                {item.merchant_category && <span className="text-muted-foreground">{item.merchant_category}</span>}
                <span>{item.signal && SIGNALS[item.signal]}</span>
                <span className="text-muted-foreground">
                  {observation(item)} · {baseline(item)}
                </span>
              </li>
            ))}
          </ul>
        )}
        {data?.state === "current" && data.items.length > insufficient && !signals.length && (
          <p className="text-muted-foreground">No unusual activity among the merchants evaluated so far.</p>
        )}
        {data?.state === "current" && !data.items.length && (
          <p className="text-muted-foreground">No merchants in this view have activity or a usable baseline.</p>
        )}
        {data?.items.length ? (
          <p className="text-muted-foreground">{fmtInt(data.items.length - insufficient)} of {fmtInt(data.items.length)} merchants evaluated.</p>
        ) : null}
        {insufficient > 0 && (
          <p className="text-muted-foreground">{fmtInt(insufficient)} merchants have insufficient history.</p>
        )}
      </CardContent>
    </Card>
  )
}
