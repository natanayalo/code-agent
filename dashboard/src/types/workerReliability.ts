interface OperationalCost {
  cost_coverage_rate: number;
  unknown_cost_count: number;
  pricing_versions?: string[];
  cost_per_attempted_task_usd: number | null;
  cost_per_verified_delivery_usd: number | null;
  cost_per_attempted_task_credits: number | null;
  cost_per_verified_delivery_credits: number | null;
  total_tokens?: number | null;
  tokens_per_attempted_task?: number | null;
  tokens_per_verified_delivery?: number | null;
  uncached_input_tokens?: number | null;
  cached_input_tokens?: number | null;
  cached_input_share?: number | null;
}

export interface WorkerWindowMetrics {
  attempted_tasks: number;
  verified_delivery_rate: number;
  workflow_completion_rate: number;
  missing_verification_count: number;
  first_pass_success_rate: number;
  intervention_rate: number;
  median_latency_seconds: number | null;
  p90_latency_seconds: number | null;
  failure_reasons: Record<string, number>;
  cost: OperationalCost;
}

export interface ConfidenceInterval {
  point_estimate: number;
  ci_low: number;
  ci_high: number;
}

interface ArmCoverage {
  cost_coverage_rate: number;
  unknown_cost_count: number;
}

export interface ReliabilityComparison {
  baseline_worker: string;
  candidate_worker: string;
  valid_pairs: number;
  next_checkpoint: number | null;
  decision_checkpoint: number | null;
  decision_status: string;
  exclusion_reasons: Record<string, number>;
  verified_delivery_diff: ConfidenceInterval | null;
  cost_ratio: ConfidenceInterval | null;
  cost_suppression_reason: string | null;
  baseline?: ArmCoverage;
  candidate?: ArmCoverage;
}

export interface QuotaWindow {
  bucket: string;
  label: string;
  window_kind: 'five_hour' | 'weekly' | 'other';
  remaining_percent: number | null;
  used_percent: number | null;
  resets_at: string | null;
}

export interface ProviderQuotaSnapshot {
  provider: string;
  status: 'ok' | 'unavailable';
  reason: string | null;
  plan_type: string | null;
  windows: QuotaWindow[];
}

export interface ReliabilitySnapshot {
  snapshot_id: string;
  comparison_version: string;
  policy_version?: string;
  status: string;
  computed_at: string;
  error_message: string | null;
  payload: {
    operational?: Record<'30d' | '90d', { providers: Record<string, WorkerWindowMetrics> }>;
    comparison?: ReliabilityComparison;
    quotas?: Record<string, ProviderQuotaSnapshot>;
  };
}

export interface ReliabilityView {
  latest_good: ReliabilitySnapshot | null;
  latest_refresh: ReliabilitySnapshot | null;
  stale: boolean;
}
