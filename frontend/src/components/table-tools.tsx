import { ArrowDownIcon, ArrowUpDownIcon, ArrowUpIcon, ChevronLeftIcon, ChevronRightIcon, DownloadIcon } from "lucide-react"
import * as React from "react"

import { Button } from "@/components/ui/button"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { TableHead } from "@/components/ui/table"
import { fmtInt } from "@/lib/format"
import { cn } from "cn"

export function SortableHead<T extends string>({
  column,
  sortBy,
  order,
  onSort,
  children,
  className,
}: {
  column: T
  sortBy: T
  order: "asc" | "desc"
  onSort: (column: T, order: "asc" | "desc") => void
  children: React.ReactNode
  className?: string
}) {
  const active = column === sortBy
  const Icon = !active ? ArrowUpDownIcon : order === "asc" ? ArrowUpIcon : ArrowDownIcon
  return (
    <TableHead className={className} aria-sort={active ? (order === "asc" ? "ascending" : "descending") : "none"}>
      <button
        type="button"
        className={cn(
          "-mx-1.5 inline-flex items-center gap-1 rounded-md px-1.5 py-1 hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none",
          active && "text-foreground",
          className?.includes("text-right") && "flex-row-reverse"
        )}
        onClick={() => onSort(column, active && order === "desc" ? "asc" : "desc")}
      >
        {children}
        <Icon className={cn("size-3.5", !active && "opacity-40")} aria-hidden />
      </button>
    </TableHead>
  )
}

export function Pager({
  total,
  page,
  pageSize,
  onPage,
  onPageSize,
  sizes = [25, 50, 100],
}: {
  total: number
  page: number
  pageSize: number
  onPage: (page: number) => void
  onPageSize?: (size: number) => void
  sizes?: number[]
}) {
  const pages = Math.max(1, Math.ceil(total / pageSize))
  const from = total ? (page - 1) * pageSize + 1 : 0
  const to = Math.min(total, page * pageSize)
  return (
    <nav className="flex flex-wrap items-center justify-between gap-2 text-sm" aria-label="Pagination">
      <span className="text-muted-foreground">
        {fmtInt(from)}–{fmtInt(to)} of {fmtInt(total)}
      </span>
      <div className="flex items-center gap-2">
        {onPageSize && (
          <Select value={String(pageSize)} onValueChange={(v) => onPageSize(Number(v))}>
            <SelectTrigger size="sm" aria-label="Rows per page" className="w-24">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {sizes.map((size) => (
                <SelectItem key={size} value={String(size)}>
                  {size} / page
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
        <Button variant="outline" size="icon-sm" disabled={page <= 1} onClick={() => onPage(page - 1)} aria-label="Previous page">
          <ChevronLeftIcon />
        </Button>
        <span className="min-w-16 text-center tabular-nums">
          {page} / {pages}
        </span>
        <Button variant="outline" size="icon-sm" disabled={page >= pages} onClick={() => onPage(page + 1)} aria-label="Next page">
          <ChevronRightIcon />
        </Button>
      </div>
    </nav>
  )
}

/** Client-side CSV export of rows already returned by the backend (no card data exists in them). */
export function downloadCsv(filename: string, rows: Record<string, unknown>[]) {
  if (!rows.length) return
  const columns = Object.keys(rows[0])
  const escape = (value: unknown) => {
    const text = Array.isArray(value) ? value.join("; ") : value == null ? "" : String(value)
    return /[",\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text
  }
  const csv = [columns.join(","), ...rows.map((row) => columns.map((c) => escape(row[c])).join(","))].join("\n")
  const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }))
  const anchor = document.createElement("a")
  anchor.href = url
  anchor.download = filename
  anchor.click()
  URL.revokeObjectURL(url)
}

export function ExportButton({ onClick, disabled, label = "Export page" }: { onClick: () => void; disabled?: boolean; label?: string }) {
  return (
    <Button variant="outline" size="sm" onClick={onClick} disabled={disabled}>
      <DownloadIcon data-icon="inline-start" />
      {label}
    </Button>
  )
}

/** Clickable table row that also works with the keyboard. */
export function rowProps(onOpen: () => void) {
  return {
    tabIndex: 0,
    role: "link" as const,
    className: "cursor-pointer focus-visible:bg-muted focus-visible:outline-none",
    onClick: onOpen,
    onKeyDown: (event: React.KeyboardEvent) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault()
        onOpen()
      }
    },
  }
}

/**
 * Show the first `step` rows, then reveal more on demand. Nothing is dropped:
 * filters, search and export still work on every row. Resets when `resetKey` changes.
 */
export function useShowMore<T>(items: T[], resetKey: string, step = 10) {
  const [state, setState] = React.useState({ key: resetKey, count: step })
  const count = state.key === resetKey ? state.count : step
  return {
    visible: items.slice(0, count),
    shown: Math.min(count, items.length),
    total: items.length,
    step,
    more: () => setState({ key: resetKey, count: count + step }),
    all: () => setState({ key: resetKey, count: items.length }),
    less: () => setState({ key: resetKey, count: step }),
  }
}

export function ShowMore({ state, noun }: { state: ReturnType<typeof useShowMore>; noun: string }) {
  const { shown, total, step } = state
  if (total <= step) return null
  const left = total - shown
  return (
    <div className="flex flex-wrap items-center justify-center gap-2 text-sm">
      <span className="text-muted-foreground">
        Showing {fmtInt(shown)} of {fmtInt(total)} {noun}
      </span>
      {left > 0 ? (
        <>
          <Button variant="outline" size="sm" onClick={state.more}>
            Show {fmtInt(Math.min(step, left))} more
          </Button>
          {left > step && (
            <Button variant="ghost" size="sm" onClick={state.all}>
              Show all
            </Button>
          )}
        </>
      ) : (
        <Button variant="ghost" size="sm" onClick={state.less}>
          Show less
        </Button>
      )}
    </div>
  )
}
