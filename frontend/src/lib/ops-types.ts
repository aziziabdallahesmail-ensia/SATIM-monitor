// Operator screens computed by the backend from the AI engine's stored results
// (backend/src/technocraft_backend/operations.py).

import type { Context } from "@/lib/types"

export type OpsContext = Context & {
  evaluated_through?: string | null
  test_period?: { start_date: string; end_date: string }
  train_period?: { start_date: string; end_date: string }
}

export interface OpsKpis {
  transactions: number
  accepted_value: number | null
  rejection_rate: number | null
  anomalous_days: number
  merchants_affected: number
  episodes: number
}

export interface OpsKpiSet {
  current: OpsKpis
  /** Null when the data has no earlier period of equal length (see `comparison`). */
  previous: OpsKpis | null
  change: Partial<Record<keyof OpsKpis, number | null>>
  comparison?: { available: boolean; start_date: string; end_date: string; data_start: string }
}

export interface MapCell {
  score: number | null
  flagged: number
  signal: string | null
  actual: number
  expected: number | null
  episode: string | null
}

export interface OverviewData {
  context: OpsContext
  /** Set when channel/status filters narrowed the page to merchants with matching transactions. */
  transaction_scope: { payment_channel: string | null; transaction_status: string | null; merchants: number } | null
  kpis: OpsKpiSet
  situation: { level: "calm" | "watch" | "incident"; headline: string; details: string[] }
  daily: { date: string; actual: number; expected: number | null; low: number | null; high: number | null; flagged_merchants: number; holiday: string | null }[]
  map: {
    days: string[]
    holidays: Record<string, string>
    rows: { merchant_id: string; category: string; days: (MapCell | null)[] }[]
    threshold_open: number
    threshold_extend: number
  }
  by_type: { signal: string; label: string; owner: string | null; days: number; episodes: number }[]
  channels: { channel: string; payments: number; rejected: number; rate: number | null }[]
  priorities: {
    rank: number
    incident_id: string
    title: string
    scope: string
    status: string
    owner: string | null
    priority_score: number | null
    impact_dzd: number | null
    start: string
    end: string
    n_merchants: number
    anomaly_ids: string[]
    official_type: string
  }[]
}

export interface RateCell {
  rate: number | null
  payments: number
  rejected: number
}

export interface RootCauseData {
  context: OpsContext
  days: string[]
  holidays: Record<string, string>
  channel_day: { channel: string; days: (RateCell | null)[] }[]
  category_day: { category: string; days: ({ ratio: number | null; actual: number; usual: number | null } | null)[] }[]
  focus_day: string
  worst_day: string
  channel_hour: { channel: string; hours: (RateCell | null)[] }[]
  flagged_per_day: { date: string; merchants: number; holiday: string | null }[]
}

export type HealthStatus = "Healthy" | "Under watch" | "Needs action" | "Unknown"

export interface MerchantHealth {
  merchant_id: string
  category: string
  health: number | null
  min_health: number | null
  status: HealthStatus
  transactions: number
  accepted_value: number | null
  anomaly_days: number
  episodes: number
  last_flagged: string | null
  worst_type: string | null
  worst_criticality: string | null
  spark: (number | null)[]
  spark_flagged: number[]
}

export interface MerchantDirectory {
  context: OpsContext
  days: string[]
  counts: Record<"Healthy" | "Under watch" | "Needs action", number>
  items: MerchantHealth[]
}

export interface MerchantEpisode {
  anomaly_id: string
  start: string
  end: string
  days: number
  type: string | null
  owner: string | null
  criticality: string
  peak_score: number | null
  impact_dzd: number | null
  headline: string | null
  network_incident: string | null
}

export interface MerchantOps {
  context: OpsContext
  merchant_id: string
  category: string | null
  health: number | null
  status: HealthStatus
  kpis: OpsKpiSet
  daily: { date: string; actual: number; expected: number | null; low: number | null; high: number | null; flagged: number; score: number | null; signal: string | null; health: number | null; episode: string | null; holiday: string | null }[]
  episodes: MerchantEpisode[]
  hour_day: { days: string[]; hours: number[][] } | null
}

export interface DayHours {
  merchant_id: string
  date: string
  reference_days: number
  hours: { hour: number; accepted: number; rejected: number; other: number; typical: number | null }[]
}

export interface ValueCaseInputs {
  period: { start_date: string; end_date: string; days: number }
  merchants: number
  episodes_observed: number
  episodes_per_year: number
  median_impact_dzd: number
  mean_impact_dzd: number
  mean_episode_days: number
  accepted_value_per_day: number
  detection: {
    engine: { recall: number | null; precision: number | null; held_out_f1: number | null; mean_detection_delay_days: number | null }
    three_sigma: { recall: number | null; precision: number | null; mean_detection_delay_days: number | null }
    measured_on: string
  }
}

// ---------------------------------------------------------------- root-cause explainer (SHAP)
export type RootFamily = "activity" | "amounts" | "quality" | "network" | "calendar"

export interface RootDriver {
  feature?: string
  label: string
  family: RootFamily
  display: string
  phi: number
}

export interface RootVerdict {
  family: RootFamily
  label: string
  share: number
  confidence: "High" | "Medium" | "Low"
  shares: Partial<Record<RootFamily, number>>
}

export interface RootRecommendation {
  action: string
  owner: string
  because: string
}

export interface RootExplanation {
  base: number
  score: number
  surrogate?: number
  drivers: RootDriver[]
  verdict: RootVerdict
  recommendations: RootRecommendation[]
  date?: string
  peak_date?: string
  days?: number
}

export interface RootSummary {
  verdict: RootVerdict
  drivers: RootDriver[]
  recommendations: RootRecommendation[]
}

export interface AnomalyRootCause {
  anomaly_id: string
  merchant_id: string
  episode: RootExplanation
  days: Record<string, RootExplanation & { flagged: number }>
  incident: RootSummary | null
  incident_id: string | null
  model: { type: string; families: Record<RootFamily, string>; fidelity: { r2: number; mae_points: number; flag_agreement: number; protocol: string } }
}
