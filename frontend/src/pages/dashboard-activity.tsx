import { useNavigate } from "react-router"
import { useFilterLink } from "@/lib/filters"
import { GlowCard } from "@/components/motion"
import { ExpectedChart, ExpectedLegend } from "@/components/ops-charts"
import { CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { fmtDateTime } from "@/lib/format"
import type { OverviewSummary } from "@/lib/ops-types"

export function NetworkExpected({ data }: { data: OverviewSummary }) {
  const hourly = data.hourly
  const navigate = useNavigate()
  const link = useFilterLink()
  return (
    <GlowCard index={6} className="xl:col-span-7">
      <CardHeader>
        <CardTitle>Network activity vs expected</CardTitle>
        <CardDescription>{hourly
          ? `Hourly transactions through the last evaluation at ${fmtDateTime(hourly.evaluated_through)} (Algiers)`
           : "Transactions per day. Gaps indicate days without observed network activity."}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {hourly
          ? <p className="text-xs text-muted-foreground">The latest hour may be incomplete. This chart compares {hourly.reference_days} recent matching weekdays.</p>
          : <ExpectedLegend flaggedLabel="3+ merchants flagged" />}
        <ExpectedChart
          className="h-64 w-full"
          flaggedLabel="Merchants flagged"
          hourly={Boolean(hourly)}
          onPointClick={hourly ? undefined : ({ date }) => navigate(link("/anomalies", { start_date: date, end_date: date }))}
          points={hourly ? hourly.hours.map(({ hour, actual, expected }) => ({
            date: `${String(hour).padStart(2, "0")}:00`, actual, expected, low: null, high: null, flagged: false,
          })) : data.daily.map((d) => ({ date: d.date, actual: d.actual, expected: d.expected, low: d.low, high: d.high, flagged: d.flagged_merchants >= 3, holiday: d.holiday, note: `${d.flagged_merchants}` }))}
        />
      </CardContent>
    </GlowCard>
  )
}

