import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect, useRef } from "react"

import { useApi } from "@/lib/auth"
import type { LiveStatus } from "@/lib/types"

const ACTIVITY = ["ops-overview", "ops-merchants", "ops-merchant", "ops-root-cause",
  "transactions", "recent-transactions", "transaction", "transaction-context", "filters",
  "data-status", "day-hours", "merchant-profile"]
const DETECTION = ["ops-overview", "ops-merchants", "ops-merchant", "anomalies",
  "triage", "network-incidents", "transaction-detection", "ops-root-cause",
  "ops-value-case", "merchant-brief", "detection-status", "alert-status"]

export function useLiveStatus(interval: number | false = false, enabled = true) {
  const api = useApi()
  return useQuery({
    queryKey: ["live-status"],
    queryFn: ({ signal }) => api.liveStatus(signal),
    enabled,
    refetchInterval: interval,
    refetchIntervalInBackground: false,
    retry: false,
  })
}

export function useLiveRefresh(interval: number | false) {
  const query = useLiveStatus(interval)
  const client = useQueryClient()
  const previous = useRef<LiveStatus | undefined>(undefined)

  useEffect(() => {
    const next = query.data
    const last = previous.current
    previous.current = next
    if (!next || !last) return

    const keys = new Set<string>()
    if (next.ingestion.processed !== last.ingestion.processed ||
        next.ingestion.published !== last.ingestion.published) {
      ACTIVITY.forEach((key) => keys.add(key))
    }
    if (next.ingestion.received !== last.ingestion.received) {
      keys.add("data-status")
      keys.add("transaction")
    }
    if (
      next.intraday?.id !== last.intraday?.id ||
      next.intraday?.state !== last.intraday?.state ||
      next.intraday?.day !== last.intraday?.day
    ) {
      keys.add("intraday")
      keys.add("transaction-detection")
    }
    if (next.detection.run_id !== last.detection.run_id) {
      DETECTION.forEach((key) => keys.add(key))
    }
    if (next.detection.state !== last.detection.state || next.detection.target_cutoff !== last.detection.target_cutoff) {
      keys.add("detection-status")
      keys.add("transaction-detection")
    }
    if (next.ingestion.insights !== last.ingestion.insights) {
      for (const key of ["forecast", "anomaly-root-cause", "triage", "network-incidents", "merchant-brief"]) keys.add(key)
    }
    if (next.ingestion.profiling !== last.ingestion.profiling) {
      keys.add("profiling-clusters")
      keys.add("merchant-profile")
    }
    if (keys.size) {
      void client.invalidateQueries({ predicate: ({ queryKey }) => keys.has(String(queryKey[0])) })
    }
  }, [client, query.data])
}
