import { useQuery } from "@tanstack/react-query"
import { useState } from "react"
import { addDays, format, parseISO } from "date-fns"
import {
  ArrowLeftRightIcon,
  CpuIcon,
  LightbulbIcon,
  ChevronDownIcon,
  StoreIcon,
} from "lucide-react"
import { Link, useParams } from "react-router"

import { PageHeader } from "@/components/app-shell"
import { DetectionFreshness } from "@/components/detection-freshness"
import {
  AnomalyTypeBadge,
  CriticalityBadge,
  ScoreMeter,
} from "@/components/badges"
import { ExpectedChart, ExpectedLegend, HourByHourChart, HourLegend } from "@/components/ops-charts"
import { ErrorState } from "@/components/states"
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from "@/components/ui/breadcrumb"
import { RootCausePanel } from "@/components/root-cause"
import { TypePrediction } from "@/components/type-prediction"
import { EngineExplainability } from "@/components/xai"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { Skeleton } from "@/components/ui/skeleton"
import { ApiError } from "@/lib/api"
import { useApi } from "@/lib/auth"
import { useFilterLink, useScreenLink } from "@/lib/filters"
import { fmtDate } from "@/lib/format"

/** Which trend measure best illustrates an indicator name returned by the explainer. */

/** First sentence prominently; the rest of the engine's explanation on demand. */
function WhatHappened({ text }: { text: string }) {
  const [more, setMore] = useState(false)
  const cut = text.search(/\.\s/)
  const head = cut > 0 ? text.slice(0, cut + 1) : text
  const rest = cut > 0 ? text.slice(cut + 2) : ""
  return (
    <Card>
      <CardContent className="flex flex-col gap-2">
        <span className="flex items-center gap-2 text-[0.7rem] font-semibold tracking-[0.08em] text-muted-foreground uppercase">
          <LightbulbIcon className="size-3.5" />
          What happened
        </span>
        <p className="text-lg leading-snug font-semibold tracking-tight">{head}</p>
        {rest && (
          <>
            {more && <p className="text-sm leading-relaxed text-muted-foreground">{rest}</p>}
            <button type="button" className="self-start text-xs text-muted-foreground underline-offset-4 hover:text-foreground hover:underline" onClick={() => setMore((v) => !v)}>
              {more ? "Less" : "Full explanation"}
            </button>
          </>
        )}
      </CardContent>
    </Card>
  )
}

export function AnomalyDetailPage() {
  const { anomalyId = "" } = useParams()
  const api = useApi()
  const link = useFilterLink()
  const screen = useScreenLink()
  const anomaly = useQuery({
    queryKey: ["anomaly", anomalyId],
    queryFn: ({ signal }) => api.anomaly(anomalyId, signal),
    retry: false,
    refetchInterval: false,
  })
  const explanation = useQuery({
    queryKey: ["anomaly-explanation", anomalyId],
    queryFn: ({ signal }) => api.explanation(anomalyId, signal),
    enabled: anomaly.isSuccess,
    retry: false,
    refetchInterval: false,
  })
  const xai = useQuery({
    queryKey: ["anomaly-xai", anomalyId],
    queryFn: ({ signal }) =>
      api.anomalyXai(
        anomalyId,
        anomaly.data
          ? {
              merchant_id: anomaly.data.merchant_id,
              start: anomaly.data.period.start_date,
              end: anomaly.data.period.end_date,
            }
          : null,
        signal
      ),
    enabled: anomaly.isSuccess,
    retry: false,
    refetchInterval: false,
  })
  const rootCause = useQuery({
    queryKey: ["anomaly-root-cause", anomalyId],
    queryFn: ({ signal }) =>
      api.anomalyRootCause(
        anomalyId,
        anomaly.data ? { merchant_id: anomaly.data.merchant_id, start: anomaly.data.period.start_date, end: anomaly.data.period.end_date } : null,
        signal
      ),
    enabled: anomaly.isSuccess,
    retry: false,
    refetchInterval: false,
  })
  const [xaiDay, setXaiDay] = useState<string | null>(null)
  const [technical, setTechnical] = useState(false)
  const a = anomaly.data
  const e = explanation.data
  // Context window: two weeks either side of the anomalous period.
  const window =
    a?.period.start_date && a.period.end_date
      ? {
          merchant_id: a.merchant_id,
          start_date: format(
            addDays(parseISO(a.period.start_date), -14),
            "yyyy-MM-dd"
          ),
          end_date: format(
            addDays(parseISO(a.period.end_date), 7),
            "yyyy-MM-dd"
          ),
        }
      : null
  const ops = useQuery({
    queryKey: ["ops-merchant", window, anomalyId],
    queryFn: ({ signal }) => api.merchantOps(window!.merchant_id, window!, signal, anomalyId),
    enabled: Boolean(window),
    refetchInterval: false,
  })
  const hourDay = xaiDay ?? xai.data?.peak_date ?? a?.period.start_date ?? null
  const hours = useQuery({
    queryKey: ["day-hours", a?.merchant_id, hourDay, anomalyId],
    queryFn: ({ signal }) => api.dayHours(a!.merchant_id, hourDay!, signal, anomalyId),
    enabled: Boolean(a && hourDay),
    refetchInterval: false,
  })

  const crumbs = (
    <Breadcrumb>
      <BreadcrumbList>
        <BreadcrumbItem>
          <BreadcrumbLink render={<Link to={screen("/anomalies")} />}>
            Anomalies
          </BreadcrumbLink>
        </BreadcrumbItem>
        <BreadcrumbSeparator />
        <BreadcrumbItem>
          <BreadcrumbPage>
            {a
              ? `${a.merchant_id} · ${fmtDate(a.period.start_date)}`
              : anomalyId}
          </BreadcrumbPage>
        </BreadcrumbItem>
      </BreadcrumbList>
    </Breadcrumb>
  )

  if (anomaly.isPending) {
    return (
      <>
        {crumbs}
        <Skeleton className="h-10 w-72" />
        <Skeleton className="h-64 w-full" />
      </>
    )
  }

  if (anomaly.isError) {
    const unavailable =
      anomaly.error instanceof ApiError &&
      anomaly.error.code === "detection_unavailable"
    return (
      <>
        {crumbs}
        {unavailable ? (
          <Empty className="border border-dashed" role="status">
            <EmptyHeader>
              <EmptyMedia variant="icon">
                <CpuIcon />
              </EmptyMedia>
              <EmptyTitle>Explanation unavailable</EmptyTitle>
              <EmptyDescription>
                The anomaly detection engine is not connected yet, so there is
                no detection or explanation to show. This page will display the
                observed value versus the usual level, the main contributing
                factors, a plain-language explanation and the supporting
                transactions once it is.
              </EmptyDescription>
            </EmptyHeader>
            <EmptyContent>
              <Button
                variant="outline"
                size="sm"
                nativeButton={false}
                render={<Link to={screen("/anomalies")} />}
              >
                Back to anomalies
              </Button>
            </EmptyContent>
          </Empty>
        ) : (
          <ErrorState error={anomaly.error} onRetry={() => anomaly.refetch()} />
        )}
      </>
    )
  }

  const supporting = a
    ? link("/transactions", {
        merchant_id: a.merchant_id,
        start_date: a.period.start_date,
        end_date: a.period.end_date ?? a.period.start_date,
      })
    : "#"

  return (
    <>
      {crumbs}
      <PageHeader
        title={
          <span className="flex flex-wrap items-center gap-2">
            {a!.merchant_id}
            <CriticalityBadge value={a!.criticality} />
            <AnomalyTypeBadge value={a!.anomaly_type} />
          </span>
        }
        description={`${fmtDate(a!.period.start_date)}${a!.period.end_date && a!.period.end_date !== a!.period.start_date ? ` – ${fmtDate(a!.period.end_date)}` : ""}`}
        actions={
          <>
            <ScoreMeter score={a!.score} />
            <Button
              variant="outline"
              size="sm"
              nativeButton={false}
              render={
                <Link
                  to={link(`/merchants/${encodeURIComponent(a!.merchant_id)}`, {
                    merchant_id: null,
                  })}
                />
              }
            >
              <StoreIcon data-icon="inline-start" />
              Merchant
            </Button>
            <Button
              size="sm"
              nativeButton={false}
              render={<Link to={supporting} />}
            >
              <ArrowLeftRightIcon data-icon="inline-start" />
              Supporting transactions
            </Button>
          </>
        }
      />

      <DetectionFreshness />
      {a?.run_id && (
        <p className="mb-4 text-xs text-muted-foreground">
          Episode run {a.run_id.slice(0, 8)} · Evaluated through{" "}
          {a.cutoff ? fmtDate(a.cutoff) : "—"}
        </p>
      )}
      {explanation.isPending ? (
        <Skeleton className="h-48 w-full" />
      ) : explanation.isError ? (
        <ErrorState
          error={explanation.error}
          onRetry={() => explanation.refetch()}
        />
      ) : (
        e && (
          <>
            <WhatHappened text={e.explanation} />
            {a && <TypePrediction anomaly={a} />}
            {rootCause.data ? (
              <RootCausePanel data={rootCause.data} />
            ) : rootCause.isPending ? (
              <Skeleton className="h-72 w-full" />
            ) : null}
            <section className="grid grid-cols-1 gap-5 xl:grid-cols-2">
              <Card>
                <CardHeader>
                  <CardTitle>Merchant activity around the event</CardTitle>
                  <CardDescription>Two weeks before to one week after: actual transactions vs what this merchant normally does. Red dots are flagged days.</CardDescription>
                </CardHeader>
                <CardContent className="flex flex-col gap-3">
                  <ExpectedLegend />
                  {ops.isPending ? (
                    <Skeleton className="h-60 w-full" />
                  ) : ops.isError ? (
                    <ErrorState compact error={ops.error} onRetry={() => ops.refetch()} />
                  ) : (
                    ops.data && (
                      <ExpectedChart
                        className="h-60 w-full"
                        points={ops.data.daily.map((p) => ({ date: p.date, actual: p.actual, expected: p.expected, low: p.low, high: p.high, flagged: Boolean(p.flagged), holiday: p.holiday, note: p.signal }))}
                        onPointClick={(p) => setXaiDay(p.date)}
                      />
                    )
                  )}
                </CardContent>
              </Card>
              <Card>
                <CardHeader>
                  <CardTitle>Hour by hour{hourDay ? ` · ${format(parseISO(hourDay), "EEE d MMM")}` : ""}</CardTitle>
                  <CardDescription>That day's payments per hour by outcome, against the merchant's typical day. Click a day on the left chart to change it.</CardDescription>
                </CardHeader>
                <CardContent className="flex flex-col gap-3">
                  <HourLegend />
                  {hours.isPending ? (
                    <Skeleton className="h-60 w-full" />
                  ) : hours.isError ? (
                    <ErrorState compact error={hours.error} onRetry={() => hours.refetch()} />
                  ) : (
                    hours.data && <HourByHourChart hours={hours.data.hours} />
                  )}
                </CardContent>
              </Card>
            </section>
            <Button variant="ghost" size="sm" className="self-start" onClick={() => setTechnical((v) => !v)} aria-expanded={technical}>
              <ChevronDownIcon data-icon="inline-start" className={technical ? "rotate-180 transition-transform" : "transition-transform"} />
              {technical ? "Hide" : "Show"} technical details (engine scoring, normal ranges, decision rules)
            </Button>
            {technical &&
              (xai.isPending ? (
                <Skeleton className="h-64 w-full" />
              ) : xai.isError ? (
                <ErrorState compact error={xai.error} onRetry={() => xai.refetch()} />
              ) : (
                xai.data && <EngineExplainability data={xai.data} day={xaiDay ?? xai.data.peak_date} onDayChange={setXaiDay} />
              ))}
          </>
        )
      )}
    </>
  )
}
