import { useMutation, useQuery } from "@tanstack/react-query"
import { format } from "date-fns"
import {
  ArrowLeftIcon,
  CheckCircle2Icon,
  DownloadIcon,
  FileTextIcon,
  RotateCcwIcon,
} from "lucide-react"
import * as React from "react"

import { DateRangePicker, testPeriodOf, trainPeriodOf } from "@/components/filter-bar"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectSeparator,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import type { DownloadedFile } from "@/lib/api"
import { useApi } from "@/lib/auth"
import { SPLIT_LABEL, useFilters } from "@/lib/filters"
import { displayKey, fmtDate } from "@/lib/format"
import type {
  ActivityFilters,
  ReportFilters,
  ReportSection,
  SourceSplit,
} from "@/lib/types"
import { cn } from "cn"

const SECTIONS: { key: ReportSection; label: string; hint: string }[] = [
  {
    key: "summary",
    label: "Key indicators",
    hint: "KPIs vs previous period and highlights",
  },
  {
    key: "trends",
    label: "Activity over time",
    hint: "Daily volume, value and rejection rate",
  },
  { key: "outcomes", label: "Transaction outcomes", hint: "Status split" },
  {
    key: "channels",
    label: "Payment channels",
    hint: "Volume, value and rejections",
  },
  {
    key: "categories",
    label: "Merchant categories",
    hint: "Volume, value and rejections",
  },
  {
    key: "merchants",
    label: "Merchants",
    hint: "Top by value and rejection watchlist",
  },
  {
    key: "anomalies",
    label: "Anomalies",
    hint: "By criticality, by type, top episodes",
  },
]
const ALL_SECTIONS = SECTIONS.map((s) => s.key)

type Step = "configure" | "generating" | "ready"

function fileSize(bytes: number) {
  return bytes < 1024 * 1024
    ? `${Math.max(1, Math.round(bytes / 1024))} KB`
    : `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

function saveFile({ blob, filename }: DownloadedFile) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement("a")
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  // Give the browser time to start the download before releasing the blob.
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

type ListKey = Exclude<keyof ReportFilters, "start_date" | "end_date">
const LIST_KEYS: ListKey[] = [
  "merchant_id",
  "merchant_category",
  "payment_channel",
  "transaction_status",
  "source_split",
]
const SPLITS: SourceSplit[] = ["train", "test", "live"]

/** The dashboard's single-value filters as report filters (one value per list). */
function fromDashboard(filters: ActivityFilters): ReportFilters {
  const one = <T,>(value: T | null | undefined): T[] => (value ? [value] : [])
  return {
    start_date: filters.start_date ?? null,
    end_date: filters.end_date ?? null,
    merchant_id: one(filters.merchant_id),
    merchant_category: one(filters.merchant_category),
    payment_channel: one(filters.payment_channel),
    transaction_status: one(filters.transaction_status),
    source_split: one(filters.source_split),
  }
}

function sameFilters(a: ReportFilters, b: ReportFilters) {
  const key = (f: ReportFilters) =>
    JSON.stringify([
      f.start_date,
      f.end_date,
      ...LIST_KEYS.map((k) => [...f[k]].sort()),
    ])
  return key(a) === key(b)
}

function many(
  values: string[],
  noun: string,
  render: (v: string) => string = displayKey
) {
  return values.length <= 2
    ? values.map(render).join(", ")
    : `${values.length} ${noun}`
}

/** Readable list of the filters a report was generated with. */
function filterSummary(filters: ReportFilters) {
  const parts: string[] = []
  if (filters.merchant_id.length)
    parts.push(
      filters.merchant_id.length === 1
        ? `Merchant ${filters.merchant_id[0]}`
        : `${filters.merchant_id.length} merchants`
    )
  if (filters.merchant_category.length)
    parts.push(many(filters.merchant_category, "categories"))
  if (filters.payment_channel.length)
    parts.push(many(filters.payment_channel, "channels"))
  if (filters.transaction_status.length)
    parts.push(many(filters.transaction_status, "statuses"))
  if (filters.source_split.length)
    parts.push(
      many(
        filters.source_split,
        "data splits",
        (v) => SPLIT_LABEL[v as SourceSplit]
      )
    )
  return parts
}

/** Multi-value version of the filter bar's select: any selected value matches; none = all. */
function MultiFilterSelect({
  label,
  allLabel,
  noun,
  values,
  options,
  onChange,
  disabled,
  className,
  renderLabel = displayKey,
}: {
  label: string
  allLabel: string
  noun: string
  values: string[]
  options: string[]
  onChange: (values: string[]) => void
  disabled?: boolean
  className?: string
  renderLabel?: (value: string) => string
}) {
  // Keep selected values visible even if the current option list no longer contains them.
  const list = [...values.filter((v) => !options.includes(v)), ...options]
  return (
    <Select
      multiple
      items={list.map((v) => ({ value: v, label: renderLabel(v) }))}
      value={values}
      onValueChange={(next) => onChange((next as string[]) ?? [])}
      disabled={disabled}
    >
      <SelectTrigger
        aria-label={label}
        className={cn(
          "h-9 w-full min-w-0 rounded-lg bg-card",
          values.length && "border-primary/60 bg-primary/5",
          className
        )}
      >
        <SelectValue className="min-w-0 truncate">
          {() =>
            values.length === 0 ? (
              <span className="text-muted-foreground">{allLabel}</span>
            ) : (
              <span className="flex min-w-0 items-center gap-1.5">
                <span className="truncate">
                  {values.length === 1
                    ? renderLabel(values[0])
                    : `${values.length} ${noun}`}
                </span>
                {values.length > 1 && (
                  <Badge
                    variant="secondary"
                    className="h-4 px-1.5 text-[0.65rem]"
                  >
                    {values.length}
                  </Badge>
                )}
              </span>
            )
          }
        </SelectValue>
      </SelectTrigger>
      <SelectContent
        alignItemWithTrigger={false}
        align="start"
        className="max-h-72"
      >
        <SelectGroup>
          <SelectLabel className="flex items-center justify-between gap-2">
            {label}
            {values.length > 0 && (
              <button
                type="button"
                className="rounded px-1 text-xs font-medium text-primary hover:underline"
                onClick={() => onChange([])}
              >
                Clear
              </button>
            )}
          </SelectLabel>
        </SelectGroup>
        <SelectSeparator />
        <SelectGroup>
          {list.map((option) => (
            <SelectItem key={option} value={option}>
              {renderLabel(option)}
            </SelectItem>
          ))}
        </SelectGroup>
      </SelectContent>
    </Select>
  )
}

export function ExportReportDialog({
  open,
  onOpenChange,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const api = useApi()
  const { filters: dashboardFilters } = useFilters()
  const dashboardDraft = React.useMemo(
    () => fromDashboard(dashboardFilters),
    [dashboardFilters]
  )
  const [draft, setDraft] = React.useState<ReportFilters>(dashboardDraft)
  const [sections, setSections] = React.useState<ReportSection[]>(ALL_SECTIONS)
  const [step, setStep] = React.useState<Step>("configure")
  const [file, setFile] = React.useState<DownloadedFile | null>(null)
  const abort = React.useRef<AbortController | null>(null)

  const handleOpenChange = (next: boolean) => {
    if (!next) abort.current?.abort()
    onOpenChange(next)
  }

  // Options are scoped by period (and by split when exactly one is chosen).
  const optionScope = {
    start_date: draft.start_date,
    end_date: draft.end_date,
    source_split:
      draft.source_split.length === 1 ? draft.source_split[0] : null,
  }
  const options = useQuery({
    queryKey: ["filters", optionScope],
    queryFn: ({ signal }) => api.filterOptions(optionScope, signal),
    staleTime: 60_000,
    enabled: open,
  })
  const o = options.data
  const period = o?.context.filters

  const generate = useMutation({
    mutationFn: () => {
      abort.current?.abort()
      abort.current = new AbortController()
      return api.dashboardReport(draft, sections, abort.current.signal)
    },
    onMutate: () => setStep("generating"),
    onSuccess: (result) => {
      setFile(result)
      setStep("ready")
    },
    onError: (error) => {
      setStep("configure")
      if ((error as Error).name === "AbortError") generate.reset()
    },
  })

  const set = (patch: Partial<ReportFilters>) =>
    setDraft((current) => ({ ...current, ...patch }))
  const toggleSection = (key: ReportSection, checked: boolean) =>
    setSections((current) =>
      checked
        ? ALL_SECTIONS.filter((s) => s === key || current.includes(s))
        : current.filter((s) => s !== key)
    )
  const differsFromDashboard = !sameFilters(draft, dashboardDraft)
  const active =
    LIST_KEYS.filter((key) => draft[key].length).length +
    (draft.start_date || draft.end_date ? 1 : 0)
  const periodLabel =
    period?.start_date && period?.end_date
      ? `${fmtDate(period.start_date)} – ${fmtDate(period.end_date)}`
      : "…"

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <FileTextIcon className="size-5 text-primary" />
            Export network report
          </DialogTitle>
          <DialogDescription>
            A PDF with the dashboard's key statistics, charts and anomalies for
            the filters below.
          </DialogDescription>
        </DialogHeader>

        {step === "ready" && file ? (
          <ReadyView
            file={file}
            period={periodLabel}
            filters={draft}
            sections={sections.length}
          />
        ) : (
          <div
            className="flex flex-col gap-5"
            aria-busy={step === "generating"}
          >
            <section className="flex flex-col gap-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-[0.7rem] font-semibold tracking-[0.08em] text-muted-foreground uppercase">
                  Filters{" "}
                  {active > 0 && (
                    <Badge variant="secondary" className="ml-1">
                      {active} active
                    </Badge>
                  )}
                </h3>
                {differsFromDashboard && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => setDraft(dashboardDraft)}
                    disabled={step === "generating"}
                  >
                    <RotateCcwIcon data-icon="inline-start" />
                    Use dashboard filters
                  </Button>
                )}
              </div>
              <fieldset
                disabled={step === "generating"}
                className="grid grid-cols-1 gap-2 sm:grid-cols-2"
              >
                <DateRangePicker
                  className="w-full sm:col-span-2"
                  start={draft.start_date ?? period?.start_date ?? null}
                  end={draft.end_date ?? period?.end_date ?? null}
                  explicit={Boolean(draft.start_date || draft.end_date)}
                  coverage={o?.context.coverage}
                  testPeriod={testPeriodOf(o?.context)}
                  trainPeriod={trainPeriodOf(o?.context)}
                  onChange={(start_date, end_date) =>
                    set({ start_date, end_date })
                  }
                />
                <MultiFilterSelect
                  label="Merchants"
                  allLabel="All merchants"
                  noun="merchants"
                  values={draft.merchant_id}
                  options={o?.merchant_ids ?? []}
                  onChange={(merchant_id) => set({ merchant_id })}
                  disabled={options.isPending}
                />
                <MultiFilterSelect
                  label="Categories"
                  allLabel="All categories"
                  noun="categories"
                  values={draft.merchant_category}
                  options={o?.merchant_categories ?? []}
                  onChange={(merchant_category) => set({ merchant_category })}
                  disabled={options.isPending}
                />
                <MultiFilterSelect
                  label="Payment channels"
                  allLabel="All channels"
                  noun="channels"
                  values={draft.payment_channel}
                  options={o?.payment_channels ?? []}
                  onChange={(payment_channel) => set({ payment_channel })}
                  disabled={options.isPending}
                />
                <MultiFilterSelect
                  label="Statuses"
                  allLabel="All statuses"
                  noun="statuses"
                  values={draft.transaction_status}
                  options={o?.transaction_statuses ?? []}
                  onChange={(transaction_status) => set({ transaction_status })}
                  disabled={options.isPending}
                />
                <MultiFilterSelect
                  label="Data splits"
                  allLabel="All data splits"
                  noun="data splits"
                  values={draft.source_split}
                  options={SPLITS}
                  renderLabel={(v) => SPLIT_LABEL[v as SourceSplit] ?? v}
                  onChange={(source_split) =>
                    set({ source_split: source_split as SourceSplit[] })
                  }
                  className="sm:col-span-2"
                />
              </fieldset>
              <p className="text-xs text-muted-foreground">
                Prefilled from the dashboard. Pick several values in a filter to
                include any of them; changes here apply to the report only.
                {options.isError && (
                  <span className="block text-destructive">
                    Filter values unavailable
                  </span>
                )}
              </p>
            </section>

            <section className="flex flex-col gap-2.5">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-[0.7rem] font-semibold tracking-[0.08em] text-muted-foreground uppercase">
                  Sections · {sections.length} of {SECTIONS.length}
                </h3>
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={step === "generating"}
                  onClick={() =>
                    setSections(
                      sections.length === SECTIONS.length ? [] : ALL_SECTIONS
                    )
                  }
                >
                  {sections.length === SECTIONS.length
                    ? "Clear all"
                    : "Select all"}
                </Button>
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {SECTIONS.map((section) => {
                  const checked = sections.includes(section.key)
                  return (
                    <label
                      key={section.key}
                      className="flex cursor-pointer items-start gap-3 rounded-xl border bg-card p-3 transition-colors hover:bg-tile has-disabled:cursor-not-allowed has-data-checked:border-primary/50 has-data-checked:bg-primary/5"
                    >
                      <Checkbox
                        className="mt-0.5"
                        checked={checked}
                        disabled={step === "generating"}
                        onCheckedChange={(value) =>
                          toggleSection(section.key, Boolean(value))
                        }
                      />
                      <span className="flex min-w-0 flex-col">
                        <span className="font-medium">{section.label}</span>
                        <span className="text-xs text-muted-foreground">
                          {section.hint}
                        </span>
                      </span>
                    </label>
                  )
                })}
              </div>
            </section>

            {generate.isError &&
              (generate.error as Error).name !== "AbortError" && (
                <p
                  className="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm text-destructive"
                  role="alert"
                >
                  The report could not be generated:{" "}
                  {(generate.error as Error).message}
                </p>
              )}
          </div>
        )}

        <DialogFooter className="border-t pt-4">
          {step === "ready" && file ? (
            <>
              <Button variant="ghost" onClick={() => setStep("configure")}>
                <ArrowLeftIcon data-icon="inline-start" />
                Edit settings
              </Button>
              <Button onClick={() => saveFile(file)} className="font-semibold">
                <DownloadIcon data-icon="inline-start" />
                Download PDF
              </Button>
            </>
          ) : step === "generating" ? (
            <>
              <Button variant="ghost" onClick={() => abort.current?.abort()}>
                Cancel
              </Button>
              <Button disabled className="font-semibold">
                <Spinner data-icon="inline-start" />
                Generating report…
              </Button>
            </>
          ) : (
            <>
              <span className="mr-auto hidden text-xs text-muted-foreground sm:block">
                {periodLabel}
              </span>
              <Button variant="ghost" onClick={() => handleOpenChange(false)}>
                Cancel
              </Button>
              <Button
                onClick={() => generate.mutate()}
                disabled={!sections.length || options.isPending}
                className="font-semibold"
              >
                <FileTextIcon data-icon="inline-start" />
                Generate report
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function ReadyView({
  file,
  period,
  filters,
  sections,
}: {
  file: DownloadedFile
  period: string
  filters: ReportFilters
  sections: number
}) {
  const applied = filterSummary(filters)
  return (
    <div className="flex flex-col items-center gap-4 py-4 text-center">
      <span className="flex size-14 items-center justify-center rounded-full bg-[color:var(--status-good)]/12 text-[color:var(--status-good)]">
        <CheckCircle2Icon className="size-7" />
      </span>
      <div className="flex flex-col gap-1">
        <p className="text-base font-semibold">Your report is ready</p>
        <p className="text-sm text-muted-foreground">
          Generated {format(new Date(), "d MMM yyyy, HH:mm")} · {sections}{" "}
          section{sections === 1 ? "" : "s"}
        </p>
      </div>
      <div className="flex w-full max-w-md items-center gap-3 rounded-xl border bg-tile p-3 text-left">
        <span className="flex size-10 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground">
          <FileTextIcon className="size-5" />
        </span>
        <span className="flex min-w-0 flex-col">
          <span className="truncate font-medium" title={file.filename}>
            {file.filename}
          </span>
          <span className="text-xs text-muted-foreground">
            PDF · {fileSize(file.blob.size)}
          </span>
        </span>
      </div>
      <div className="flex max-w-md flex-wrap justify-center gap-1.5">
        <Badge variant="outline">{period}</Badge>
        {applied.length ? (
          applied.map((item) => (
            <Badge key={item} variant="outline">
              {item}
            </Badge>
          ))
        ) : (
          <Badge variant="outline">All merchants, channels and statuses</Badge>
        )}
      </div>
    </div>
  )
}
