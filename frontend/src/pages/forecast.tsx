import { useQuery } from "@tanstack/react-query"
import { format, parseISO } from "date-fns"
import { ArrowDownRightIcon, ArrowUpRightIcon, CalendarDaysIcon, CpuIcon, InfoIcon, LightbulbIcon, MinusIcon, TriangleAlertIcon } from "lucide-react"
import { Link } from "react-router"

import { PageHeader } from "@/components/app-shell"
import { EXPECTED_COLOR, ForecastChart, LegendItem, valueFmt } from "@/components/forecast-charts"
import { CountUp, GlowCard, StatTile } from "@/components/motion"
import { ErrorState } from "@/components/states"
import { Badge } from "@/components/ui/badge"
import { CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectSeparator, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Skeleton } from "@/components/ui/skeleton"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { ApiError } from "@/lib/api"
import { useApi } from "@/lib/auth"
import { useUrlState } from "@/lib/filters"
import { fmtDateTime, fmtInt, fmtPercent } from "@/lib/format"
import type { ActivityFilters, ForecastData, ForecastDriver, ForecastPoint, ForecastTarget } from "@/lib/types"
import { cn } from "cn"

const NETWORK = "__network__"

const ALERT: Record<string, { label: string; text: string }> = {
  EXPECTED_DROP: { label: "Expected drop", text: "much lower than usual" },
  CAPACITY_PEAK: { label: "Possible peak", text: "could be much higher than usual" },
}

/** Plain-language names of the forecast inputs. */
const DRIVER_TEXT: Record<string, string> = {
  weekend_target: "It is a weekend day",
  dow_target: "The day of the week",
  holiday_target: "It is a public holiday",
  lag_same_dow: "Activity on the same day last week",
  mean7: "Average activity over the last 7 days",
  median28: "Usual activity over the last 4 weeks",
  trend: "Recent trend",
  zero_days7: "Days without any activity last week",
  age: "How long the merchant has been active",
  cat_code: "Type of business",
  dec_rate7: "Recent share of rejected payments",
  h: "How far ahead the day is",
}

function Unavailable({ message }: { message: string }) {
  return (
    <Empty className="border border-dashed" role="status">
      <EmptyHeader>
        <EmptyMedia variant="icon">
          <CpuIcon />
        </EmptyMedia>
        <EmptyTitle>The forecast is not ready yet</EmptyTitle>
        <EmptyDescription className="font-mono text-xs break-words">{message}</EmptyDescription>
      </EmptyHeader>
    </Empty>
  )
}

function Change({ now, before }: { now: number; before: number | null | undefined }) {
  if (before === null || before === undefined || before === 0) return <span className="text-xs text-muted-foreground">no data last week</span>
  const pct = (now / before - 1) * 100
  const flat = Math.abs(pct) < 3
  const Icon = flat ? MinusIcon : pct > 0 ? ArrowUpRightIcon : ArrowDownRightIcon
  return (
    <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
      <Icon className="size-3.5" />
      {flat ? "same as last week" : `${pct > 0 ? "+" : ""}${pct.toFixed(0)}% vs last week`}
    </span>
  )
}

function DayCard({ point, fmt, index }: { point: ForecastPoint; fmt: (v: number | null | undefined) => string; index: number }) {
  const alert = point.alert ? ALERT[point.alert] : null
  return (
    <div
      className={cn("animate-rise flex min-w-0 flex-col gap-1.5 rounded-xl bg-tile p-3.5", alert && "ring-1 ring-[var(--status-warning)]")}
      style={{ ["--i" as string]: index }}
    >
      <div className="flex flex-col">
        <span className="text-sm font-semibold">{format(parseISO(point.date), "EEEE")}</span>
        <span className="text-xs text-muted-foreground">{format(parseISO(point.date), "d MMMM")}</span>
      </div>
      <span className="truncate text-xl font-bold tracking-tight tabular-nums" style={{ color: EXPECTED_COLOR }}>
        {fmt(point.p50)}
      </span>
      <span className="text-xs text-muted-foreground">
        likely {fmt(point.p10)} – {fmt(point.p90)}
      </span>
      <Change now={point.p50} before={point.last_week} />
      {alert && (
        <Badge variant="outline" className="mt-1 w-fit gap-1">
          <TriangleAlertIcon className="size-3" />
          {alert.label}
        </Badge>
      )}
    </div>
  )
}

function Drivers({ items }: { items: ForecastDriver[] }) {
  const top = items.filter((d) => Math.abs(d.effect_pct) >= 0.5).slice(0, 5)
  const max = Math.max(...top.map((d) => Math.abs(d.effect_pct)), 1)
  return (
    <ul className="flex flex-col gap-3">
      {top.map((d) => {
        const up = d.effect_pct >= 0
        return (
          <li key={d.feature} className="flex flex-col gap-1">
            <div className="flex items-center justify-between gap-3 text-sm">
              <span className="flex items-center gap-2">
                {up ? <ArrowUpRightIcon className="size-4 text-[var(--chart-3)]" /> : <ArrowDownRightIcon className="size-4 text-[var(--chart-5)]" />}
                {DRIVER_TEXT[d.feature] ?? d.label}
              </span>
              <span className="text-xs whitespace-nowrap text-muted-foreground">
                {up ? "raises" : "lowers"} it by <span className="font-semibold text-foreground">{Math.abs(d.effect_pct).toFixed(0)}%</span>
              </span>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-foreground/10">
              <div className="animate-grow-x h-full rounded-full" style={{ width: `${(Math.abs(d.effect_pct) / max) * 100}%`, background: up ? "var(--chart-3)" : "var(--chart-5)" }} />
            </div>
          </li>
        )
      })}
    </ul>
  )
}

function summary(d: ForecastData) {
  const days = d.forecast
  if (!days.length) return null
  const total = days.reduce((s, f) => s + f.p50, 0)
  const lastWeek = d.history.slice(-7).reduce((s, h) => s + (h.actual ?? 0), 0)
  const busiest = days.reduce((a, b) => (b.p50 > a.p50 ? b : a))
  const quietest = days.reduce((a, b) => (b.p50 < a.p50 ? b : a))
  return { total, change: lastWeek ? total / lastWeek - 1 : null, busiest, quietest }
}

export function ForecastPage() {
  const api = useApi()
  const [target, setTarget] = useUrlState<ForecastTarget>("target", "n_tx")
  const [merchant, setMerchant] = useUrlState<string>("merchant", "")
  const options = useQuery({
    queryKey: ["filters", "forecast"],
    queryFn: ({ signal }) => api.filterOptions({} as ActivityFilters, signal),
    refetchInterval: false,
  })
  const query = useQuery({
    queryKey: ["forecast", target, merchant],
    queryFn: ({ signal }) => api.forecast(target, merchant || null, signal),
    retry: false,
    refetchInterval: false,
  })
  const d = query.data
  const unavailable = query.error instanceof ApiError && query.error.code === "insight_unavailable"
  const merchants = options.data?.merchant_ids ?? []
  const items = [{ value: NETWORK, label: "Whole network" }, ...merchants.map((m) => ({ value: m, label: m }))]
  const fmt = valueFmt(target)
  const s = d ? summary(d) : null
  const drivers = d?.merchant_id ? (d.forecast.find((f) => f.drivers?.length)?.drivers ?? null) : null
  const coverage = d?.merchant_id
    ? d.scope_metrics?.coverage80
    : typeof d?.metrics?.coverage80_calibrated === "number" ? d.metrics.coverage80_calibrated : null
  const what = target === "amt_acc" ? "accepted payment value" : "number of transactions"
  return (
    <>
      <PageHeader
        title="Forecast · next 7 days"
        description={d?.generated_at ? `Generated ${fmtDateTime(d.generated_at)} from completed merchant-days.` : "Expected payment activity for the next seven days."}
        actions={
          <>
            <ToggleGroup variant="outline" size="sm" spacing={0} value={[target]} onValueChange={(v) => v[0] && setTarget(v[0] as ForecastTarget)} aria-label="Measure">
              <ToggleGroupItem value="n_tx">Transactions</ToggleGroupItem>
              <ToggleGroupItem value="amt_acc">Accepted value</ToggleGroupItem>
            </ToggleGroup>
            <Select items={items} value={merchant || NETWORK} onValueChange={(next) => setMerchant(!next || next === NETWORK ? null : String(next))}>
              <SelectTrigger aria-label="Scope" className="h-9 min-w-44 rounded-lg bg-card">
                <SelectValue />
              </SelectTrigger>
              <SelectContent alignItemWithTrigger={false} align="end">
                <SelectGroup>
                  <SelectLabel>Scope</SelectLabel>
                  <SelectItem value={NETWORK}>Whole network</SelectItem>
                </SelectGroup>
                <SelectSeparator />
                <SelectGroup>
                  {merchants.map((m) => (
                    <SelectItem key={m} value={m}>
                      {m}
                    </SelectItem>
                  ))}
                </SelectGroup>
              </SelectContent>
            </Select>
          </>
        }
      />
      {query.isPending ? (
        <div className="flex flex-col gap-4">
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-96 w-full" />
        </div>
      ) : unavailable ? (
        <Unavailable message={(query.error as ApiError).message} />
      ) : query.isError ? (
        <ErrorState error={query.error} onRetry={() => query.refetch()} />
      ) : !s ? (
        <Unavailable message={merchant ? "This merchant has no forecast for the selected measure." : "No network forecast has been published for this measure."} />
      ) : (
        d && (
          <>
            <section className="grid grid-cols-2 gap-3 lg:grid-cols-4">
              <StatTile
                label="Expected next 7 days"
                value={<CountUp value={s.total} format={fmt} />}
                sub={s.change !== null ? `${s.change >= 0 ? "+" : ""}${(s.change * 100).toFixed(1)}% vs last 7 days` : undefined}
              />
              <StatTile label="Busiest day" value={format(parseISO(s.busiest.date), "EEEE d MMM")} sub={`about ${fmt(s.busiest.p50)}`} />
              <StatTile label="Quietest day" value={format(parseISO(s.quietest.date), "EEEE d MMM")} sub={`about ${fmt(s.quietest.p50)}`} />
              <StatTile
                label={d.merchant_id ? "Merchant backtest coverage" : "Backtest coverage across merchants"}
                value={fmtPercent(coverage)}
                sub="Share of observations inside the likely range"
              />
            </section>

            <GlowCard index={0}>
              <CardHeader>
                <CardTitle className="flex items-center gap-2">
                  <CalendarDaysIcon className="size-4 text-muted-foreground" />
                  {d.merchant_id ?? "Whole network"} · {what}
                </CardTitle>
                <CardDescription>The last 4 weeks of real activity, then what we expect for the next 7 days. The shaded band is the likely range.</CardDescription>
              </CardHeader>
              <CardContent className="flex flex-col gap-3">
                <div className="flex flex-wrap items-center gap-4">
                  <LegendItem color="var(--foreground)" label="Past activity" />
                  <LegendItem color={EXPECTED_COLOR} label="Expected" />
                  <LegendItem color={EXPECTED_COLOR} label="Likely range" shape="band" />
                  {d.merchant_id && <LegendItem color="var(--status-critical)" label="Unusual day" shape="dot" />}
                </div>
                <ForecastChart data={d} />
              </CardContent>
            </GlowCard>

            <section className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
              {d.forecast.map((p, i) => (
                <DayCard key={p.date} point={p} fmt={fmt} index={i} />
              ))}
            </section>

            <section className="grid grid-cols-1 gap-4">
              {drivers && (
                <GlowCard index={1}>
                  <CardHeader>
                    <CardTitle className="flex items-center gap-2">
                      <LightbulbIcon className="size-4 text-muted-foreground" />
                      What shapes this forecast
                    </CardTitle>
                    <CardDescription>The main reasons behind the expected value for {format(parseISO(d.forecast[0].date), "EEEE d MMMM")}, compared with this merchant's usual level.</CardDescription>
                  </CardHeader>
                  <CardContent>
                    <Drivers items={drivers} />
                  </CardContent>
                </GlowCard>
              )}
              {!d.merchant_id && (
                <GlowCard index={2}>
                  <CardHeader>
                    <CardTitle className="flex items-center gap-2">
                      <TriangleAlertIcon className="size-4 text-muted-foreground" />
                      Merchants to watch
                    </CardTitle>
                    <CardDescription>Merchants whose expected activity is much lower, or could be much higher, than usual in the next 7 days.</CardDescription>
                  </CardHeader>
                  <CardContent>
                    {target !== "n_tx" ? (
                      <p className="text-sm text-muted-foreground">Switch to "Transactions" to see merchants to watch.</p>
                    ) : d.alerts.length === 0 ? (
                      <p className="text-sm text-muted-foreground">Nothing to watch: every merchant is expected to stay close to its usual level.</p>
                    ) : (
                      <div className="max-h-80 overflow-auto rounded-lg border">
                        <Table>
                          <TableHeader>
                            <TableRow>
                              <TableHead className="pl-4">Merchant</TableHead>
                              <TableHead>Day</TableHead>
                              <TableHead>What to expect</TableHead>
                              <TableHead className="text-right">Expected</TableHead>
                              <TableHead className="text-right">Usual</TableHead>
                            </TableRow>
                          </TableHeader>
                          <TableBody>
                            {d.alerts.map((a) => (
                              <TableRow key={`${a.merchant_id}-${a.date}`}>
                                <TableCell className="pl-4">
                                  <Link className="font-medium hover:underline" to={`/forecast?merchant=${encodeURIComponent(a.merchant_id)}`}>
                                    {a.merchant_id}
                                  </Link>
                                </TableCell>
                                <TableCell>{format(parseISO(a.date), "EEE d MMM")}</TableCell>
                                <TableCell>
                                  <Badge variant="outline">{ALERT[a.alert]?.label ?? a.alert}</Badge>
                                </TableCell>
                                <TableCell className="text-right font-mono tabular-nums">{fmtInt(a.p50)}</TableCell>
                                <TableCell className="text-right font-mono tabular-nums">{fmtInt(a.level)}</TableCell>
                              </TableRow>
                            ))}
                          </TableBody>
                        </Table>
                      </div>
                    )}
                  </CardContent>
                </GlowCard>
              )}
            </section>

            <p className="flex items-start gap-2 text-xs text-muted-foreground">
              <InfoIcon className="mt-0.5 size-3.5 shrink-0" />
              Expected values describe a normal week: they are learned from past days without incidents, so a real day far outside the likely range deserves a look. Forecast
              uses {d.members?.map((model) => model === "lightgbm_quantile" ? "LightGBM quantile" : model).join(", ") || "the published model"}. {d.origin && `Data through ${format(parseISO(d.origin), "d MMMM yyyy")}.`} {d.stale && "A newer detection run is available. The forecast is awaiting an update."}
            </p>
          </>
        )
      )}
    </>
  )
}
