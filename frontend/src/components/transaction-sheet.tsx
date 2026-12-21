import { useQuery } from "@tanstack/react-query"
import { format, parseISO } from "date-fns"
import {
  ArrowLeftRightIcon,
  ChevronRightIcon,
  CopyIcon,
  StoreIcon,
} from "lucide-react"
import * as React from "react"
import { Link } from "react-router"

import { QualityFlags, StatusBadge } from "@/components/badges"
import { IntradayReadout } from "@/components/intraday-panel"
import { ResizeHandle, usePanelWidth } from "@/components/panel-resize"
import { ErrorState } from "@/components/states"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { Skeleton } from "@/components/ui/skeleton"
import { useApi } from "@/lib/auth"
import { SPLIT_LABEL } from "@/lib/filters"
import {
  displayKey,
  fmtAmount,
  fmtDate,
  fmtDateTime,
  fmtInt,
  fmtPercent,
  humanize,
} from "@/lib/format"
import type { ContextLevel } from "@/lib/types"

function Row({
  label,
  children,
}: {
  label: string
  children: React.ReactNode
}) {
  return (
    <div className="grid grid-cols-[9rem_1fr] items-start gap-2 py-1.5 text-sm">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  )
}

/* ------------------------------------------------------------------ */
/* Resizable width                                                     */
/* ------------------------------------------------------------------ */

const PANEL_SIZE = {
  storageKey: "satim.transaction-panel-width",
  defaultWidth: 560,
  minWidth: 380,
}

/* ------------------------------------------------------------------ */
/* Merchant context (all comparisons computed by the backend)          */
/* ------------------------------------------------------------------ */

function LevelNote({
  level,
  ratio,
}: {
  level: ContextLevel | null
  ratio?: number | null
}) {
  if (!level) return null
  if (level === "usual")
    return (
      <span className="text-sm text-muted-foreground">
        Within the usual range
      </span>
    )
  const text =
    ratio != null
      ? level === "higher"
        ? `${ratio.toFixed(1)}× higher than usual`
        : `${(1 / ratio).toFixed(1)}× lower than usual`
      : level === "higher"
        ? "Clearly above usual"
        : "Clearly below usual"
  return (
    <span
      className="text-sm font-semibold"
      style={{
        color:
          level === "higher"
            ? "var(--status-serious)"
            : "var(--status-warning)",
      }}
    >
      {text}
    </span>
  )
}

function Compare({
  label,
  value,
  usual,
  note,
}: {
  label: string
  value: string
  usual: string
  note?: React.ReactNode
}) {
  return (
    <div className="flex flex-col gap-1 rounded-xl bg-tile p-3.5">
      <span className="text-[0.7rem] font-semibold tracking-[0.08em] text-muted-foreground uppercase">
        {label}
      </span>
      <span className="text-lg font-bold tracking-tight">{value}</span>
      <span className="text-sm text-muted-foreground">usually {usual}</span>
      {note}
    </div>
  )
}

function MerchantContext({ id, amount }: { id: number; amount: string }) {
  const api = useApi()
  const query = useQuery({
    queryKey: ["transaction-context", id],
    queryFn: ({ signal }) => api.transactionContext(id, signal),
  })
  if (query.isPending) return <Skeleton className="h-40 w-full rounded-xl" />
  if (query.isError)
    return (
      <p className="text-sm text-muted-foreground">
        Merchant context is unavailable right now.
      </p>
    )
  const c = query.data
  if (!c.usual.transaction_count)
    return (
      <p className="text-sm text-muted-foreground">
        No activity in the {c.baseline_days} days before {fmtDate(c.day)}. This
        merchant may be newly onboarded, so there is no usual level to compare
        with yet.
      </p>
    )
  const day = format(parseISO(c.day), "d MMM")
  return (
    <div className="flex flex-col gap-3">
      <p className="text-sm text-muted-foreground">
        Usual level = this merchant&apos;s activity from{" "}
        {fmtDate(c.baseline_start)} to {fmtDate(c.baseline_end)} (the{" "}
        {c.baseline_days} days before).
      </p>
      <div className="grid grid-cols-1 gap-3 @xl/panel:grid-cols-3">
        <Compare
          label="This payment"
          value={fmtAmount(amount)}
          usual={`${fmtAmount(c.usual.average_amount)} on average`}
          note={<LevelNote level={c.amount_level} ratio={c.amount_ratio} />}
        />
        <Compare
          label={`Payments on ${day}`}
          value={fmtInt(c.same_day.transaction_count)}
          usual={`${c.usual_transactions_per_day?.toFixed(1) ?? "—"} per day`}
          note={<LevelNote level={c.volume_level} ratio={c.volume_ratio} />}
        />
        <Compare
          label={`Rejected on ${day}`}
          value={`${fmtPercent(c.same_day.declined_rate)} (${fmtInt(c.same_day.declined_count)})`}
          usual={fmtPercent(c.usual.declined_rate)}
          note={
            c.rejection_level ? (
              <LevelNote level={c.rejection_level} />
            ) : (
              <span className="text-sm text-muted-foreground">
                Too few payments that day to judge
              </span>
            )
          }
        />
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------ */

/** Transaction panel for operators: the payment, its context, the day's verdict, data quality. */
export function TransactionSheet({
  id,
  onClose,
}: {
  id: number | null
  onClose: () => void
}) {
  const api = useApi()
  const [width, setWidth] = usePanelWidth(PANEL_SIZE)
  const detail = useQuery({
    queryKey: ["transaction", id],
    queryFn: ({ signal }) => api.transaction(id as number, signal),
    enabled: id !== null,
    retry: (count, error) =>
      (error as { kind?: string }).kind !== "not_found" && count < 2,
  })
  const tx = detail.data?.transaction
  const detection = useQuery({
    queryKey: ["transaction-detection", id],
    queryFn: ({ signal }) => api.transactionDetection(id as number, signal),
    enabled: id !== null && detail.isSuccess,
    refetchInterval: 30_000,
  })

  return (
    <Sheet open={id !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent
        className="gap-0 overflow-visible data-[side=right]:w-full data-[side=right]:sm:w-(--panel-w) data-[side=right]:sm:max-w-none"
        style={{ ["--panel-w" as string]: `${width}px` }}
      >
        <ResizeHandle width={width} onResize={setWidth} {...PANEL_SIZE} />
        <div className="@container/panel flex min-h-0 flex-1 flex-col overflow-y-auto">
          <SheetHeader className="border-b">
            <SheetTitle className="flex items-center gap-2 text-lg">
              Transaction #{id}
              {tx && <StatusBadge status={tx.transaction_status} />}
            </SheetTitle>
            <SheetDescription>
              {tx
                ? `${tx.merchant_id} · ${fmtDateTime(tx.timestamp)} (Algiers time)`
                : "Payment details, merchant context and the day's verdict."}
            </SheetDescription>
          </SheetHeader>
          <div className="flex flex-col gap-6 p-5">
            {detail.isPending && <Skeleton className="h-64 w-full" />}
            {detail.isError && (
              <ErrorState
                error={detail.error}
                onRetry={() => detail.refetch()}
                compact
              />
            )}
            {detail.data && (
              <>
                {detail.data.is_duplicate && (
                  <Alert>
                    <CopyIcon />
                    <AlertTitle>Duplicate record</AlertTitle>
                    <AlertDescription>
                      Exact repeat of transaction #{detail.data.canonical_id}.
                      It is counted only once in every figure.
                    </AlertDescription>
                  </Alert>
                )}
                {!tx && (
                  <Alert variant="destructive">
                    <AlertTitle>Not used in the figures</AlertTitle>
                    <AlertDescription>
                      This record was rejected during cleaning
                      {detail.data.reason
                        ? ` (${humanize(detail.data.reason)})`
                        : ""}
                      , so its values are not shown.
                    </AlertDescription>
                  </Alert>
                )}

                {tx && (
                  <section>
                    <h3 className="mb-1 font-semibold">Payment</h3>
                    <dl>
                      <Row label="Amount">
                        <span className="text-base font-bold tabular-nums">
                          {fmtAmount(tx.amount)}
                        </span>
                      </Row>
                      <Row label="Status">
                        <StatusBadge status={tx.transaction_status} />
                      </Row>
                      <Row label="Channel">
                        {displayKey(tx.payment_channel)}
                      </Row>
                      <Row label="Merchant">
                        {tx.merchant_id} · {displayKey(tx.merchant_category)}
                      </Row>
                      <Row label="Time (Algiers)">
                        {fmtDateTime(tx.timestamp)}
                      </Row>
                    </dl>
                    <div className="mt-3 flex flex-wrap gap-2">
                      <Button
                        variant="outline"
                        size="sm"
                        nativeButton={false}
                        render={
                          <Link
                            to={`/merchants/${encodeURIComponent(tx.merchant_id)}`}
                          />
                        }
                      >
                        <StoreIcon data-icon="inline-start" />
                        Open merchant
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        nativeButton={false}
                        render={
                          <Link
                            to={`/transactions?merchant_id=${encodeURIComponent(tx.merchant_id)}&start_date=${tx.transaction_day}&end_date=${tx.transaction_day}`}
                          />
                        }
                      >
                        <ArrowLeftRightIcon data-icon="inline-start" />
                        Merchant&apos;s payments that day
                      </Button>
                    </div>
                  </section>
                )}

                {tx && (
                  <section>
                    <h3 className="mb-2 font-semibold">
                      Compared with this merchant&apos;s usual activity
                    </h3>
                    <MerchantContext id={id as number} amount={tx.amount} />
                  </section>
                )}

                <section>
                  <h3 className="mb-1 font-semibold">
                    AI verdict for the merchant&apos;s day
                  </h3>
                  <p className="mb-2 text-sm text-muted-foreground">
                    The AI judges each merchant&apos;s whole day (Algiers time),
                    not single payments. This is the verdict for the day of this
                    payment.
                  </p>
                  {detection.isPending && <Skeleton className="h-10 w-full" />}
                  {detection.isError && (
                    <p className="text-sm text-muted-foreground">
                      Verdict unavailable right now.
                    </p>
                  )}
                  {detection.data?.intraday ? (
                    <IntradayReadout data={detection.data.intraday} />
                  ) : detection.data && (
                    <Badge variant="outline">
                      {detection.data.state === "awaiting_day_close"
                        ? "Prediction pending"
                        : humanize(detection.data.state)}
                    </Badge>
                  )}
                  {detection.data?.result && (
                    <p className="mt-2 text-sm">
                      {detection.data.result.is_anomaly ? (
                        <span className="font-semibold text-[color:var(--status-critical)]">
                          Unusual activity detected
                        </span>
                      ) : (
                        "No anomaly detected"
                      )}{" "}
                      · score {Math.round(detection.data.result.score * 100)}
                      /100
                    </p>
                  )}
                  {detection.data?.result?.episode_id && (
                    <Button
                      variant="link"
                      className="mt-1 h-auto p-0"
                      nativeButton={false}
                      render={
                        <Link
                          to={`/anomalies/${encodeURIComponent(detection.data.result.episode_id)}`}
                        />
                      }
                    >
                      See the anomaly and its explanation
                      <ChevronRightIcon data-icon="inline-end" />
                    </Button>
                  )}
                </section>

                <section>
                  <h3 className="mb-2 font-semibold">Data quality</h3>
                  <QualityFlags flags={detail.data.quality_flags} />
                </section>

                <Separator />
                <details className="text-sm">
                  <summary className="cursor-pointer text-muted-foreground select-none hover:text-foreground">
                    Technical details
                  </summary>
                  <dl className="mt-2">
                    <Row label="Source ID">#{detail.data.source_id}</Row>
                    <Row label="Processing">
                      {humanize(detail.data.processing_state)}
                    </Row>
                    {tx && (
                      <Row label="Data split">
                        {SPLIT_LABEL[tx.source_split]}
                      </Row>
                    )}
                    {tx && (
                      <Row label="Publication">
                        {humanize(tx.processing_state)}
                      </Row>
                    )}
                    <Row label="Pipeline version">{detail.data.version}</Row>
                  </dl>
                </details>
              </>
            )}
          </div>
        </div>
      </SheetContent>
    </Sheet>
  )
}
