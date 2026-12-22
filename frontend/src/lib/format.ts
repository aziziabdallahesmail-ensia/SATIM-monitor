// Display formatting. The dataset carries no currency field, so amounts are shown
// as plain numbers (the backend does not infer a currency either).

import { format, formatDistanceToNowStrict, parseISO } from "date-fns"

import type { AnomalyType, Criticality } from "@/lib/types"

const integer = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 })
const decimal = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 })

export function toNumber(value: string | number | null | undefined): number | null {
  if (value === null || value === undefined || value === "") return null
  const n = typeof value === "number" ? value : Number(value)
  return Number.isFinite(n) ? n : null
}

export function fmtInt(value: number | string | null | undefined) {
  const n = toNumber(value)
  return n === null ? "—" : integer.format(n)
}

export function fmtAmount(value: number | string | null | undefined) {
  const n = toNumber(value)
  return n === null ? "—" : decimal.format(n)
}

export function fmtCompact(value: number | string | null | undefined) {
  const n = toNumber(value)
  return n === null ? "—" : compact.format(n)
}

const compactAmount = new Intl.NumberFormat("en-US", { notation: "compact", minimumFractionDigits: 1, maximumFractionDigits: 2 })

/** Large amounts as 104.89M; small ones keep 2 decimals. */
export function fmtBigAmount(value: number | string | null | undefined) {
  const n = toNumber(value)
  if (n === null) return "—"
  return Math.abs(n) >= 100_000 ? compactAmount.format(n) : decimal.format(n)
}

export function fmtPercent(rate: number | null | undefined, digits = 1) {
  return rate === null || rate === undefined ? "—" : `${(rate * 100).toFixed(digits)}%`
}

export function fmtChange(value: number | null | undefined) {
  if (value === null || value === undefined) return "—"
  const sign = value > 0 ? "+" : ""
  return `${sign}${value.toFixed(1)}%`
}

export function fmtDate(value: string | null | undefined) {
  if (!value) return "—"
  return format(parseISO(value), "d MMM yyyy")
}

const algiersTime = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Africa/Algiers",
  day: "numeric", month: "short", year: "numeric",
  hour: "2-digit", minute: "2-digit", second: "2-digit",
})

export function fmtDateTime(value: string | null | undefined) {
  if (!value) return "—"
  const date = parseISO(value)
  return Number.isNaN(date.getTime()) ? "—" : algiersTime.format(date)
}

export function fmtRelative(value: string | number | null | undefined) {
  if (!value) return "never"
  const date = typeof value === "number" ? new Date(value) : parseISO(value)
  return `${formatDistanceToNowStrict(date)} ago`
}

/** Readable label for category values; the cleaning step stores absent values as __MISSING__. */
export function displayKey(value: string) {
  return value === "__MISSING__" ? "Not recorded" : value
}

export function humanize(value: string) {
  return value.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase())
}

// Plain-language names for the B1 anomaly taxonomy. Operational wording only.
export const ANOMALY_TYPE_LABEL: Record<AnomalyType, string> = {
  DROP_VOLUME: "Sudden activity drop",
  SPIKE_AMOUNT: "Unusual amount surge",
  SPIKE_DECLINED: "Rejection rate spike",
  INTERRUPTION: "Activity interruption",
  ATYPICAL_SURGE: "Atypical volume surge",
}

export const ANOMALY_TYPE_HINT: Record<AnomalyType, string> = {
  DROP_VOLUME: "Transaction count fell far below the merchant's usual level (S1).",
  SPIKE_AMOUNT: "Transaction amounts rose well above the usual level (S2).",
  SPIKE_DECLINED: "A much larger share of transactions was rejected than usual (S3).",
  INTERRUPTION: "The merchant stopped processing transactions unexpectedly (S4).",
  ATYPICAL_SURGE: "Activity differs strongly from the merchant's own history (S2/S5).",
}

export const CRITICALITY_ORDER: Criticality[] = ["critical", "high", "medium", "low"]

export const QUALITY_FLAG_LABEL: Record<string, string> = {
  card_identifier_unavailable: "Card identifier missing in source",
  amount_imputed: "Amount missing — replaced with training median",
  negative_amount: "Negative amount (kept, e.g. reversal)",
  payment_channel_missing: "Payment channel missing",
  payment_channel_unknown: "Payment channel not seen in training",
  merchant_category_missing: "Merchant category missing",
  merchant_category_unknown: "Merchant category not seen in training",
  transaction_status_missing: "Status missing",
  transaction_status_unknown: "Status not seen in training",
}

export function qualityFlagLabel(flag: string) {
  return QUALITY_FLAG_LABEL[flag] ?? humanize(flag)
}

/** Money for people: "534K DZD", "3.97M DZD", "870 DZD" (no decimals). */
export function fmtMoney(value: number | string | null | undefined) {
  const n = toNumber(value)
  if (n === null) return "—"
  return Math.abs(n) >= 10_000 ? `${compactAmount.format(n)} DZD` : `${integer.format(Math.round(n))} DZD`
}
