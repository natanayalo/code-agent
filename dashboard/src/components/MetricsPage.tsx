import React from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../services/api';
import { DashboardLayout } from './layout/DashboardLayout';
import { Activity, Clock, Database, Cpu, GitBranch, TrendingUp } from 'lucide-react';
import { formatLabel } from '../utils/formatters';
import { ExecutionHealthPanel } from './ExecutionHealthPanel';
import { ReadinessAlertsSection } from './ReadinessAlertsSection';
import { ScheduleVisibilitySection } from './ScheduleVisibilitySection';
import { WorkerReliabilitySection } from './WorkerReliabilitySection';
import { useNavigate, useSearchParams } from 'react-router-dom';

const METRICS_REFETCH_INTERVAL_MS = 60000;
const SUCCESS_RATE_HEALTHY_THRESHOLD = 0.8;
const RETRY_RATE_HEALTHY_THRESHOLD = 0.1;

export function MetricsPage() {
  const navigate = useNavigate();
  const [search] = useSearchParams();
  const {
    data: metrics,
    isLoading,
    isFetching,
    error,
    refetch
  } = useQuery({
    queryKey: ['metrics'],
    queryFn: () => api.getMetrics(),
    refetchInterval: METRICS_REFETCH_INTERVAL_MS,
  });

  const {
    data: readiness,
    isLoading: readinessLoading,
    isFetching: readinessFetching,
    error: readinessError,
    refetch: refetchReadiness,
  } = useQuery({
    queryKey: ['execution-readiness'],
    queryFn: () => api.getReadiness(),
    refetchInterval: METRICS_REFETCH_INTERVAL_MS,
  });

  const sortedStatusCounts = React.useMemo(() => {
    if (!metrics) return [];
    return Object.entries(metrics.status_counts)
      .sort(([statusA, countA], [statusB, countB]) => (countB - countA) || statusA.localeCompare(statusB));
  }, [metrics]);

  const sortedWorkerUsage = React.useMemo(() => {
    if (!metrics) return [];
    return Object.entries(metrics.worker_usage)
      .sort(([workerA, countA], [workerB, countB]) => (countB - countA) || workerA.localeCompare(workerB));
  }, [metrics]);

  return (
    <DashboardLayout>
      <div className="page-header">
        <h1>Operational Metrics</h1>
        <p className="page-subtitle">Execution readiness, recovery guidance, and performance (last 24h)</p>
      </div>

      <ExecutionHealthPanel
        readiness={readiness}
        executionHealth={metrics?.execution_health}
        readinessLoading={readinessLoading}
        executionHealthLoading={isLoading}
        readinessError={readinessError}
        executionHealthError={error}
        refreshing={isFetching || readinessFetching}
        onRefresh={() => {
          void Promise.all([refetch(), refetchReadiness()]);
        }}
      />

      <ReadinessAlertsSection />
      <ScheduleVisibilitySection onOpenTask={(taskId) => navigate('/', { state: { openTaskId: taskId } })} />
      <WorkerReliabilitySection snapshotId={search.get('reliability_snapshot') ?? undefined} />

      {error && !metrics ? (
        <div className="error-container metrics-performance-error">
          <h2>Error loading performance metrics</h2>
          <p>{(error as Error).message}</p>
          <button onClick={() => void refetch()} className="btn-primary">Retry metrics</button>
        </div>
      ) : isLoading || !metrics ? (
        <div className="loading-container">
          <div className="spinner"></div>
          <p>Loading metrics...</p>
        </div>
      ) : (
        <div className="metrics-container">
          <div className="metrics-summary-grid">
            <MetricCard
              icon={<Database size={24} color="var(--color-accent-primary)" />}
              label="Total Tasks"
              value={metrics.total_tasks.toString()}
            />
            <MetricCard
              icon={<TrendingUp size={24} color={metrics.success_rate >= SUCCESS_RATE_HEALTHY_THRESHOLD ? 'var(--color-status-completed)' : 'var(--color-status-failed)'} />}
              label="Success Rate"
              value={`${(metrics.success_rate * 100).toFixed(1)}%`}
            />
            <MetricCard
              icon={<Clock size={24} color="var(--color-accent-secondary)" />}
              label="Avg Duration"
              value={`${metrics.avg_duration_seconds.toFixed(1)}s`}
            />
            <MetricCard
              icon={<Activity size={24} color={metrics.retry_rate > RETRY_RATE_HEALTHY_THRESHOLD ? 'var(--color-status-failed)' : 'var(--color-text-muted)'} />}
              label="Retry Rate"
              value={`${(metrics.retry_rate * 100).toFixed(1)}%`}
            />
          </div>

          <div className="metrics-details-grid">
            <section className="metric-detail-card card" aria-labelledby="runtime-drain-heading">
              <h3 id="runtime-drain-heading">Runtime Drain — all time</h3>
              <div className="runtime-drain-grid">
                <RuntimeDrainMetric label="Temporal" value={metrics.orchestration_runtime_counts?.temporal ?? 0} />
                <RuntimeDrainMetric label="Legacy" value={metrics.orchestration_runtime_counts?.legacy ?? 0} />
                <RuntimeDrainMetric label="Unknown" value={metrics.orchestration_runtime_counts?.unknown ?? 0} />
                <RuntimeDrainMetric label="Active legacy" value={metrics.active_legacy_task_count ?? 0} alert />
                <RuntimeDrainMetric label="Active unknown" value={metrics.active_unknown_task_count ?? 0} alert />
                {metrics.temporal_only_cutover_at ? (
                  <RuntimeDrainMetric label="Legacy since cutover" value={metrics.legacy_submissions_since_cutover ?? 0} alert />
                ) : null}
              </div>
              <p className="metric-note"><GitBranch size={14} aria-hidden="true" /> {metrics.temporal_only_cutover_at ? `Cutover: ${new Date(metrics.temporal_only_cutover_at).toLocaleString()}` : 'Set TEMPORAL_ONLY_CUTOVER_AT to enable since-cutover drain metrics.'}</p>
            </section>
            <div className="metric-detail-card card">
              <h3>Status Distribution</h3>
              <div className="status-list">
                {sortedStatusCounts.map(([status, count]) => {
                  const displayStatus = status.toLowerCase().replace(/_/g, ' ');
                  const statusClass = status.toLowerCase() === 'in_progress' ? 'running' : status.toLowerCase();
                  return (
                    <div key={status} className="status-item">
                      <span className={`status-dot status-${statusClass}`}></span>
                      <span className="status-label">{displayStatus}</span>
                      <span className="status-count">{count}</span>
                    </div>
                  );
                })}
              </div>
            </div>

            <div className="metric-detail-card card">
              <h3>Worker Usage</h3>
              <div className="worker-list">
                {sortedWorkerUsage.map(([worker, count]) => (
                  <div key={worker} className="worker-item">
                    <Cpu size={16} />
                    <span className="worker-label">{formatLabel(worker)}</span>
                    <span className="worker-count">{count} runs</span>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </div>
      )}
    </DashboardLayout>
  );
}

function RuntimeDrainMetric({ label, value, alert = false }: { label: string; value: number; alert?: boolean }) {
  return (
    <div className="runtime-drain-metric">
      <span>{label}</span>
      <strong className={alert && value > 0 ? 'runtime-drain-alert' : undefined}>{value}</strong>
    </div>
  );
}

interface MetricCardProps {
  icon: React.ReactNode;
  label: string;
  value: string;
}

function MetricCard({ icon, label, value }: MetricCardProps) {
  return (
    <div className="metric-summary-card card">
      <div className="metric-icon">{icon}</div>
      <div className="metric-content">
        <span className="metric-label">{label}</span>
        <span className="metric-value">{value}</span>
      </div>
    </div>
  );
}
