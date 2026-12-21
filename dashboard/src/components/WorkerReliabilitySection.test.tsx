import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../services/api';
import type { ReliabilitySnapshot, WorkerWindowMetrics } from '../types/workerReliability';
import { WorkerReliabilitySection } from './WorkerReliabilitySection';

vi.mock('../services/api', () => ({
  api: {
    getWorkerReliability: vi.fn(),
    getWorkerReliabilitySnapshot: vi.fn(),
    refreshWorkerReliability: vi.fn(),
  },
}));

const worker: WorkerWindowMetrics = {
  attempted_tasks: 10,
  verified_delivery_rate: 0.6,
  workflow_completion_rate: 0.9,
  missing_verification_count: 3,
  first_pass_success_rate: 0.7,
  intervention_rate: 0.1,
  median_latency_seconds: 11,
  p90_latency_seconds: 33,
  failure_reasons: { worker_failed: 1 },
  cost: {
    cost_coverage_rate: 0.8,
    unknown_cost_count: 2,
    cost_per_attempted_task_usd: null,
    cost_per_verified_delivery_usd: null,
    cost_per_attempted_task_credits: 1,
    cost_per_verified_delivery_credits: 2,
    pricing_versions: ['pricing-v1', 'pricing-v2'],
    tokens_per_attempted_task: 12400,
    tokens_per_verified_delivery: 24800,
    cached_input_share: 0.425,
  },
};
const snapshot: ReliabilitySnapshot = {
  snapshot_id: 'snapshot-1',
  comparison_version: 'cohort-1',
  policy_version: 'worker-reliability-policy-v1',
  status: 'ready',
  computed_at: '2026-12-18T08:00:00Z',
  error_message: null,
  payload: {
    operational: {
      '30d': { providers: { codex: worker } },
      '90d': { providers: { codex: { ...worker, attempted_tasks: 25 } } },
    },
    comparison: {
      baseline_worker: 'codex',
      candidate_worker: 'antigravity',
      valid_pairs: 20,
      decision_checkpoint: null,
      next_checkpoint: 40,
      decision_status: 'pilot_complete_collecting',
      exclusion_reasons: { invalid_fixture: 1 },
      verified_delivery_diff: { point_estimate: 0.1, ci_low: -0.05, ci_high: 0.2 },
      cost_ratio: null,
      cost_suppression_reason: 'insufficient_cost_coverage:baseline=0.8,candidate=0.9',
    },
  },
};

function view(snapshotId?: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter><WorkerReliabilitySection snapshotId={snapshotId} /></MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('WorkerReliabilitySection', () => {
  beforeEach(() => vi.resetAllMocks());
  afterEach(() => vi.useRealTimers());

  it('keeps the last good trends after refresh failure and switches windows', async () => {
    vi.mocked(api.getWorkerReliability).mockResolvedValue({
      latest_good: snapshot,
      latest_refresh: { ...snapshot, status: 'failed', error_message: 'Refresh failed.' },
      stale: true,
    });
    vi.mocked(api.refreshWorkerReliability).mockResolvedValue({ status: 'requested' });
    view();
    expect(await screen.findByText('Refresh failed.')).toBeVisible();
    expect(screen.getByText('Showing the last successful snapshot.')).toBeVisible();
    expect(screen.getByText(/Policy worker-reliability-policy-v1/)).toBeVisible();
    expect(screen.getByText(/Cohort cohort-1/)).toBeVisible();
    expect(screen.getByText(/1\.00 credits \/ 2\.00 credits · Pricing pricing-v1, pricing-v2/)).toBeVisible();
    expect(screen.getByText(/12\.4k \/ 24\.8k · 42\.5% cached/)).toBeVisible();
    expect(screen.getByText('80.0% · 2 unknown')).toBeVisible();
    expect(screen.getByText(/10.0 pp \(CI -5.0 pp to 20.0 pp\)/)).toBeVisible();
    expect(screen.getByText(/Each worker needs at least 90%/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '90 days' }));
    expect(screen.getByText('25')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Refresh reliability' }));
    await waitFor(() => expect(api.refreshWorkerReliability).toHaveBeenCalledOnce());
  });

  it('stops fast polling and shows a timeout notice after 90 seconds', async () => {
    vi.useFakeTimers();
    vi.mocked(api.getWorkerReliability).mockResolvedValue({
      latest_good: snapshot,
      latest_refresh: snapshot,
      stale: false,
    });
    vi.mocked(api.refreshWorkerReliability).mockResolvedValue({ status: 'requested' });
    view();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByText(/Policy worker-reliability-policy-v1/)).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: 'Refresh reliability' }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByText('Refresh requested.')).toBeVisible();
    const callsAfterClick = vi.mocked(api.getWorkerReliability).mock.calls.length;

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });
    expect(vi.mocked(api.getWorkerReliability).mock.calls.length).toBeGreaterThan(callsAfterClick);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(87_500);
    });
    expect(
      screen.getByText('Refresh is taking longer than expected; click Refresh reliability to try again.'),
    ).toBeVisible();
    expect(screen.queryByText('Refresh requested.')).not.toBeInTheDocument();

    const callsAtTimeout = vi.mocked(api.getWorkerReliability).mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(vi.mocked(api.getWorkerReliability).mock.calls.length).toBe(callsAtTimeout);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(50_000);
    });
    expect(vi.mocked(api.getWorkerReliability).mock.calls.length).toBe(callsAtTimeout + 1);
  });

  it('loads a pinned snapshot directly', async () => {
    vi.mocked(api.getWorkerReliabilitySnapshot).mockResolvedValue(snapshot);
    view(snapshot.snapshot_id);
    expect(await screen.findByText('Paired benchmarks')).toBeVisible();
    expect(api.getWorkerReliabilitySnapshot).toHaveBeenCalledWith(snapshot.snapshot_id);
    expect(api.getWorkerReliability).not.toHaveBeenCalled();
    expect(screen.getByRole('link', { name: 'View latest snapshot' })).toHaveAttribute('href', '/metrics');
  });

  it('formats token burn edge values and omits cached share when missing', async () => {
    const edgeSnapshot: ReliabilitySnapshot = {
      ...snapshot,
      payload: {
        operational: {
          '30d': {
            providers: {
              small: {
                ...worker,
                cost: {
                  ...worker.cost,
                  tokens_per_attempted_task: 500,
                  tokens_per_verified_delivery: 1_500_000,
                  cached_input_share: null,
                },
              },
              missing: {
                ...worker,
                cost: {
                  ...worker.cost,
                  tokens_per_attempted_task: null,
                  tokens_per_verified_delivery: undefined,
                  cached_input_share: undefined,
                },
              },
            },
          },
          '90d': { providers: {} },
        },
      },
    };
    vi.mocked(api.getWorkerReliabilitySnapshot).mockResolvedValue(edgeSnapshot);
    view('snapshot-edge');
    expect(await screen.findByText('500 / 1.50M')).toBeVisible();
    const tokenLabels = screen.getAllByText('Tokens per attempt / verified delivery');
    expect(tokenLabels[1].nextElementSibling).toHaveTextContent('Unavailable / Unavailable');
    expect(screen.queryByText(/cached/)).not.toBeInTheDocument();
  });

  it('renders available and unavailable subscription quota snapshots', async () => {
    const quotaSnapshot: ReliabilitySnapshot = {
      ...snapshot,
      payload: {
        ...snapshot.payload,
        quotas: {
          antigravity: {
            provider: 'antigravity',
            status: 'ok',
            reason: null,
            plan_type: null,
            windows: [
              {
                bucket: 'Gemini Models',
                label: 'Weekly Limit Remaining',
                window_kind: 'weekly',
                remaining_percent: 56,
                used_percent: 44,
                resets_at: '2026-12-26T21:55:29Z',
              },
              {
                bucket: 'Gemini Models',
                label: 'Custom Window',
                window_kind: 'other',
                remaining_percent: null,
                used_percent: null,
                resets_at: null,
              },
            ],
          },
          codex: {
            provider: 'codex',
            status: 'ok',
            reason: null,
            plan_type: 'plus',
            windows: [
              {
                bucket: 'codex',
                label: 'Weekly Limit',
                window_kind: 'weekly',
                remaining_percent: 99,
                used_percent: 1,
                resets_at: '2026-12-27T07:31:02Z',
              },
            ],
          },
          offline: {
            provider: 'offline',
            status: 'unavailable',
            reason: 'auth_not_mounted',
            plan_type: null,
            windows: [],
          },
          blank: {
            provider: 'blank',
            status: 'unavailable',
            reason: null,
            plan_type: null,
            windows: [],
          },
        },
      },
    };
    vi.mocked(api.getWorkerReliabilitySnapshot).mockResolvedValue(quotaSnapshot);
    view('snapshot-quota');
    expect(await screen.findByLabelText('Subscription quotas')).toBeVisible();
    expect(screen.getByText('codex quota (plus)')).toBeVisible();
    expect(screen.getByText(/56% remaining · resets/)).toBeVisible();
    expect(screen.getByText(/99% remaining · resets/)).toBeVisible();
    expect(screen.getByText('Unavailable (auth not mounted)')).toBeVisible();
    expect(screen.getAllByText('Unavailable')).toHaveLength(2);
  });
});
