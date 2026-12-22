import { useQuery } from "@tanstack/react-query"
import { CheckCircle2Icon, CircleAlertIcon, LoaderIcon } from "lucide-react"
import type * as React from "react"

import { PageHeader } from "@/components/app-shell"
import { ErrorState, StaleBanner } from "@/components/states"
import { Badge } from "@/components/ui/badge"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useApi } from "@/lib/auth"
import { fmtDateTime, fmtInt, fmtRelative, humanize } from "@/lib/format"

function Health({ ok, warn, label }: { ok: boolean; warn?: boolean; label: string }) {
  const Icon = ok ? CheckCircle2Icon : warn ? LoaderIcon : CircleAlertIcon
  const color = ok ? "var(--status-good)" : warn ? "var(--status-warning)" : "var(--status-critical)"
  return (
    <Badge variant="outline" className="gap-1">
      <Icon style={{ color }} aria-hidden />
      {label}
    </Badge>
  )
}

function Stat({ label, value, hint }: { label: string; value: React.ReactNode; hint?: string }) {
  return (
    <div className="flex flex-col gap-0.5 rounded-lg border p-3">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="font-mono text-lg font-semibold tabular-nums">{value}</span>
      {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
    </div>
  )
}

export function SystemPage() {
  const api = useApi()
  const status = useQuery({ queryKey: ["pipeline-status"], queryFn: ({ signal }) => api.pipelineStatus(signal), refetchInterval: 15_000 })
  const schema = useQuery({ queryKey: ["feature-schema"], queryFn: ({ signal }) => api.featureSchema(signal), staleTime: 300_000 })
  const s = status.data

  return (
    <>
      <PageHeader title="Pipeline status" description="Ingestion, cleaning and feature publication health (refreshes every 15 seconds)" />
      <StaleBanner query={status} />
      {status.isPending ? (
        <Skeleton className="h-48 w-full" />
      ) : status.isError && !s ? (
        <ErrorState error={status.error} onRetry={() => status.refetch()} />
      ) : (
        s && (
          <>
            <div className="flex flex-wrap gap-2">
              <Health ok={s.backfill_state === "caught_up"} warn label={s.backfill_state === "caught_up" ? "Backfill caught up" : "Backfill in progress"} />
              <Health ok={s.connector.state === "RUNNING"} label={`Change capture: ${s.connector.state ?? "unknown"}`} />
              <Health ok={s.consumer_lag.state === "available" && (s.consumer_lag.total ?? 0) === 0} warn={s.consumer_lag.state === "available"} label={`Kafka lag: ${s.consumer_lag.state === "available" ? fmtInt(s.consumer_lag.total) : "unavailable"}`} />
              <Health ok={Boolean(s.replication_slot.active)} warn={s.replication_slot.state !== "unavailable"} label={`Replication slot: ${s.replication_slot.active ? "active" : (s.replication_slot.state ?? "inactive")}`} />
              <Badge variant="secondary">Pipeline version {s.version}</Badge>
            </div>
            <section className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
              <Stat label="Source transactions" value={fmtInt(s.source_transactions)} />
              <Stat label="Clean transactions" value={fmtInt(s.cleaned_transactions)} hint="Canonical, de-duplicated" />
              <Stat label="Duplicates" value={fmtInt(s.records.duplicate ?? 0)} />
              <Stat label="Quarantined" value={fmtInt(s.records.quarantined ?? 0)} hint="Invalid required fields" />
              <Stat label="Pending publication" value={fmtInt(s.pending_publications)} />
              <Stat label="Labels ingested" value={`${fmtInt(s.ingested_labels)} / ${fmtInt(s.source_labels)}`} />
              <Stat label="Unprocessed source rows" value={fmtInt(s.unprocessed_source_transactions)} />
              <Stat label="Last completed detection" value={s.last_detection_seconds == null ? "—" : `${Math.round(s.last_detection_seconds)} s`} />
              <Stat label="Processing p95" value={s.processing_p95_ms != null ? `${Math.round(s.processing_p95_ms)} ms` : "—"} hint="Live events, last 1,000" />
            </section>
            {s.stored_bytes && (
              <Card>
                <CardHeader><CardTitle>Database storage</CardTitle></CardHeader>
                <CardContent className="grid grid-cols-2 gap-3 md:grid-cols-3">
                  {Object.entries(s.stored_bytes).map(([relation, bytes]) => (
                    <Stat key={relation} label={humanize(relation.split(".").at(-1) ?? relation)}
                      value={`${fmtInt(bytes / 1024 / 1024)} MiB`} />
                  ))}
                </CardContent>
              </Card>
            )}
            <Card>
              <CardHeader>
                <CardTitle>Processing workers</CardTitle>
              </CardHeader>
              <CardContent className="px-0">
                {s.workers.length ? (
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead className="pl-4">Consumer group</TableHead>
                        <TableHead>State</TableHead>
                        <TableHead>Heartbeat</TableHead>
                        <TableHead>Retries</TableHead>
                        <TableHead className="pr-4">Error</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {s.workers.map((w) => (
                        <TableRow key={w.consumer_group}>
                          <TableCell className="pl-4 font-mono text-xs">{w.consumer_group}</TableCell>
                          <TableCell>
                            <Health ok={w.state === "running"} warn={w.state === "retrying"} label={humanize(w.state)} />
                          </TableCell>
                          <TableCell title={fmtDateTime(w.heartbeat_at)}>{fmtRelative(w.heartbeat_at)}</TableCell>
                          <TableCell>{w.retry_count}</TableCell>
                          <TableCell className="pr-4">{w.error_code ?? "—"}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                ) : (
                  <p className="px-4 text-sm text-muted-foreground">No worker has reported yet.</p>
                )}
              </CardContent>
            </Card>
          </>
        )
      )}
      <Card>
        <CardHeader>
          <CardTitle>Feature schema</CardTitle>
          <CardDescription>
            {schema.data ? (
              <>
                Version {schema.data.version} · checksum <code className="text-xs">{schema.data.checksum.slice(0, 16)}…</code> · {schema.data.features.length} features
              </>
            ) : (
              "Frozen preprocessing artifact used by the pipeline"
            )}
          </CardDescription>
        </CardHeader>
        <CardContent>
          {schema.isPending ? (
            <Skeleton className="h-32 w-full" />
          ) : schema.isError ? (
            <ErrorState compact error={schema.error} onRetry={() => schema.refetch()} />
          ) : (
            schema.data && (
              <Tabs defaultValue="features">
                <TabsList>
                  <TabsTrigger value="features">Features</TabsTrigger>
                  <TabsTrigger value="categories">Category mapping</TabsTrigger>
                </TabsList>
                <TabsContent value="features">
                  <div className="grid grid-cols-1 gap-1 font-mono text-xs sm:grid-cols-2 lg:grid-cols-4">
                    {schema.data.features.map((f, index) => (
                      <div key={f.name} className="flex justify-between gap-2 rounded border px-2 py-1">
                        <span className="truncate">
                          <span className="text-muted-foreground">{index + 1}.</span> {f.name}
                        </span>
                        <span className="text-muted-foreground">{f.dtype}</span>
                      </div>
                    ))}
                  </div>
                </TabsContent>
                <TabsContent value="categories">
                  <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
                    {Object.entries(schema.data.category_mapping).map(([field, mapping]) => (
                      <div key={field}>
                        <h4 className="mb-1 text-sm font-medium">{humanize(field)}</h4>
                        <ul className="flex flex-col gap-0.5 text-xs">
                          {Object.entries(mapping).map(([category, column]) => (
                            <li key={column} className="flex justify-between gap-2">
                              <span>{category}</span>
                              <code className="text-muted-foreground">{column}</code>
                            </li>
                          ))}
                        </ul>
                      </div>
                    ))}
                  </div>
                </TabsContent>
              </Tabs>
            )
          )}
        </CardContent>
      </Card>
    </>
  )
}
