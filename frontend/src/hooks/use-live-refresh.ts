import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect, useRef, useState } from "react"

import { useApi } from "@/lib/auth"
import type { LiveStatus } from "@/lib/types"

const ACTIVITY = ["live-metrics", "ops-context", "ops-overview", "ops-merchants", "ops-merchant", "ops-root-cause",
  "transactions", "recent-transactions", "transaction", "transaction-context", "filters",
  "data-status", "day-hours", "merchant-profile"]
const DETECTION = ["ops-context", "ops-overview", "ops-merchants", "ops-merchant", "anomalies",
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

export function useLiveRefresh(interval: number | "live" | false) {
  const api = useApi()
  const client = useQueryClient()
  const [fallback, setFallback] = useState(false)
  const isLive = interval === "live"
  const query = useLiveStatus(isLive ? (fallback ? 2000 : false) : interval)

  useEffect(() => {
    if (!isLive) return
    let request: AbortController | undefined
    let retry: ReturnType<typeof setTimeout> | undefined
    let failures = 0

    const connect = async () => {
      if (document.hidden) return
      request = new AbortController()
      const { signal } = request
      let heartbeat: ReturnType<typeof setTimeout> | undefined
      const resetHeartbeat = () => {
        clearTimeout(heartbeat)
        heartbeat = setTimeout(() => request?.abort("timeout"), 35_000)
      }
      try {
        resetHeartbeat()
        const response = await api.liveEvents(signal)
        if (!response.body || !response.headers.get("Content-Type")?.includes("text/event-stream")) {
          throw new Error("Live stream unavailable")
        }
        const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
        let buffer = ""
        for (;;) {
          const { done, value } = await reader.read()
          if (done) break
          if (signal.aborted) return
          resetHeartbeat()
          buffer += value
          let boundary = buffer.indexOf("\n\n")
          while (boundary !== -1) {
            const line = buffer.slice(0, boundary)
            buffer = buffer.slice(boundary + 2)
            if (line.startsWith("data: ")) {
              client.setQueryData<LiveStatus>(["live-status"], JSON.parse(line.slice(6)))
              failures = 0
              setFallback(false)
            }
            boundary = buffer.indexOf("\n\n")
          }
        }
      } catch {
        // Reconnect below. The shared API helper handles expired credentials.
      } finally {
        clearTimeout(heartbeat)
      }
      if (signal.aborted && signal.reason !== "timeout") return
      request?.abort()
      failures += 1
      if (failures >= 2) setFallback(true)
      retry = setTimeout(() => void connect(), Math.min(30_000, 1000 * 2 ** failures))
    }

    const stop = () => {
      request?.abort()
      clearTimeout(retry)
    }
    const visibility = () => {
      stop()
      if (!document.hidden) void connect()
    }
    document.addEventListener("visibilitychange", visibility)
    void connect()
    return () => {
      stop()
      document.removeEventListener("visibilitychange", visibility)
    }
  }, [api, client, isLive])

  const previous = useRef<LiveStatus | undefined>(undefined)
  const queued = useRef(new Set<string>())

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
      const cache = client.getQueryCache()
      const waiting = cache.findAll({ type: "active", predicate: (q) => keys.has(String(q.queryKey[0])) })
      const queuedHashes = queued.current
      for (const active of waiting) {
        if (active.state.fetchStatus === "fetching" && active.promise) {
          if (queuedHashes.has(active.queryHash)) continue
          queuedHashes.add(active.queryHash)
          const refresh = () => {
            queuedHashes.delete(active.queryHash)
            if (cache.get(active.queryHash) === active && active.isActive()) {
              void client.invalidateQueries({ queryKey: active.queryKey, exact: true }, { cancelRefetch: false })
            }
          }
          void active.promise.then(refresh, refresh)
        } else {
          void client.invalidateQueries({ queryKey: active.queryKey, exact: true }, { cancelRefetch: false })
        }
      }
    }
  }, [client, query.data])
}
