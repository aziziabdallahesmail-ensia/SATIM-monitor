import { useIsFetching, useQuery, useQueryClient } from "@tanstack/react-query"
import { CheckIcon, ClockAlertIcon, DatabaseIcon, LoaderIcon, RefreshCwIcon, TimerIcon } from "lucide-react"
import * as React from "react"
import { toast } from "sonner"

import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { PulseLine } from "@/components/motion"
import { useApi } from "@/lib/auth"
import { useFilters } from "@/lib/filters"
import { useLiveRefresh } from "@/hooks/use-live-refresh"
import { fmtDateTime, fmtRelative } from "@/lib/format"
import type { FreshnessState } from "@/lib/types"
import { cn } from "cn"

const STATE: Record<FreshnessState, { label: string; color: string; icon: React.ComponentType<{ className?: string }>; help: string }> = {
  current: {
    label: "Live",
    color: "var(--status-good)",
    icon: CheckIcon,
    help: "The processing worker is running and all received transactions are processed.",
  },
  catching_up: {
    label: "Catching up",
    color: "var(--status-warning)",
    icon: LoaderIcon,
    help: "Transactions are still being cleaned and published. Totals may grow over the next minutes.",
  },
  stale: {
    label: "Stale",
    color: "var(--status-serious)",
    icon: ClockAlertIcon,
    help: "The processing worker has not reported for more than 30 seconds. New transactions may not appear.",
  },
  empty: {
    label: "No data",
    color: "var(--muted-foreground)",
    icon: DatabaseIcon,
    help: "No processed transactions yet. The initial import may still be running.",
  },
}

const AUTO_KEY = "satim.auto-refresh"
export const AUTO_REFRESH_OPTIONS = [
  { value: "0", label: "Off" },
  { value: "live", label: "Live" },
  { value: "30000", label: "Every 30 s" },
  { value: "60000", label: "Every minute" },
  { value: "300000", label: "Every 5 min" },
]

function readAuto() {
  try {
    const stored = localStorage.getItem(AUTO_KEY)
    return !stored || stored === "2000" ? "live" : stored
  } catch {
    return "live"
  }
}

function useAutoRefresh() {
  const [interval, setIntervalValue] = React.useState(readAuto)
  useLiveRefresh(interval === "live" ? "live" : Number(interval) || false)
  React.useEffect(() => {
    try {
      localStorage.setItem(AUTO_KEY, interval)
    } catch {
      // The current selection still applies.
    }
  }, [interval])
  return [interval, setIntervalValue] as const
}

export function FreshnessIndicator() {
  const api = useApi()
  const { filters } = useFilters()
  const query = useQuery({
    queryKey: ["data-status", filters],
    queryFn: ({ signal }) => api.dataStatus(filters, signal),
    refetchInterval: 30_000,
  })
  const freshness = query.data?.freshness
  if (query.isError && !query.data) {
    return (
      <Badge variant="destructive" className="gap-1">
        <ClockAlertIcon />
        Backend unreachable
      </Badge>
    )
  }
  if (!freshness) return <Badge variant="outline">Checking data…</Badge>
  const state = STATE[freshness.state]
  const Icon = state.icon
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Badge variant="outline" className="h-9 cursor-help gap-2 rounded-full bg-card px-3 text-[0.8rem]" aria-label={`Data freshness: ${state.label}`}>
            <span className="relative flex size-2.5" aria-hidden>
              {(freshness.state === "current" || freshness.state === "catching_up") && (
                <span className="animate-ping-soft absolute inline-flex size-full rounded-full" style={{ background: state.color }} />
              )}
              <span className="relative inline-flex size-2.5 rounded-full" style={{ background: state.color }} />
            </span>
            <span className="font-semibold">{state.label}</span>
            <span className="hidden sm:inline-flex">
              <PulseLine color={state.color} active={freshness.state === "current" || freshness.state === "catching_up"} />
            </span>
            <Icon className={cn("sm:hidden", freshness.state === "catching_up" && "animate-spin")} />
            <span className="hidden text-muted-foreground lg:inline">
              · processed {fmtRelative(freshness.last_processed_at)}
            </span>
          </Badge>
        }
      />
      <TooltipContent className="max-w-80">
        <div className="flex flex-col gap-1">
          <p>{state.help}</p>
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs opacity-90">
            <dt>Latest transaction</dt>
            <dd>{fmtDateTime(freshness.latest_transaction_at)}</dd>
            <dt>Last processed</dt>
            <dd>{fmtDateTime(freshness.last_processed_at)}</dd>
            <dt>Last published</dt>
            <dd>{fmtDateTime(freshness.last_published_at)}</dd>
            <dt>Worker heartbeat</dt>
            <dd>{fmtDateTime(freshness.worker_heartbeat_at)}</dd>
            <dt>Screen updated</dt>
            <dd>{fmtRelative(query.dataUpdatedAt)}</dd>
          </dl>
        </div>
      </TooltipContent>
    </Tooltip>
  )
}

export function RefreshControls() {
  const queryClient = useQueryClient()
  const fetching = useIsFetching()
  const [interval, setIntervalValue] = useAutoRefresh()
  const refresh = async () => {
    await queryClient.invalidateQueries()
    const failed = queryClient.getQueryCache().findAll({ type: "active" }).some((q) => q.state.status === "error")
    if (failed) toast.error("Some panels could not be refreshed")
    else toast.success("Data refreshed")
  }
  const label = AUTO_REFRESH_OPTIONS.find((o) => o.value === interval)?.label ?? "Off"
  return (
    <div className="flex items-center">
      <Button variant="outline" className="h-9 rounded-r-none" onClick={refresh} aria-label="Refresh data">
        <RefreshCwIcon data-icon="inline-start" className={fetching > 0 ? "animate-spin" : undefined} />
        <span className="hidden sm:inline">Refresh</span>
      </Button>
      <DropdownMenu>
        <DropdownMenuTrigger
          render={
            <Button variant="outline" className="-ml-px h-9 rounded-l-none" aria-label={`Auto-refresh: ${label}`}>
              <TimerIcon />
              <span className="hidden text-xs text-muted-foreground md:inline">{interval === "0" ? "Auto off" : label}</span>
            </Button>
          }
        />
        <DropdownMenuContent align="end" className="w-44">
          <DropdownMenuGroup>
            <DropdownMenuLabel>Auto-refresh</DropdownMenuLabel>
            <DropdownMenuRadioGroup value={interval} onValueChange={(v) => setIntervalValue(String(v))}>
              {AUTO_REFRESH_OPTIONS.map((option) => (
                <DropdownMenuRadioItem key={option.value} value={option.value}>
                  {option.label}
                </DropdownMenuRadioItem>
              ))}
            </DropdownMenuRadioGroup>
          </DropdownMenuGroup>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  )
}
