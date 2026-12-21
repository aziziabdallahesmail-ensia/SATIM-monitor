// Filters live in the URL query string, so they survive reloads, bookmarks and
// shared links. Each screen keeps its own filters: sidebar/breadcrumb links
// (`useScreenLink`) reopen a screen as it was left, while drill-down links
// (`useFilterLink`, e.g. clicking a merchant or a bar) carry the current context.

import * as React from "react"
import { useLocation, useSearchParams } from "react-router"

import { replay } from "@/lib/replay"
import type { ActivityFilters, SourceSplit } from "@/lib/types"

export const FILTER_KEYS = [
  "merchant_id",
  "start_date",
  "end_date",
  "merchant_category",
  "payment_channel",
  "transaction_status",
  "source_split",
] as const

export type FilterKey = (typeof FILTER_KEYS)[number]

export function filtersFromSearch(search: URLSearchParams): ActivityFilters {
  const filters: ActivityFilters = {}
  for (const key of FILTER_KEYS) {
    const value = search.get(key)
    if (value) (filters as Record<string, string>)[key] = value
  }
  if (filters.source_split && !["train", "test", "live"].includes(filters.source_split)) {
    delete filters.source_split
  }
  return filters
}

export function filterSearch(filters: ActivityFilters): string {
  const search = new URLSearchParams()
  for (const key of FILTER_KEYS) {
    const value = filters[key]
    if (value) search.set(key, value)
  }
  const text = search.toString()
  return text ? `?${text}` : ""
}

export function countActive(filters: ActivityFilters, ignore: FilterKey[] = []) {
  return FILTER_KEYS.filter((key) => !ignore.includes(key) && filters[key]).length
}

export function useFilters() {
  const [searchParams, setSearchParams] = useSearchParams()
  const filters = React.useMemo(() => filtersFromSearch(searchParams), [searchParams])

  const setFilters = React.useCallback(
    (patch: Partial<Record<FilterKey, string | null | undefined>>) => {
      setSearchParams(
        (current) => {
          const next = new URLSearchParams(current)
          for (const [key, value] of Object.entries(patch)) {
            if (value) next.set(key, value)
            else next.delete(key)
          }
          // Filters change the result set: always go back to the first page.
          next.delete("page")
          return next
        },
        { replace: true }
      )
    },
    [setSearchParams]
  )

  const resetFilters = React.useCallback(
    (keep: FilterKey[] = []) => {
      setSearchParams(
        (current) => {
          const next = new URLSearchParams(current)
          for (const key of FILTER_KEYS) if (!keep.includes(key)) next.delete(key)
          next.delete("page")
          return next
        },
        { replace: true }
      )
    },
    [setSearchParams]
  )

  return { filters, setFilters, resetFilters }
}

/** Build an in-app link that keeps the current global filters. */
export function useFilterLink() {
  const [searchParams] = useSearchParams()
  return React.useCallback(
    (pathname: string, overrides: Partial<Record<FilterKey, string | null>> = {}) => {
      const filters = { ...filtersFromSearch(searchParams), ...overrides } as ActivityFilters
      return `${pathname}${filterSearch(filters)}`
    },
    [searchParams]
  )
}

// Each screen remembers its own filters (for this browser tab). Sidebar and
// breadcrumb navigation restore them; drill-down links (useFilterLink) instead
// carry the current context to the next screen on purpose.
const VIEW_KEY = replay ? `satim.view:${replay.id}:` : "satim.view:"

export function rememberView(pathname: string, search: string) {
  try {
    sessionStorage.setItem(VIEW_KEY + pathname, search)
  } catch {
    // storage unavailable: screens simply open without remembered filters
  }
}

/** Link to a screen with that screen's own last filters (not the current screen's). */
export function useScreenLink() {
  const location = useLocation()
  return React.useCallback(
    (pathname: string) => {
      if (pathname === location.pathname) return pathname + location.search
      try {
        return pathname + (sessionStorage.getItem(VIEW_KEY + pathname) ?? "")
      } catch {
        return pathname
      }
    },
    [location.pathname, location.search]
  )
}

/** Local (per-screen) URL state such as page, sort, search text. */
export function useUrlState<T extends string>(key: string, fallback: T) {
  const [searchParams, setSearchParams] = useSearchParams()
  const value = (searchParams.get(key) as T | null) ?? fallback
  const setValue = React.useCallback(
    (next: T | null, options: { resetPage?: boolean } = {}) => {
      setSearchParams(
        (current) => {
          const params = new URLSearchParams(current)
          if (next === null || next === fallback) params.delete(key)
          else params.set(key, next)
          if (options.resetPage) params.delete("page")
          return params
        },
        { replace: true }
      )
    },
    [key, fallback, setSearchParams]
  )
  return [value, setValue] as const
}

export const SPLIT_LABEL: Record<SourceSplit, string> = {
  train: "Historical (train)",
  test: "Evaluation (test)",
  live: "Live",
}
