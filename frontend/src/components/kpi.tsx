import { ArrowDownRightIcon, ArrowUpRightIcon, MinusIcon } from "lucide-react"
import type * as React from "react"

import { CountUp, GlowCard } from "@/components/motion"
import { Card, CardContent, CardHeader } from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { fmtChange } from "@/lib/format"
import { cn } from "cn"

/**
 * Delta pill. `goodDirection` says whether an increase is good ("up"), bad
 * ("down", e.g. rejection rate) or neutral. Icon + sign, never color alone.
 */
export function Delta({
  change,
  goodDirection = "neutral",
  previous,
  className,
}: {
  change: number | null | undefined
  goodDirection?: "up" | "down" | "neutral"
  previous?: string
  className?: string
}) {
  const direction = change == null || Math.abs(change) < 0.05 ? "flat" : change > 0 ? "up" : "down"
  const good = direction !== "flat" && goodDirection !== "neutral" && direction === goodDirection
  const bad = direction !== "flat" && goodDirection !== "neutral" && direction !== goodDirection
  const Icon = direction === "up" ? ArrowUpRightIcon : direction === "down" ? ArrowDownRightIcon : MinusIcon
  return (
    <span
      className={cn(
        "inline-flex items-center gap-0.5 rounded-full px-2 py-0.5 text-xs font-semibold",
        good && "bg-[color-mix(in_oklch,var(--status-good)_16%,transparent)] text-[color:var(--status-good)]",
        bad && "bg-[color-mix(in_oklch,var(--status-critical)_16%,transparent)] text-[color:var(--status-critical)]",
        !good && !bad && "bg-foreground/8 text-muted-foreground",
        className
      )}
      title={previous ? `Compared with the previous period (${previous})` : "Compared with the previous period"}
    >
      <Icon className="size-3.5" aria-hidden />
      {fmtChange(change)}
    </span>
  )
}

/**
 * Delta props for a KPI card, or a note when the data has no earlier period of
 * equal length (a period starting with the data: historical, whole dataset).
 */
export function compareWith(
  comparison: { available: boolean; data_start: string | null } | null | undefined,
  change: number | null | undefined,
  previous: () => string,
  dataStart: (iso: string) => string
): { change?: number | null; previous?: string; note?: string } {
  if (comparison && !comparison.available)
    return { note: comparison.data_start ? `No earlier data to compare · data starts ${dataStart(comparison.data_start)}` : "No earlier data to compare" }
  return { change: change === null || change === undefined ? null : change * 100, previous: previous() }
}

/** A stat tile: label, big animated number, delta vs previous period. */
export function KpiCard({
  label,
  value,
  format,
  fullValue,
  change,
  previous,
  note,
  hint,
  goodDirection = "neutral",
  icon: Icon,
  index = 0,
}: {
  label: string
  value: number | null
  format: (v: number | null) => string
  /** Exact value shown on hover when the big number is abbreviated. */
  fullValue?: string
  change?: number | null
  previous?: string
  /** Shown instead of the delta when there is nothing to compare with. */
  note?: string
  hint?: string
  goodDirection?: "up" | "down" | "neutral"
  icon?: React.ComponentType<{ className?: string }>
  index?: number
}) {
  return (
    <GlowCard index={index} className="gap-3">
      <CardHeader className="flex items-center gap-2 text-sm text-muted-foreground">
        {Icon && (
          <span className="flex size-8 items-center justify-center rounded-lg bg-tile text-foreground">
            <Icon className="size-4" />
          </span>
        )}
        {hint ? (
          <Tooltip>
            <TooltipTrigger className="cursor-help font-medium decoration-dotted underline-offset-4 hover:underline">{label}</TooltipTrigger>
            <TooltipContent className="max-w-64">{hint}</TooltipContent>
          </Tooltip>
        ) : (
          <span className="font-medium">{label}</span>
        )}
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        <span className="text-[1.85rem] leading-none font-bold tracking-tight" title={fullValue}>
          <CountUp value={value} format={format} />
        </span>
        {change !== undefined && (
          <span className="flex items-center gap-2 text-xs whitespace-nowrap text-muted-foreground">
            <Delta change={change} goodDirection={goodDirection} previous={previous} />
            vs previous
          </span>
        )}
        {change === undefined && note && <span className="text-xs text-muted-foreground">{note}</span>}
      </CardContent>
    </GlowCard>
  )
}

export function KpiSkeleton({ count = 5 }: { count?: number }) {
  return (
    <>
      {Array.from({ length: count }).map((_, index) => (
        <Card key={index}>
          <CardHeader>
            <Skeleton className="h-5 w-28" />
          </CardHeader>
          <CardContent className="flex flex-col gap-2">
            <Skeleton className="h-8 w-36" />
            <Skeleton className="h-4 w-40" />
          </CardContent>
        </Card>
      ))}
    </>
  )
}
