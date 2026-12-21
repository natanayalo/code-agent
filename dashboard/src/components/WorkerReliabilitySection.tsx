import { useEffect, useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { api } from '../services/api';
import type {
  ConfidenceInterval,
  ProviderQuotaSnapshot,
  ReliabilityComparison,
  WorkerWindowMetrics,
} from '../types/workerReliability';

const FAST_POLL_INTERVAL_MS = 2500;
const DEFAULT_POLL_INTERVAL_MS = 60_000;
const REFRESH_TIMEOUT_MS = 90_000;

const percent = (value: number) => `${(value * 100).toFixed(1)}%`;
const duration = (value: number | null) => value === null ? 'Unavailable' : `${value.toFixed(1)} s`;
const usd = (value: number | null) => value === null ? 'Unavailable' : `$${value.toFixed(2)}`;
const credits = (value: number | null) => value === null ? 'Unavailable' : `${value.toFixed(2)} credits`;
const tokens = (value: number | null | undefined) => {
  if (value === null || value === undefined) return 'Unavailable';
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(2)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}k`;
  return `${Math.round(value)}`;
};
const humanize = (value: string) => value.replaceAll('_', ' ');
const costReasons: Record<string, string> = {
  insufficient_cost_coverage: 'Each worker needs at least 90% cost coverage.',
  cost_unit_mismatch: 'The workers report different accounting units.',
  zero_verified_deliveries: 'Each worker needs at least one verified delivery.',
};

function counts(values: Record<string, number>) {
  return Object.entries(values).map(([label, count]) => `${humanize(label)} (${count})`).join(', ');
}

function interval(value: ConfidenceInterval, format: (amount: number) => string) {
  return `${format(value.point_estimate)} (CI ${format(value.ci_low)} to ${format(value.ci_high)})`;
}

function Comparison({ comparison }: { comparison: ReliabilityComparison }) {
  const { verified_delivery_diff: difference, cost_ratio: ratio, cost_suppression_reason: reason } = comparison;
  return (
    <div>
      <h4>Paired benchmarks</h4>
      <p>{comparison.candidate_worker} compared with {comparison.baseline_worker}</p>
      <p>
        {comparison.valid_pairs} valid pairs
        {comparison.next_checkpoint !== null && ` · Next checkpoint ${comparison.next_checkpoint}`}
        {comparison.decision_checkpoint !== null && ` · Decision checkpoint ${comparison.decision_checkpoint}`}
        {' · '}{humanize(comparison.decision_status)}
      </p>
      {difference && <p>Verified delivery difference {interval(difference, (value) => `${(value * 100).toFixed(1)} pp`)}</p>}
      {ratio && <p>Cost per verified delivery ratio {interval(ratio, (value) => value.toFixed(2))}</p>}
      {reason && <p>Cost comparison unavailable. {costReasons[reason.split(':')[0]] ?? humanize(reason)}</p>}
      {comparison.baseline && comparison.candidate && (
        <p>
          Cost coverage {comparison.baseline_worker} {percent(comparison.baseline.cost_coverage_rate)}
          {' '}({comparison.baseline.unknown_cost_count} unknown)
          {' · '}{comparison.candidate_worker} {percent(comparison.candidate.cost_coverage_rate)}
          {' '}({comparison.candidate.unknown_cost_count} unknown)
        </p>
      )}
      {Object.keys(comparison.exclusion_reasons).length > 0 && <p>Excluded pairs {counts(comparison.exclusion_reasons)}</p>}
    </div>
  );
}

function QuotaStrip({ quotas }: { quotas: Record<string, ProviderQuotaSnapshot> }) {
  return (
    <div className="metrics-details-grid" aria-label="Subscription quotas">
      {Object.entries(quotas).map(([name, quota]) => (
        <div key={name} className="metric-detail-card card">
          <h4>
            {name} quota{quota.plan_type ? ` (${quota.plan_type})` : ''}
          </h4>
          {quota.status !== 'ok' ? (
            <p>Unavailable{quota.reason ? ` (${humanize(quota.reason)})` : ''}</p>
          ) : (
            <dl>
              {quota.windows.map((win) => (
                <div key={`${win.bucket}-${win.label}`}>
                  <dt>{win.bucket} · {win.label}</dt>
                  <dd>
                    {win.remaining_percent !== null ? `${win.remaining_percent.toFixed(0)}% remaining` : 'Unavailable'}
                    {win.resets_at ? ` · resets ${new Date(win.resets_at).toLocaleString()}` : ''}
                  </dd>
                </div>
              ))}
            </dl>
          )}
        </div>
      ))}
    </div>
  );
}

function OperationalWorker({ name, metrics }: { name: string; metrics: WorkerWindowMetrics }) {
  const { cost } = metrics;
  const pricingVersions = cost.pricing_versions ?? [];
  return (
    <div className="metric-detail-card card">
      <h4>{name}</h4>
      <dl>
        <dt>Attempted tasks</dt><dd>{metrics.attempted_tasks}</dd>
        <dt>Verified delivery</dt><dd>{percent(metrics.verified_delivery_rate)}</dd>
        <dt>Missing verification</dt><dd>{metrics.missing_verification_count}</dd>
        <dt>Workflow completion</dt><dd>{percent(metrics.workflow_completion_rate)}</dd>
        <dt>First-pass success</dt><dd>{percent(metrics.first_pass_success_rate)}</dd>
        <dt>Intervention rate</dt><dd>{percent(metrics.intervention_rate)}</dd>
        <dt>Median and p90 latency</dt><dd>{duration(metrics.median_latency_seconds)} / {duration(metrics.p90_latency_seconds)}</dd>
        <dt>Cost coverage</dt><dd>{percent(cost.cost_coverage_rate)} · {cost.unknown_cost_count} unknown</dd>
        <dt>Tokens per attempt / verified delivery</dt>
        <dd>
          {tokens(cost.tokens_per_attempted_task)} / {tokens(cost.tokens_per_verified_delivery)}
          {cost.cached_input_share !== null && cost.cached_input_share !== undefined
            ? ` · ${percent(cost.cached_input_share)} cached`
            : ''}
        </dd>
        <dt>Billed USD per attempt / verified delivery</dt>
        <dd>{usd(cost.cost_per_attempted_task_usd)} / {usd(cost.cost_per_verified_delivery_usd)}</dd>
        <dt>Estimated credits per attempt / verified delivery</dt>
        <dd>
          {credits(cost.cost_per_attempted_task_credits)} / {credits(cost.cost_per_verified_delivery_credits)}
          {pricingVersions.length > 0 && ` · Pricing ${pricingVersions.join(', ')}`}
        </dd>
        {Object.keys(metrics.failure_reasons).length > 0 && <><dt>Failure reasons</dt><dd>{counts(metrics.failure_reasons)}</dd></>}
      </dl>
    </div>
  );
}

export function WorkerReliabilitySection({ snapshotId }: { snapshotId?: string }) {
  const [window, setWindow] = useState<'30d' | '90d'>('30d');
  const [requestedAfter, setRequestedAfter] = useState<string | null>(null);
  const [requestedAtMs, setRequestedAtMs] = useState<number | null>(null);
  const [refreshTimedOut, setRefreshTimedOut] = useState(false);
  const latest = useQuery({
    queryKey: ['worker-reliability'],
    queryFn: () => api.getWorkerReliability(),
    enabled: !snapshotId,
    refetchInterval: (query) => {
      const computed = query.state.data?.latest_refresh?.computed_at ?? '';
      const waiting = requestedAfter !== null && computed === requestedAfter;
      if (!waiting || requestedAtMs === null || refreshTimedOut) {
        return DEFAULT_POLL_INTERVAL_MS;
      }
      return Date.now() - requestedAtMs < REFRESH_TIMEOUT_MS
        ? FAST_POLL_INTERVAL_MS
        : DEFAULT_POLL_INTERVAL_MS;
    },
  });
  const pinned = useQuery({
    queryKey: ['worker-reliability', snapshotId],
    queryFn: () => api.getWorkerReliabilitySnapshot(snapshotId!),
    enabled: Boolean(snapshotId),
  });
  const refresh = useMutation({
    mutationFn: () => api.refreshWorkerReliability(),
    onSuccess: () => {
      setRequestedAfter(latest.data?.latest_refresh?.computed_at ?? '');
      setRequestedAtMs(Date.now());
      setRefreshTimedOut(false);
      void latest.refetch();
    },
  });
  const query = snapshotId ? pinned : latest;
  const snapshot = snapshotId ? pinned.data : latest.data?.latest_good;
  const recent = snapshotId ? pinned.data : latest.data?.latest_refresh;
  const isAwaitingRefresh = requestedAfter !== null && requestedAfter === (recent?.computed_at ?? '');
  useEffect(() => {
    if (!isAwaitingRefresh || requestedAtMs === null) {
      return;
    }
    const remaining = Math.max(0, REFRESH_TIMEOUT_MS - (Date.now() - requestedAtMs));
    const timer = globalThis.setTimeout(() => setRefreshTimedOut(true), remaining);
    return () => globalThis.clearTimeout(timer);
  }, [isAwaitingRefresh, requestedAtMs]);
  const providers = snapshot?.payload.operational?.[window].providers ?? {};
  return (
    <section className="metric-detail-card card" aria-labelledby="worker-reliability-heading">
      <h3 id="worker-reliability-heading">Worker Reliability and Cost</h3>
      {snapshotId ? <Link to="/metrics">View latest snapshot</Link> : (
        <button className="btn-primary" disabled={refresh.isPending} onClick={() => refresh.mutate()}>
          Refresh reliability
        </button>
      )}
      {refresh.isError && <p role="alert">{refresh.error.message}</p>}
      {isAwaitingRefresh && (
        <p role="status">
          {refreshTimedOut
            ? 'Refresh is taking longer than expected; click Refresh reliability to try again.'
            : 'Refresh requested.'}
        </p>
      )}
      {recent?.status === 'failed' && <p role="alert">{recent.error_message ?? 'Reliability refresh failed.'}</p>}
      {snapshot && latest.data?.stale && <p role="status">Showing the last successful snapshot.</p>}
      {query.isPending && <p>Loading reliability metrics…</p>}
      {query.isError && <p role="alert">{query.error.message}</p>}
      {!snapshot && !query.isPending && !query.isError && <p>No successful reliability refresh yet.</p>}
      {snapshot && (
        <>
          <p>
            Snapshot from {new Date(snapshot.computed_at).toLocaleString()}
            {snapshot.policy_version && ` · Policy ${snapshot.policy_version}`}
            {snapshot.comparison_version && ` · Cohort ${snapshot.comparison_version}`}
          </p>
          {snapshot.payload.quotas && Object.keys(snapshot.payload.quotas).length > 0 && (
            <QuotaStrip quotas={snapshot.payload.quotas} />
          )}
          <div role="group" aria-label="Live traffic window">
            <button aria-pressed={window === '30d'} onClick={() => setWindow('30d')}>30 days</button>
            <button aria-pressed={window === '90d'} onClick={() => setWindow('90d')}>90 days</button>
          </div>
          <div className="metrics-details-grid">
            {Object.entries(providers).map(([name, metrics]) => <OperationalWorker key={name} name={name} metrics={metrics} />)}
          </div>
          {Object.keys(providers).length === 0 && <p>No live tasks in this window.</p>}
          {snapshot.payload.comparison && <Comparison comparison={snapshot.payload.comparison} />}
        </>
      )}
    </section>
  );
}
