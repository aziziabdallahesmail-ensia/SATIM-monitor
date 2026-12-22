// Charts shared by the operator screens that read the AI engine's results.
// Actual activity = slot 1; the engine's expected level = muted dashed line inside its
// normal band (expected ± 2σ); flagged days = red dots (status colour, with a legend label).

import { format, parseISO } from "date-fns"
import { Area, Bar, CartesianGrid, ComposedChart, Line, ReferenceLine, XAxis, YAxis } from "recharts"

import { prefersReducedMotion } from "@/components/motion"
import { ChartContainer, ChartTooltip, ChartTooltipContent, type ChartConfig } from "@/components/ui/chart"
import { fmtCompact, fmtInt } from "@/lib/format"
import { cn } from "cn"

const ACTUAL = "var(--chart-1)"
const EXPECTED = "var(--muted-foreground)"
const FLAG = "var(--status-critical)"

export interface ExpectedPoint {
  date: string
  actual: number | null
  expected: number | null
  low: number | null
  high: number | null
  flagged: boolean
  holiday?: string | null
  note?: string | null
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex w-full items-center justify-between gap-4">
      <span className="text-muted-foreground">{label}</span>
      <span className="font-mono font-medium text-foreground tabular-nums">{value}</span>
    </div>
  )
}

export function ExpectedLegend({ flaggedLabel = "Flagged day" }: { flaggedLabel?: string }) {
  return (
    <div className="flex flex-wrap items-center gap-4 text-xs text-muted-foreground">
      <span className="inline-flex items-center gap-1.5">
        <span className="w-4 border-t-2" style={{ borderColor: ACTUAL }} />
        Actual
      </span>
      <span className="inline-flex items-center gap-1.5">
        <span className="w-4 border-t-2 border-dashed" style={{ borderColor: EXPECTED }} />
        Expected
      </span>
      <span className="inline-flex items-center gap-1.5">
        <span className="h-2.5 w-4 rounded-sm bg-foreground/10" />
        Normal range
      </span>
      <span className="inline-flex items-center gap-1.5">
        <span className="size-2.5 rounded-full" style={{ background: FLAG }} />
        {flaggedLabel}
      </span>
    </div>
  )
}

/** Observed activity against the engine's expected level and normal band. */
export function ExpectedChart({ points, onPointClick, className = "h-72 w-full", flaggedLabel = "Flagged day", hourly = false }: { points: ExpectedPoint[]; onPointClick?: (p: ExpectedPoint) => void; className?: string; flaggedLabel?: string; hourly?: boolean }) {
  const rows = points.map((p) => ({ ...p, band: p.low !== null && p.high !== null ? [p.low, p.high] : null, dot: p.flagged ? p.actual : null }))
  const config = {
    actual: { label: "Actual", color: ACTUAL },
    expected: { label: "Expected", color: EXPECTED },
    band: { label: "Normal range", color: EXPECTED },
    dot: { label: flaggedLabel, color: FLAG },
  } satisfies ChartConfig
  const reduced = prefersReducedMotion()
  return (
    <ChartContainer config={config} className={cn("aspect-auto", className)}>
      <ComposedChart
        data={rows}
        margin={{ left: 4, right: 12, top: 12 }}
        accessibilityLayer
        onClick={(state) => {
          const idx = typeof state?.activeTooltipIndex === "number" ? state.activeTooltipIndex : Number(state?.activeTooltipIndex)
          const p = Number.isFinite(idx) ? points[idx] : undefined
          if (p && onPointClick) onPointClick(p)
        }}
      >
        <defs>
          <linearGradient id="ops-actual" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={ACTUAL} stopOpacity={0.25} />
            <stop offset="100%" stopColor={ACTUAL} stopOpacity={0} />
          </linearGradient>
        </defs>
        <CartesianGrid vertical={false} strokeOpacity={0.5} />
        <XAxis dataKey="date" tickLine={false} axisLine={false} tickMargin={8} minTickGap={24} tickFormatter={(v: string) => hourly ? v : format(parseISO(v), "d MMM")} />
        <YAxis tickLine={false} axisLine={false} width={44} tickFormatter={(v: number) => fmtCompact(v)} />
        {points
          .filter((p) => p.holiday)
          .map((p) => (
            <ReferenceLine key={p.date} x={p.date} stroke="var(--status-warning)" strokeDasharray="3 3" label={{ value: p.holiday ?? "", position: "insideTop", fill: "var(--muted-foreground)", fontSize: 10 }} />
          ))}
        <ChartTooltip
          content={
            <ChartTooltipContent
              hideIndicator
              labelFormatter={(_, payload) => {
                const p = payload?.[0]?.payload as ExpectedPoint | undefined
                return p ? `${hourly ? p.date : format(parseISO(p.date), "EEEE d MMM yyyy")}${p.holiday ? ` · ${p.holiday}` : ""}` : ""
              }}
              formatter={(value, name, item) => {
                const p = item.payload as ExpectedPoint
                if (name === "actual") return <Row label="Actual" value={fmtInt(value as number)} />
                if (name === "expected") return <Row label="Expected" value={fmtInt(value as number)} />
                if (name === "band") {
                  const [lo, hi] = value as unknown as [number, number]
                  return <Row label="Normal range" value={`${fmtInt(lo)} – ${fmtInt(hi)}`} />
                }
                if (name === "dot") return <Row label={flaggedLabel} value={p.note ?? "yes"} />
                return null
              }}
            />
          }
        />
        <Area dataKey="band" type="monotone" stroke="none" fill="var(--foreground)" fillOpacity={0.08} isAnimationActive={!reduced} />
        <Area dataKey="actual" type="monotone" stroke="none" fill="url(#ops-actual)" isAnimationActive={false} tooltipType="none" />
        <Line dataKey="expected" type="monotone" stroke={EXPECTED} strokeWidth={1.5} strokeDasharray="5 4" dot={false} isAnimationActive={!reduced} />
        <Line dataKey="actual" type="monotone" stroke={ACTUAL} strokeWidth={2.25} dot={false} activeDot={{ r: 5 }} isAnimationActive={!reduced} />
        <Line dataKey="dot" stroke="none" dot={{ r: 5, fill: FLAG, stroke: "var(--card)", strokeWidth: 2, cursor: onPointClick ? "pointer" : undefined }} activeDot={false} isAnimationActive={false} />
      </ComposedChart>
    </ChartContainer>
  )
}

/** One merchant-day hour by hour: payments stacked by outcome, with the merchant's typical day. */
export function HourByHourChart({ hours, className = "h-60 w-full" }: { hours: { hour: number; accepted: number; rejected: number; other: number; typical: number | null }[]; className?: string }) {
  const config = {
    accepted: { label: "Accepted", color: "var(--chart-1)" },
    rejected: { label: "Rejected", color: "var(--status-critical)" },
    other: { label: "Cancelled / refunded", color: "var(--muted-foreground)" },
    typical: { label: "Typical day", color: "var(--foreground)" },
  } satisfies ChartConfig
  const reduced = prefersReducedMotion()
  return (
    <ChartContainer config={config} className={cn("aspect-auto", className)}>
      <ComposedChart data={hours} margin={{ left: 4, right: 12, top: 8 }} accessibilityLayer>
        <CartesianGrid vertical={false} strokeOpacity={0.5} />
        <XAxis dataKey="hour" tickLine={false} axisLine={false} tickMargin={6} interval={2} tickFormatter={(h: number) => `${h}h`} />
        <YAxis tickLine={false} axisLine={false} width={32} allowDecimals={false} />
        <ChartTooltip
          content={
            <ChartTooltipContent
              labelFormatter={(_, payload) => {
                const h = payload?.[0]?.payload?.hour as number | undefined
                return h === undefined ? "" : `${String(h).padStart(2, "0")}:00–${String(h).padStart(2, "0")}:59`
              }}
            />
          }
        />
        <Bar dataKey="accepted" stackId="a" fill="var(--color-accepted)" isAnimationActive={!reduced} />
        <Bar dataKey="rejected" stackId="a" fill="var(--color-rejected)" isAnimationActive={!reduced} />
        <Bar dataKey="other" stackId="a" fill="var(--color-other)" fillOpacity={0.6} radius={[3, 3, 0, 0]} isAnimationActive={!reduced} />
        <Line dataKey="typical" type="monotone" stroke="var(--color-typical)" strokeWidth={1.5} strokeDasharray="5 4" dot={false} isAnimationActive={!reduced} />
      </ComposedChart>
    </ChartContainer>
  )
}

export function HourLegend() {
  return (
    <div className="flex flex-wrap items-center gap-4 text-xs text-muted-foreground">
      <span className="inline-flex items-center gap-1.5">
        <span className="size-2.5 rounded-sm" style={{ background: "var(--chart-1)" }} />
        Accepted
      </span>
      <span className="inline-flex items-center gap-1.5">
        <span className="size-2.5 rounded-sm" style={{ background: "var(--status-critical)" }} />
        Rejected
      </span>
      <span className="inline-flex items-center gap-1.5">
        <span className="size-2.5 rounded-sm bg-muted-foreground/60" />
        Cancelled / refunded
      </span>
      <span className="inline-flex items-center gap-1.5">
        <span className="w-4 border-t-2 border-dashed border-foreground" />
        Typical day (last 4 normal weeks)
      </span>
    </div>
  )
}
