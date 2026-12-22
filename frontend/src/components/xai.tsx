// Explainability building blocks for the AI engine's decisions.
// Every number shown here is produced by the engine itself (exact Shapley values of the
// score, statistical normal ranges, decision rules); nothing is re-estimated in the browser.

import { AlertTriangleIcon, CalculatorIcon, CircleCheckIcon, ListChecksIcon, ActivityIcon } from "lucide-react"

import { Badge } from "@/components/ui/badge"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { fmtAmount, fmtDate, fmtInt } from "@/lib/format"
import type { AnomalyXai, DayXai, NormalRange, ShapleyContribution } from "@/lib/types"

const RULE_LABEL: Record<string, string> = {
  open: "Opening rule",
  extend: "Episode continuation",
  onset: "Episode onset",
  bridge: "Bridge day",
  network: "Network incident",
  holiday: "Public holiday",
  cold_start: "New merchant",
  watch: "Watch level",
  normal: "Normal",
}

function points(value: number) {
  return `${value >= 0 ? "+" : ""}${value.toFixed(1)}`
}

/** Exact Shapley decomposition of the 0–100 engine score: the bars add up to the score. */
export function ShapleyBars({ contributions, score, threshold }: { contributions: ShapleyContribution[]; score: number; threshold?: number | null }) {
  const max = Math.max(...contributions.map((c) => Math.abs(c.contribution)), 1e-9)
  return (
    <div className="flex flex-col gap-3">
      {contributions.map((c) => (
        <div key={c.detector} className="grid grid-cols-[minmax(9rem,15rem)_1fr_auto] items-center gap-3">
          <span className="truncate text-sm" title={c.label}>
            {c.label}
          </span>
          <div className="h-3 overflow-hidden rounded-full bg-muted">
            <div
              className="h-full rounded-full"
              style={{ width: `${(Math.abs(c.contribution) / max) * 100}%`, background: c.contribution >= 0 ? "var(--status-serious)" : "var(--chart-1)" }}
            />
          </div>
          <span className="font-mono text-sm tabular-nums">{points(c.contribution)}</span>
        </div>
      ))}
      <p className="text-sm text-muted-foreground">
        The contributions add up exactly to the engine score of <span className="font-mono font-semibold text-foreground">{score.toFixed(1)}</span> / 100
        {threshold != null && (
          <>
            {" "}
            (an anomaly opens at <span className="font-mono">{threshold.toFixed(0)}</span>)
          </>
        )}
        .
      </p>
    </div>
  )
}

function rangeValue(range: NormalRange, value: number | null) {
  if (value == null) return "—"
  return range.indicator.includes("DZD") ? fmtAmount(value) : fmtInt(value)
}

/** What a normal day looks like for this merchant, per indicator, and the exact flagging rule. */
export function NormalRanges({ ranges, note }: { ranges: NormalRange[]; note?: string }) {
  return (
    <div className="flex flex-col gap-3">
      <div className="overflow-x-auto rounded-lg border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="pl-4">Indicator</TableHead>
              <TableHead className="text-right">Observed</TableHead>
              <TableHead className="text-right">Expected</TableHead>
              <TableHead>Normal range</TableHead>
              <TableHead>Status</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {ranges.map((r) => (
              <TableRow key={r.indicator}>
                <TableCell className="pl-4">
                  <div className="font-medium">{r.indicator}</div>
                  <div className="text-xs whitespace-normal text-muted-foreground">{r.rule}</div>
                </TableCell>
                <TableCell className="text-right font-mono tabular-nums">{rangeValue(r, r.observed)}</TableCell>
                <TableCell className="text-right font-mono tabular-nums">{rangeValue(r, r.expected)}</TableCell>
                <TableCell className="font-mono text-sm tabular-nums">
                  {rangeValue(r, r.normal_from)} – {r.normal_to == null ? "no upper limit" : rangeValue(r, r.normal_to)}
                </TableCell>
                <TableCell>
                  {r.inside ? (
                    <Badge variant="outline" className="gap-1">
                      <CircleCheckIcon style={{ color: "var(--status-good)" }} aria-hidden />
                      Inside
                    </Badge>
                  ) : (
                    <Badge variant="outline" className="gap-1" style={{ borderColor: "var(--status-serious)" }}>
                      <AlertTriangleIcon style={{ color: "var(--status-serious)" }} aria-hidden />
                      Outside
                    </Badge>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      {note && <p className="text-xs text-muted-foreground">{note}</p>}
    </div>
  )
}

export function DecisionTrace({ steps }: { steps: DayXai["decision_trace"] }) {
  return (
    <ol className="flex flex-col gap-3">
      {steps.map((step, i) => (
        <li key={`${step.rule}-${i}`} className="flex gap-3">
          <span className="mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-full bg-muted font-mono text-xs">{i + 1}</span>
          <div className="flex flex-col gap-1">
            <Badge variant="secondary" className="w-fit">
              {RULE_LABEL[step.rule] ?? step.rule}
            </Badge>
            <p className="text-sm leading-relaxed">{step.text}</p>
          </div>
        </li>
      ))}
    </ol>
  )
}

export function ExpectedBreakdown({ breakdown }: { breakdown: DayXai["expected_breakdown"] }) {
  const rows = [
    { label: "Transactions", formula: breakdown.transactions?.formula },
    { label: "Accepted value", formula: breakdown.value?.formula },
    { label: "Rejection rate", formula: breakdown.rejection_rate?.formula },
  ].filter((r) => r.formula)
  return (
    <div className="flex flex-col gap-3">
      <p className="text-sm text-muted-foreground">
        Reference: {breakdown.reference ?? breakdown.mode.replaceAll("_", " ")}. Expected = merchant level × weekday factor × holiday factor.
      </p>
      {rows.map((r) => (
        <div key={r.label} className="rounded-lg bg-tile p-3">
          <div className="text-[0.7rem] font-semibold tracking-[0.08em] text-muted-foreground uppercase">{r.label}</div>
          <div className="mt-1 font-mono text-sm break-words">{r.formula}</div>
        </div>
      ))}
    </div>
  )
}

/** Day-by-day engine explainability for an anomaly episode. */
export function EngineExplainability({ data, day, onDayChange }: { data: AnomalyXai; day: string; onDayChange: (day: string) => void }) {
  const current = data.days.find((d) => d.date === day) ?? data.days[0]
  const x = current?.xai && "shapley" in current.xai ? current.xai : null
  const threshold = data.thresholds?.open ?? null
  return (
    <section className="flex flex-col gap-4" aria-label="How the AI engine reached this decision">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold tracking-tight">How the engine decided</h2>
          <p className="text-sm text-muted-foreground">Exact score breakdown, normal ranges and decision rules for each day of the episode.</p>
        </div>
        {data.days.length > 1 && (
          <ToggleGroup variant="outline" size="sm" spacing={0} value={[current.date]} onValueChange={(v) => v[0] && onDayChange(String(v[0]))} aria-label="Day of the episode" className="flex-wrap">
            {data.days.map((d) => (
              <ToggleGroupItem key={d.date} value={d.date}>
                {fmtDate(d.date)}
                {d.date === data.peak_date ? " · peak" : ""}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        )}
      </div>
      {!x ? (
        <p className="text-sm text-muted-foreground">No engine explanation is stored for this day.</p>
      ) : (
        <>
          <Card>
            <CardContent className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-base">{x.why}</p>
              <span className="font-mono text-sm text-muted-foreground tabular-nums">
                score {current.engine_score.toFixed(1)} / 100 · {current.engine_signal.replaceAll("_", " ").toLowerCase()}
              </span>
            </CardContent>
          </Card>
          <section className="grid grid-cols-1 gap-4 xl:grid-cols-2">
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2">
                  <ActivityIcon className="size-4" />
                  What drove the score
                </CardTitle>
                <CardDescription>Exact Shapley values over the engine's detectors</CardDescription>
              </CardHeader>
              <CardContent>
                {x.shapley.contributions.length ? (
                  <ShapleyBars contributions={x.shapley.contributions} score={x.shapley.score} threshold={threshold} />
                ) : (
                  <p className="text-sm text-muted-foreground">No detector carried evidence on this day.</p>
                )}
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2">
                  <ListChecksIcon className="size-4" />
                  Decision trace
                </CardTitle>
                <CardDescription>The rules applied, in order</CardDescription>
              </CardHeader>
              <CardContent className="flex flex-col gap-4">
                <DecisionTrace steps={x.decision_trace} />
                {x.holiday_counterfactual && (
                  <p className="rounded-lg bg-tile p-3 text-sm">
                    <span className="font-medium">Holiday check: </span>
                    {x.holiday_counterfactual.text}
                  </p>
                )}
              </CardContent>
            </Card>
          </section>
          <Card>
            <CardHeader>
              <CardTitle>Normal range for this day</CardTitle>
              <CardDescription>What the engine considers normal for this merchant on this weekday, and the exact flagging rule</CardDescription>
            </CardHeader>
            <CardContent>
              <NormalRanges ranges={x.normal_ranges} note={x.ranges_note} />
            </CardContent>
          </Card>
          <section className="grid grid-cols-1 gap-4 xl:grid-cols-2">
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2">
                  <CalculatorIcon className="size-4" />
                  How the expected level is computed
                </CardTitle>
                <CardDescription>From the merchant's own recent normal days</CardDescription>
              </CardHeader>
              <CardContent>
                <ExpectedBreakdown breakdown={x.expected_breakdown} />
              </CardContent>
            </Card>
            {x.isolation_forest ? (
              <Card>
                <CardHeader>
                  <CardTitle>Isolation Forest (TreeSHAP)</CardTitle>
                  <CardDescription>Features that made this day easier to isolate</CardDescription>
                </CardHeader>
                <CardContent>
                  <ShapleyBars
                    contributions={x.isolation_forest.features.map((f) => ({ detector: f.feature, label: f.label, evidence: f.value, contribution: f.push_to_atypical }))}
                    score={x.isolation_forest.evidence}
                  />
                </CardContent>
              </Card>
            ) : (
              <Card>
                <CardHeader>
                  <CardTitle>Detector evidence</CardTitle>
                  <CardDescription>Strength of each signal on this day (higher = more unusual)</CardDescription>
                </CardHeader>
                <CardContent>
                  <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-3">
                    {Object.entries(x.evidence)
                      .filter(([, v]) => v > 0.05)
                      .sort((a, b) => b[1] - a[1])
                      .map(([k, v]) => (
                        <div key={k} className="flex justify-between gap-2">
                          <dt className="text-muted-foreground">{k.replace(/^(e|w)_/, "").replaceAll("_", " ")}</dt>
                          <dd className="font-mono tabular-nums">{v.toFixed(2)}</dd>
                        </div>
                      ))}
                  </dl>
                </CardContent>
              </Card>
            )}
          </section>
        </>
      )}
    </section>
  )
}
