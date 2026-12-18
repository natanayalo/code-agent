import React from 'react';
import {
  X,
  ExternalLink,
  RotateCcw,
  SlidersHorizontal,
  Clock,
  GitPullRequest,
  FileCode,
  CheckCircle2,
  AlertTriangle,
  XCircle,
  ChevronDown,
  ChevronUp,
} from 'lucide-react';
import {
  MemoryAdmissionDecisionSnapshot,
  MemoryObservationSnapshot,
} from '../types/memory';
import {
  DeliveryMetadataSnapshot,
  TaskSnapshot,
  TaskStatus,
  VerifierOutcomeItem,
  VerifierOutcomeSnapshot,
  WorkerRunSnapshot,
} from '../types/task';
import { TaskApprovalSection } from './TaskApprovalSection';
import { ContextEnvelopeSection } from './ContextEnvelopeSection';
import { ReplayWithOverridesModal } from './ReplayWithOverridesModal';
import { formatLabel, isValidHttpUrl, summarizeTaskPrompt } from '../utils/formatters';
import { api } from '../services/api';

interface TaskDetailPanelProps {
  task: TaskSnapshot | null;
  loading: boolean;
  error: unknown;
  onClose: () => void;
  onRefresh?: () => void;
}

interface TraceLink {
  provider: string;
  url: string;
}

interface SpanStatusCount {
  status: string;
  count: number;
}

interface TraceObservabilitySnapshot {
  traceIds: string[];
  providerLinks: TraceLink[];
  spanStatusCounts: SpanStatusCount[];
}



function formatTimestamp(value: string | null | undefined): string {
  if (!value) return 'Unknown time';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) {
    return value;
  }
  return parsed.toLocaleString();
}

function formatDuration(seconds: number | undefined): string | null {
  if (typeof seconds !== 'number' || Number.isNaN(seconds)) {
    return null;
  }
  if (seconds < 1) {
    return `${seconds.toFixed(2)}s`;
  }
  return `${seconds.toFixed(1)}s`;
}

type BadgeTone = 'success' | 'error' | 'warning' | 'neutral';

interface CheckBadgeSummary {
  tone: BadgeTone;
  label: string;
  summary: string | null;
}

function getStatusToneClass(status: string | null | undefined): string {
  switch (status) {
    case TaskStatus.IN_PROGRESS:
      return 'status-running';
    case TaskStatus.COMPLETED:
      return 'status-success';
    case TaskStatus.FAILED:
    case TaskStatus.CANCELLED:
      return 'status-error';
    default:
      return 'status-pending';
  }
}

function formatElapsedTime(seconds: number): string {
  if (seconds < 1) {
    return `${seconds.toFixed(2)}s`;
  }
  if (seconds < 60) {
    return `${seconds.toFixed(1)}s`;
  }
  if (seconds < 3600) {
    const mins = Math.floor(seconds / 60);
    const secs = Math.round(seconds % 60);
    return secs > 0 ? `${mins}m ${secs}s` : `${mins}m`;
  }
  const hours = Math.floor(seconds / 3600);
  const mins = Math.floor((seconds % 3600) / 60);
  return mins > 0 ? `${hours}h ${mins}m` : `${hours}h`;
}

function resolveTaskElapsedTime(task: TaskSnapshot, run: WorkerRunSnapshot | null): string {
  if (run?.started_at && run?.finished_at) {
    const startMs = new Date(run.started_at).getTime();
    const endMs = new Date(run.finished_at).getTime();
    if (!Number.isNaN(startMs) && !Number.isNaN(endMs)) {
      return formatElapsedTime(Math.max(0, (endMs - startMs) / 1000));
    }
  }
  if (run?.started_at && !run?.finished_at) {
    return 'In progress';
  }
  if (isTerminalTaskStatus(task.status) && task.created_at && task.updated_at) {
    const startMs = new Date(task.created_at).getTime();
    const endMs = new Date(task.updated_at).getTime();
    if (!Number.isNaN(startMs) && !Number.isNaN(endMs)) {
      return formatElapsedTime(Math.max(0, (endMs - startMs) / 1000));
    }
  }
  if (task.status === TaskStatus.IN_PROGRESS) {
    return 'In progress';
  }
  return 'Pending';
}

function boundPlainEnglishText(
  rawText: string,
  maxSentences = 3,
  maxChars = 260
): { text: string; truncated: boolean } {
  const normalized = rawText.trim().replace(/\s+/g, ' ');
  if (!normalized) {
    return { text: '', truncated: false };
  }
  const sentences = normalized.split(/(?<=[.!?])\s+/);
  let candidate = sentences.slice(0, maxSentences).join(' ');
  let truncated = sentences.length > maxSentences;

  if (candidate.length > maxChars) {
    const sliced = candidate.slice(0, maxChars - 1);
    const lastSpace = sliced.lastIndexOf(' ');
    candidate = `${(lastSpace > 40 ? sliced.slice(0, lastSpace) : sliced).trimEnd()}…`;
    truncated = true;
  }

  return { text: candidate, truncated };
}

function resolveOutcomeSummary(
  task: TaskSnapshot,
  run: WorkerRunSnapshot | null
): { text: string; truncated: boolean; fullText: string | null } {
  const isFailureOrCancelled =
    task.status === TaskStatus.FAILED || task.status === TaskStatus.CANCELLED;
  const lastError = typeof task.last_error === 'string' ? task.last_error.trim() : '';
  const runSummary = typeof run?.summary === 'string' ? run.summary.trim() : '';
  const approvalReason =
    typeof task.approval_reason === 'string' ? task.approval_reason.trim() : '';
  const pendingInteractionSummary =
    typeof task.pending_interactions?.[0]?.summary === 'string'
      ? task.pending_interactions[0].summary.trim()
      : '';
  const specGoal = typeof task.task_spec?.goal === 'string' ? task.task_spec.goal.trim() : '';

  let raw: string;
  if (isFailureOrCancelled && lastError) {
    raw = lastError;
  } else if (task.approval_status === 'pending' && approvalReason) {
    raw = approvalReason;
  } else if (runSummary) {
    raw = runSummary;
  } else if (lastError) {
    raw = lastError;
  } else if (pendingInteractionSummary) {
    raw = pendingInteractionSummary;
  } else if (specGoal) {
    raw = specGoal;
  } else if (task.status === TaskStatus.IN_PROGRESS) {
    raw = 'Execution is currently in progress.';
  } else if (task.status === TaskStatus.PENDING) {
    raw = 'Task is queued and waiting to start.';
  } else if (task.status === TaskStatus.COMPLETED) {
    raw = 'Task completed without a detailed summary.';
  } else if (task.status === TaskStatus.CANCELLED) {
    raw = 'Task was cancelled.';
  } else {
    raw = 'Task failed without an error summary.';
  }

  const bounded = boundPlainEnglishText(raw);
  const hasAlternateFullText =
    bounded.truncated || (Boolean(lastError) && Boolean(runSummary) && lastError !== runSummary);
  const fullText = hasAlternateFullText
    ? [lastError && `Error: ${lastError}`, runSummary && `Run summary: ${runSummary}`]
        .filter(Boolean)
        .join('\n\n') || raw
    : null;

  return {
    text: bounded.text,
    truncated: bounded.truncated,
    fullText,
  };
}

function resolveDeliveryMetadata(
  task: TaskSnapshot,
  run: WorkerRunSnapshot | null
): DeliveryMetadataSnapshot | null {
  const taskMeta = task.delivery_metadata;
  const runMeta = run?.delivery_metadata;
  if (!taskMeta && !runMeta) {
    return null;
  }
  return {
    ...taskMeta,
    ...runMeta,
    source_issue_number:
      runMeta?.source_issue_number ?? taskMeta?.source_issue_number ?? null,
    source_issue_url: runMeta?.source_issue_url ?? taskMeta?.source_issue_url ?? null,
    base_branch: runMeta?.base_branch ?? taskMeta?.base_branch ?? null,
    branch_name: runMeta?.branch_name ?? taskMeta?.branch_name ?? null,
  };
}

function normalizeCheckTone(status: string | null | undefined): BadgeTone {
  const normalized = (status || '').toLowerCase();
  if (normalized === 'passed' || normalized === 'success' || normalized === 'ok') {
    return 'success';
  }
  if (normalized === 'failed' || normalized === 'failure' || normalized === 'error') {
    return 'error';
  }
  if (normalized === 'warning' || normalized === 'warn') {
    return 'warning';
  }
  return 'neutral';
}

function extractTestsBadge(verifierOutcome: VerifierOutcomeSnapshot): CheckBadgeSummary {
  const testItem = verifierOutcome.items.find((item) => {
    const token = normalizeToken(item.label);
    return token === 'testresults' || token === 'deterministiccommands' || token.includes('test');
  });
  if (testItem) {
    const rawSummary = testItem.message || verifierOutcome.summary || null;
    return {
      tone: normalizeCheckTone(testItem.status),
      label: formatLabel(testItem.status),
      summary: rawSummary ? boundPlainEnglishText(rawSummary, 2, 160).text : null,
    };
  }
  if (verifierOutcome.status) {
    return {
      tone: normalizeCheckTone(verifierOutcome.status),
      label: formatLabel(verifierOutcome.status),
      summary: verifierOutcome.summary
        ? boundPlainEnglishText(verifierOutcome.summary, 2, 160).text
        : null,
    };
  }
  return { tone: 'neutral', label: 'Not Run', summary: null };
}

function extractIndependentReviewBadge(
  artifacts: Array<{
    type: string;
    metadata?: Record<string, unknown> | null;
  }>,
  verifierOutcome: VerifierOutcomeSnapshot
): CheckBadgeSummary {
  for (const artifact of artifacts) {
    if (artifact.type !== 'independent_review_result') continue;
    const meta = asRecord(artifact.metadata);
    const payload = asRecord(meta?.independent_review_result) || meta;
    if (!payload) continue;
    const outcome = typeof payload.outcome === 'string' ? payload.outcome : '';
    const summary = typeof payload.summary === 'string' ? payload.summary : null;
    const findings = Array.isArray(payload.findings) ? payload.findings : [];
    if (outcome === 'no_findings') {
      return {
        tone: 'success',
        label: 'Passed',
        summary: summary ? boundPlainEnglishText(summary, 2, 160).text : 'No findings.',
      };
    }
    if (outcome === 'findings' || findings.length > 0) {
      const hasSevere = findings.some((entry) => {
        const rec = asRecord(entry);
        const sev = typeof rec?.severity === 'string' ? rec.severity.toLowerCase() : '';
        return sev === 'critical' || sev === 'high';
      });
      const count = findings.length;
      return {
        tone: hasSevere ? 'error' : 'warning',
        label: count > 0 ? `${count} ${count === 1 ? 'Finding' : 'Findings'}` : 'Findings',
        summary: summary ? boundPlainEnglishText(summary, 2, 160).text : null,
      };
    }
  }

  const verifierReview = verifierOutcome.items.find(
    (item) => normalizeToken(item.label) === 'independentverifier'
  );
  if (verifierReview) {
    return {
      tone: normalizeCheckTone(verifierReview.status),
      label: formatLabel(verifierReview.status),
      summary: verifierReview.message
        ? boundPlainEnglishText(verifierReview.message, 2, 160).text
        : null,
    };
  }

  return { tone: 'neutral', label: 'Not Run', summary: null };
}

function renderCheckToneIcon(tone: BadgeTone) {
  if (tone === 'success') return <CheckCircle2 size={13} />;
  if (tone === 'error') return <XCircle size={13} />;
  if (tone === 'warning') return <AlertTriangle size={13} />;
  return null;
}

function renderStringList(title: string, items: string[] | undefined) {
  if (!items || items.length === 0) return null;
  // Deduplicate items to ensure unique React keys as per review feedback
  const uniqueItems = Array.from(new Set(items));
  return (
    <div className="task-detail-group">
      <h5>{title}</h5>
      <ul>
        {uniqueItems.map((item) => (
          <li key={`${title}-${item}`}>{item}</li>
        ))}
      </ul>
    </div>
  );
}

function renderJsonBlock(value: unknown) {
  if (value == null) return null;
  try {
    return <pre className="task-detail-json">{JSON.stringify(value, null, 2)}</pre>;
  } catch {
    const valueType =
      typeof value === 'object' && value !== null && value.constructor?.name
        ? value.constructor.name
        : typeof value;
    return <pre className="task-detail-json">{`Unserializable ${valueType} value`}</pre>;
  }
}

function hasRecordValues(value: unknown): value is Record<string, unknown> {
  return value != null && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length > 0;
}

function artifactRows(run: TaskSnapshot['latest_run']) {
  if (!run) return [];
  const canonicalArtifacts = Array.isArray(run.artifacts)
    ? run.artifacts.map((artifact) => ({
        key: artifact.artifact_id,
        name: artifact.name,
        type: artifact.artifact_type,
        uri: artifact.uri,
        metadata: artifact.artifact_metadata,
      }))
    : [];
  const canonicalByIdentity = new Map(
    canonicalArtifacts.map((artifact) => [`${artifact.type}:${artifact.uri}`, artifact])
  );
  const seenCanonical = new Set<string>();
  const indexedArtifacts = Array.isArray(run.artifact_index)
    ? run.artifact_index.map((artifact) => {
        const identity = `${artifact.artifact_type || 'unknown'}:${artifact.uri || ''}`;
        const canonical = canonicalByIdentity.get(identity);
        if (canonical) {
          seenCanonical.add(identity);
          return canonical;
        }
        return {
          key: artifact.id || artifact.uri || artifact.name || 'artifact',
          name: artifact.name || 'artifact',
          type: artifact.artifact_type || 'unknown',
          uri: artifact.uri || '',
          metadata: artifact.artifact_metadata,
        };
      })
    : [];
  return [
    ...indexedArtifacts,
    ...canonicalArtifacts.filter(
      (artifact) => !seenCanonical.has(`${artifact.type}:${artifact.uri}`)
    ),
  ];
}

function normalizeToken(value: string): string {
  return value.toLowerCase().replace(/[^a-z0-9]/g, '');
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    return null;
  }
  return value as Record<string, unknown>;
}

function asStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.filter((entry): entry is string => typeof entry === 'string');
}

function clarificationQuestions(data: Record<string, unknown>): string[] {
  return asStringArray(data.questions)
    .map((question) => question.trim())
    .filter(Boolean);
}

function renderMemoryLoadedPayload(payload: unknown) {
  const data = asRecord(payload);
  if (!data) {
    return renderJsonBlock(payload);
  }

  const personalKeys = asStringArray(data.personal_keys);
  const projectKeys = asStringArray(data.project_keys);

  return (
    <div className="task-detail-group">
      <p>
        <strong>Retrieval Mode:</strong> {formatLabel(String(data.retrieval_mode || 'unknown'))}
      </p>
      <p>
        <strong>Search Query:</strong>{' '}
        {typeof data.search_query === 'string' && data.search_query.length > 0
          ? data.search_query
          : 'n/a'}
      </p>
      <p>
        <strong>Search Limit:</strong>{' '}
        {typeof data.search_limit === 'number' ? data.search_limit : 'n/a'}
      </p>
      <p>
        <strong>Personal Count:</strong> {typeof data.personal_count === 'number' ? data.personal_count : 0}
      </p>
      <p>
        <strong>Project Count:</strong> {typeof data.project_count === 'number' ? data.project_count : 0}
      </p>
      <p>
        <strong>Session State Loaded:</strong> {data.session_loaded ? 'yes' : 'no'}
      </p>
      {personalKeys.length > 0 ? (
        <details>
          <summary>Personal Keys ({personalKeys.length})</summary>
          <ul>
            {personalKeys.map((key) => (
              <li key={`personal-${key}`}>{key}</li>
            ))}
          </ul>
        </details>
      ) : null}
      {projectKeys.length > 0 ? (
        <details>
          <summary>Project Keys ({projectKeys.length})</summary>
          <ul>
            {projectKeys.map((key) => (
              <li key={`project-${key}`}>{key}</li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

function renderTimelinePayload(eventType: string | undefined, payload: unknown) {
  if (eventType === 'memory_loaded') {
    return renderMemoryLoadedPayload(payload);
  }
  return renderJsonBlock(payload);
}

function extractVerifierOutcome(value: unknown): VerifierOutcomeSnapshot {
  const payload = asRecord(value);
  if (!payload) {
    return { status: null, summary: null, items: [] };
  }

  const status = typeof payload.status === 'string' ? payload.status : null;
  const summary = typeof payload.summary === 'string' ? payload.summary : null;
  const items = Array.isArray(payload.items)
    ? payload.items
        .map((entry) => {
          const item = asRecord(entry);
          if (!item) return null;
          const label = typeof item.label === 'string' ? item.label : null;
          const itemStatus = typeof item.status === 'string' ? item.status : null;
          const message = typeof item.message === 'string' ? item.message : null;
          if (!label || !itemStatus) return null;
          // Generate a stable ID if not provided by backend
          const generatedId = label + '-' + itemStatus + '-' + (message || '');
          return {
            id: typeof item.id === 'string' ? item.id : generatedId,
            label,
            status: itemStatus,
            message,
          };
        })
        .filter((item): item is VerifierOutcomeItem => item !== null)
    : [];

  return {
    status,
    summary,
    items,
  };
}

function computeRunDuration(startedAt: string | null | undefined, finishedAt: string | null | undefined) {
  if (!startedAt || !finishedAt) return null;
  const startedTimestamp = new Date(startedAt).getTime();
  const finishedTimestamp = new Date(finishedAt).getTime();
  if (Number.isNaN(startedTimestamp) || Number.isNaN(finishedTimestamp)) {
    return null;
  }
  const elapsedSeconds = Math.max(0, (finishedTimestamp - startedTimestamp) / 1000);
  return formatDuration(elapsedSeconds);
}

function isTerminalTaskStatus(status: string | null | undefined): boolean {
  return (
    status === TaskStatus.COMPLETED ||
    status === TaskStatus.FAILED ||
    status === TaskStatus.CANCELLED
  );
}

function parseHttpUrl(value: string): URL | null {
  try {
    const parsed = new URL(value);
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
      return parsed;
    }
    return null;
  } catch {
    return null;
  }
}

function hostMatchesDomain(host: string, domain: string): boolean {
  return host === domain || host.endsWith(`.${domain}`);
}

function inferTraceProvider(url: URL): string {
  const host = url.hostname.toLowerCase();
  if (hostMatchesDomain(host, 'smith.langchain.com')) return 'LangSmith';
  if (hostMatchesDomain(host, 'langfuse.com')) return 'Langfuse';
  if (hostMatchesDomain(host, 'arize.com')) return 'Phoenix';
  return host;
}

function isTraceIdKey(normalizedKey: string): boolean {
  return (
    normalizedKey === 'traceid' ||
    normalizedKey.endsWith('traceid') ||
    (normalizedKey.includes('trace') && normalizedKey.includes('id'))
  );
}

function isTraceUrlKey(normalizedKey: string): boolean {
  return (
    normalizedKey.includes('trace') ||
    normalizedKey.includes('span') ||
    normalizedKey.includes('otel') ||
    normalizedKey.includes('langsmith') ||
    normalizedKey.includes('langfuse') ||
    normalizedKey.includes('phoenix') ||
    normalizedKey === 'runurl'
  );
}

function isSpanSummaryKey(normalizedKey: string): boolean {
  return (
    normalizedKey.includes('spanstatus') ||
    normalizedKey.includes('spansbystatus') ||
    normalizedKey.includes('spanstatuscounts') ||
    normalizedKey.includes('spancounts')
  );
}

function isSpansArrayKey(normalizedKey: string): boolean {
  return normalizedKey === 'spans' || normalizedKey.endsWith('spans');
}

function extractTraceObservability(task: TaskSnapshot | null): TraceObservabilitySnapshot {
  const traceIds = new Set<string>();
  const providerLinks = new Map<string, TraceLink>();
  const spanStatusCounts = new Map<string, number>();
  const visited = new WeakSet<object>();

  const addTraceId = (value: string) => {
    const trimmed = value.trim();
    if (trimmed) {
      traceIds.add(trimmed);
    }
  };

  const addProviderLink = (value: string) => {
    const trimmed = value.trim();
    if (!trimmed) return;
    const parsed = parseHttpUrl(trimmed);
    if (!parsed) return;
    providerLinks.set(parsed.toString(), {
      provider: inferTraceProvider(parsed),
      url: parsed.toString(),
    });
  };

  if (task?.trace_id) {
    addTraceId(task.trace_id);
  }
  if (task?.trace_url) {
    addProviderLink(task.trace_url);
  }

  const addSpanCount = (status: string, count: number) => {
    if (!Number.isFinite(count) || count < 0) return;
    const normalizedStatus = status.trim();
    if (!normalizedStatus) return;
    spanStatusCounts.set(normalizedStatus, (spanStatusCounts.get(normalizedStatus) || 0) + count);
  };

  const extractSpanStatusMap = (candidate: Record<string, unknown>) => {
    for (const [status, rawCount] of Object.entries(candidate)) {
      if (typeof rawCount === 'number') {
        addSpanCount(status, rawCount);
      }
    }
  };

  const parseTraceParent = (traceParentValue: string) => {
    const match = traceParentValue
      .trim()
      .match(/^[\da-f]{2}-([\da-f]{32})-[\da-f]{16}-[\da-f]{2}$/i);
    if (match) {
      addTraceId(match[1]);
    }
  };

  const visit = (value: unknown, key = '', depth = 0) => {
    if (depth > 6 || value == null) return;
    const normalizedKey = normalizeToken(key);

    if (Array.isArray(value)) {
      value.forEach((item) => visit(item, key, depth + 1));
      return;
    }

    if (typeof value === 'string') {
      if (isTraceIdKey(normalizedKey)) {
        addTraceId(value);
      }
      if (normalizedKey === 'traceparent') {
        parseTraceParent(value);
      }
      if (isTraceUrlKey(normalizedKey)) {
        addProviderLink(value);
      }
      return;
    }

    const objectValue = asRecord(value);
    if (!objectValue) return;
    if (visited.has(objectValue)) return;
    visited.add(objectValue);

    if (isSpanSummaryKey(normalizedKey)) {
      extractSpanStatusMap(objectValue);
    }

    for (const [entryKey, entryValue] of Object.entries(objectValue)) {
      const entryKeyNormalized = normalizeToken(entryKey);
      if (typeof entryValue === 'number' && isSpanSummaryKey(entryKeyNormalized)) {
        addSpanCount(entryKey, entryValue);
      }
      if (isSpansArrayKey(entryKeyNormalized) && Array.isArray(entryValue)) {
        for (const span of entryValue) {
          const spanRecord = asRecord(span);
          const statusValue = spanRecord?.status;
          if (typeof statusValue === 'string') {
            addSpanCount(statusValue, 1);
          }
        }
      }
      visit(entryValue, entryKey, depth + 1);
    }
  };

  const sources: unknown[] = [];
  if (task?.latest_run) {
    sources.push(task.latest_run.budget_usage, task.latest_run.verifier_outcome);
    task.latest_run.artifact_index?.forEach((artifact) => {
      sources.push(artifact);
    });
    task.latest_run.artifacts?.forEach((artifact) => {
      sources.push(artifact);
    });
  }
  task?.timeline?.forEach((event) => {
    sources.push(event.payload);
  });

  sources.forEach((source) => visit(source));

  const sortedTraceIds = [...traceIds].sort((a, b) => a.localeCompare(b));
  const sortedLinks = [...providerLinks.values()].sort((a, b) =>
    `${a.provider}:${a.url}`.localeCompare(`${b.provider}:${b.url}`)
  );
  const sortedSpanStatusCounts = [...spanStatusCounts.entries()]
    .map(([status, count]) => ({ status, count }))
    .sort((a, b) => b.count - a.count || a.status.localeCompare(b.status));

  return {
    traceIds: sortedTraceIds,
    providerLinks: sortedLinks,
    spanStatusCounts: sortedSpanStatusCounts,
  };
}

export function TaskDetailPanel({ task, loading, error, onClose, onRefresh }: TaskDetailPanelProps) {
  const [isCancelling, setIsCancelling] = React.useState(false);
  const [cancelError, setCancelError] = React.useState<string | null>(null);
  const [interactionError, setInteractionError] = React.useState<string | null>(null);
  const [resolvingInteractionId, setResolvingInteractionId] = React.useState<string | null>(null);
  const [interactionResponses, setInteractionResponses] = React.useState<Record<string, string>>({});
  const [memoryObservations, setMemoryObservations] = React.useState<MemoryObservationSnapshot[]>([]);
  const [memoryAdmissionDecisions, setMemoryAdmissionDecisions] = React.useState<
    MemoryAdmissionDecisionSnapshot[]
  >([]);
  const [memoryTraceLoading, setMemoryTraceLoading] = React.useState(false);
  const [memoryTraceError, setMemoryTraceError] = React.useState<string | null>(null);
  const [isReplaying, setIsReplaying] = React.useState(false);
  const [replayError, setReplayError] = React.useState<string | null>(null);
  const [isReplayOverridesOpen, setIsReplayOverridesOpen] = React.useState(false);
  const [isInternalsOpen, setIsInternalsOpen] = React.useState(false);
  const [showFullPrompt, setShowFullPrompt] = React.useState(false);

  const handleReplay = async () => {
    if (!task?.task_id || isReplaying) return;
    setIsReplaying(true);
    setReplayError(null);
    try {
      await api.replayTask(task.task_id);
      onRefresh?.();
    } catch (err) {
      setReplayError(err instanceof Error ? err.message : 'Failed to replay task');
    } finally {
      setIsReplaying(false);
    }
  };

  React.useEffect(() => {
    setIsCancelling(false);
    setCancelError(null);
    setInteractionError(null);
    setResolvingInteractionId(null);
    setInteractionResponses({});
    setIsReplaying(false);
    setReplayError(null);
    setIsReplayOverridesOpen(false);
    setIsInternalsOpen(false);
    setShowFullPrompt(false);
  }, [task?.task_id]);
  const run = task?.latest_run ?? null;
  const runCommands = React.useMemo(() => run?.commands_run ?? [], [run]);
  const changedFiles = React.useMemo(() => run?.files_changed ?? [], [run]);
  const runDuration = React.useMemo(
    () => computeRunDuration(run?.started_at, run?.finished_at),
    [run?.started_at, run?.finished_at]
  );
  const verifierOutcome = React.useMemo(
    () => extractVerifierOutcome(run?.verifier_outcome),
    [run?.verifier_outcome]
  );
  const artifacts = React.useMemo(() => artifactRows(run), [run]);
  const traceObservability = React.useMemo(() => extractTraceObservability(task), [task]);
  const sortedTimeline = React.useMemo(() => {
    if (!task?.timeline) return [];
    return [...task.timeline].sort((a, b) => {
      const sequenceA = a.sequence_number ?? 0;
      const sequenceB = b.sequence_number ?? 0;
      if (sequenceA !== sequenceB) {
        return sequenceA - sequenceB;
      }

      const createdA = new Date(a.created_at).getTime();
      const createdB = new Date(b.created_at).getTime();
      const normalizedA = Number.isNaN(createdA) ? 0 : createdA;
      const normalizedB = Number.isNaN(createdB) ? 0 : createdB;
      if (normalizedA !== normalizedB) {
        return normalizedA - normalizedB;
      }

      return (a.event_type || '').localeCompare(b.event_type || '');
    });
  }, [task?.timeline]);
  const hasTraceObservability =
    traceObservability.traceIds.length > 0 ||
    traceObservability.providerLinks.length > 0 ||
    traceObservability.spanStatusCounts.length > 0;
  const hasPendingInteractions = Boolean(task?.pending_interactions?.length);
  const isTaskTerminal = isTerminalTaskStatus(task?.status);
  const isSubmittingAction = isCancelling || resolvingInteractionId !== null;
  const deliveryMeta = React.useMemo(
    () => (task ? resolveDeliveryMetadata(task, run) : null),
    [task, run]
  );
  const elapsedTime = React.useMemo(
    () => (task ? resolveTaskElapsedTime(task, run) : 'Pending'),
    [task, run]
  );
  const outcomeSummary = React.useMemo(
    () => (task ? resolveOutcomeSummary(task, run) : { text: '', truncated: false, fullText: null }),
    [task, run]
  );
  const testsBadge = React.useMemo(
    () => extractTestsBadge(verifierOutcome),
    [verifierOutcome]
  );
  const reviewBadge = React.useMemo(
    () => extractIndependentReviewBadge(artifacts, verifierOutcome),
    [artifacts, verifierOutcome]
  );
  const promptSummary = React.useMemo(
    () => summarizeTaskPrompt(task?.task_text || ''),
    [task?.task_text]
  );
  const changedFilesCount =
    changedFiles.length > 0 ? changedFiles.length : run?.files_changed_count ?? 0;
  const memoryTraceCount = memoryObservations.length + memoryAdmissionDecisions.length;
  const internalsCountsSummary = `${sortedTimeline.length} events · ${runCommands.length} cmds · ${artifacts.length} artifacts · ${memoryTraceCount} memory`;

  React.useEffect(() => {
    let cancelled = false;
    if (!task?.task_id) {
      setMemoryObservations([]);
      setMemoryAdmissionDecisions([]);
      setMemoryTraceError(null);
      setMemoryTraceLoading(false);
      return;
    }

    setMemoryTraceLoading(true);
    setMemoryTraceError(null);
    setMemoryObservations([]);
    setMemoryAdmissionDecisions([]);
    Promise.all([
      api.listMemoryObservations({ taskId: task.task_id, limit: 10 }),
      api.listMemoryAdmissionDecisions({ taskId: task.task_id, limit: 10 }),
    ])
      .then(([observations, decisions]) => {
        if (cancelled) return;
        setMemoryObservations(observations);
        setMemoryAdmissionDecisions(decisions);
      })
      .catch((fetchError: unknown) => {
        if (cancelled) return;
        setMemoryObservations([]);
        setMemoryAdmissionDecisions([]);
        setMemoryTraceError(
          fetchError instanceof Error ? fetchError.message : 'Failed to load memory trace.'
        );
      })
      .finally(() => {
        if (!cancelled) {
          setMemoryTraceLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [task?.task_id]);

  if (!task && !loading && !error) {
    return null;
  }

  const handleCancelTask = async () => {
    if (!task || isSubmittingAction || isTaskTerminal) return;
    setCancelError(null);
    setIsCancelling(true);
    try {
      await api.cancelTask(task.task_id);
      onRefresh?.();
    } catch (cancelTaskError) {
      setCancelError(cancelTaskError instanceof Error ? cancelTaskError.message : 'Failed to cancel task.');
    } finally {
      setIsCancelling(false);
    }
  };

  const handleResolveInteraction = async (interactionId: string) => {
    if (!task || isSubmittingAction || isTaskTerminal) return;
    setInteractionError(null);
    setResolvingInteractionId(interactionId);
    try {
      await api.recordInteractionResponse(task.task_id, interactionId, {
        status: 'resolved',
        response_data: {
          source: 'dashboard_operator',
          action: 'resolve',
          answer: interactionResponses[interactionId] || '',
        },
      });
      setInteractionResponses((prev) => {
        const next = { ...prev };
        delete next[interactionId];
        return next;
      });
      onRefresh?.();
    } catch (resolveError) {
      setInteractionError(
        resolveError instanceof Error ? resolveError.message : 'Failed to resolve interaction.'
      );
    } finally {
      setResolvingInteractionId(null);
    }
  };

  return (
    <aside className="glass-panel task-detail-panel">
      <div className="task-detail-header">
        <h3>Task Detail</h3>
        <button
          onClick={onClose}
          className="icon-button"
          title="Close Panel"
          aria-label="Close task detail"
          disabled={isSubmittingAction}
        >
          <X size={20} />
        </button>
      </div>

      {loading && <p className="task-detail-muted">Loading task detail...</p>}

      {error ? (
        <p className="task-detail-error">
          {error instanceof Error ? error.message : 'Failed to load task detail.'}
        </p>
      ) : null}

      {task && (
        <div className="task-detail-content">
          <section className="task-decision-summary" aria-label="Decision Summary">
            <div className="decision-summary-header">
              <div className="decision-summary-badges">
                <span className={`status-badge ${getStatusToneClass(task.status)}`}>
                  {formatLabel(task.status || 'unknown')}
                </span>
                <span className="decision-elapsed-badge" title="Elapsed time">
                  <Clock size={12} />
                  <span>{elapsedTime}</span>
                </span>
                {deliveryMeta?.ci_status ? (
                  <span className={`ci-badge ci-${deliveryMeta.ci_status}`}>
                    CI: {formatLabel(deliveryMeta.ci_status)}
                  </span>
                ) : null}
              </div>
            </div>

            <div className="decision-prompt-block">
              <h4 className="decision-summary-title" title={promptSummary.summary}>
                {promptSummary.summary}
              </h4>
              {promptSummary.isTruncated && (
                <>
                  <button
                    type="button"
                    className="decision-prompt-toggle"
                    aria-expanded={showFullPrompt}
                    onClick={() => setShowFullPrompt((prev) => !prev)}
                  >
                    {showFullPrompt ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                    <span>{showFullPrompt ? 'Hide full prompt' : 'Show full prompt'}</span>
                  </button>
                  {showFullPrompt && (
                    <pre className="decision-full-prompt">{task.task_text}</pre>
                  )}
                </>
              )}
            </div>

            <p className="decision-outcome-summary">{outcomeSummary.text}</p>

            {(deliveryMeta?.pr_number != null ||
              (deliveryMeta?.pr_url && isValidHttpUrl(deliveryMeta.pr_url)) ||
              changedFilesCount > 0) && (
              <div className="decision-delivery-row">
                {deliveryMeta?.pr_number != null ? (
                  deliveryMeta.pr_url && isValidHttpUrl(deliveryMeta.pr_url) ? (
                    <a
                      href={deliveryMeta.pr_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={`decision-pr-link pr-badge ${
                        deliveryMeta.pr_draft
                          ? 'pr-draft'
                          : deliveryMeta.pr_state === 'merged'
                            ? 'pr-merged'
                            : 'pr-open'
                      }`}
                    >
                      <GitPullRequest size={13} />
                      <span>
                        {deliveryMeta.pr_draft ? 'Draft PR' : 'PR'} #{deliveryMeta.pr_number} ·{' '}
                        {deliveryMeta.pr_draft ? 'Draft' : 'Ready'}
                      </span>
                      <ExternalLink size={11} />
                    </a>
                  ) : (
                    <span
                      className={`pr-badge ${
                        deliveryMeta.pr_draft
                          ? 'pr-draft'
                          : deliveryMeta.pr_state === 'merged'
                            ? 'pr-merged'
                            : 'pr-open'
                      }`}
                    >
                      <GitPullRequest size={13} />
                      <span>
                        {deliveryMeta.pr_draft ? 'Draft PR' : 'PR'} #{deliveryMeta.pr_number} ·{' '}
                        {deliveryMeta.pr_draft ? 'Draft' : 'Ready'}
                      </span>
                    </span>
                  )
                ) : deliveryMeta?.pr_url && isValidHttpUrl(deliveryMeta.pr_url) ? (
                  <a
                    href={deliveryMeta.pr_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="decision-pr-link pr-badge pr-open"
                  >
                    <GitPullRequest size={13} />
                    <span>Open Pull Request</span>
                    <ExternalLink size={11} />
                  </a>
                ) : null}

                <div className="decision-files-summary">
                  <span className="decision-files-count">
                    <FileCode size={13} />
                    {changedFilesCount} {changedFilesCount === 1 ? 'file' : 'files'} changed
                  </span>
                  {changedFiles.length > 0 ? (
                    <ul className="decision-files-list" aria-label="Changed files summary">
                      {changedFiles.slice(0, 3).map((file) => (
                        <li key={file}>
                          <code>{file}</code>
                        </li>
                      ))}
                      {changedFiles.length > 3 ? (
                        <li className="task-detail-muted">+{changedFiles.length - 3} more</li>
                      ) : null}
                    </ul>
                  ) : null}
                </div>
              </div>
            )}

            <div className="decision-checks-grid">
              <div className="decision-check-card">
                <div className="decision-check-header">
                  <span className="decision-check-title">Verification (Tests)</span>
                  <span className={`decision-check-badge decision-badge-${testsBadge.tone}`}>
                    {renderCheckToneIcon(testsBadge.tone)}
                    {testsBadge.label}
                  </span>
                </div>
                {testsBadge.summary ? (
                  <p className="decision-check-summary">{testsBadge.summary}</p>
                ) : null}
              </div>

              <div className="decision-check-card">
                <div className="decision-check-header">
                  <span className="decision-check-title">Independent Review</span>
                  <span className={`decision-check-badge decision-badge-${reviewBadge.tone}`}>
                    {renderCheckToneIcon(reviewBadge.tone)}
                    {reviewBadge.label}
                  </span>
                </div>
                {reviewBadge.summary ? (
                  <p className="decision-check-summary">{reviewBadge.summary}</p>
                ) : null}
              </div>
            </div>

            <TaskApprovalSection task={task} onRefresh={onRefresh} className="task-detail-approval" />

            <div className="task-detail-actions decision-actions">
              {!isTaskTerminal ? (
                <button
                  type="button"
                  className="btn btn-reject"
                  onClick={handleCancelTask}
                  disabled={isSubmittingAction || loading}
                >
                  {isCancelling ? 'Cancelling...' : 'Cancel Task'}
                </button>
              ) : (
                <>
                  <button
                    type="button"
                    className="btn btn-approve"
                    onClick={handleReplay}
                    disabled={isReplaying || loading}
                  >
                    <RotateCcw size={14} className={isReplaying ? 'spin' : ''} />
                    <span>{isReplaying ? 'Replaying...' : 'Replay Task'}</span>
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary-action"
                    onClick={() => setIsReplayOverridesOpen(true)}
                    disabled={isReplaying || loading}
                  >
                    <SlidersHorizontal size={14} />
                    <span>Replay with Overrides</span>
                  </button>
                </>
              )}
            </div>
            {cancelError ? <p className="task-detail-error">{cancelError}</p> : null}
            {replayError ? <p className="task-detail-error">{replayError}</p> : null}
          </section>

          <ReplayWithOverridesModal
            taskId={task.task_id}
            isOpen={isReplayOverridesOpen}
            onClose={() => setIsReplayOverridesOpen(false)}
            onReplaySuccess={onRefresh}
          />

          {task.task_spec ? (
            <section className="task-detail-section">
              <h4>TaskSpec</h4>
              <div className="task-detail-grid">
                <p>
                  <strong>Goal:</strong> {task.task_spec.goal}
                </p>
                <p>
                  <strong>Risk:</strong> {formatLabel(task.task_spec.risk_level)}
                </p>
                <p>
                  <strong>Type:</strong> {formatLabel(task.task_spec.task_type)}
                </p>
                <p>
                  <strong>Delivery:</strong> {formatLabel(task.task_spec.delivery_mode)}
                </p>
              </div>
              {renderStringList('Acceptance Criteria', task.task_spec.acceptance_criteria)}
              {renderStringList('Clarification Questions', task.task_spec.clarification_questions)}
            </section>
          ) : (
            <section className="task-detail-section">
              <h4>TaskSpec</h4>
              <p className="task-detail-muted">No TaskSpec captured for this task.</p>
            </section>
          )}

          <section className="task-detail-section">
            <h4>Execution Plan</h4>
            {task.execution_plan && task.execution_plan.nodes.length > 0 ? (
              <ol className="task-timeline-list">
                {task.execution_plan.nodes.map((node) => (
                  <li key={node.node_id}>
                    <p>
                      <strong>{node.node_id}</strong>{' '}
                      <span className="task-detail-muted">({formatLabel(node.status)})</span>
                    </p>
                    <p>{node.goal}</p>
                    <div className="task-detail-grid">
                      <p><strong>Kind:</strong> {formatLabel(node.node_kind || 'unknown')}</p>
                      <p><strong>Worker run:</strong> {node.worker_run_id || 'not started'}</p>
                      <p><strong>Dependencies:</strong> {node.depends_on?.join(', ') || 'none'}</p>
                      <p><strong>Retries:</strong> {node.retry_count}</p>
                    </div>
                    {node.result_summary ? <p><strong>Result:</strong> {node.result_summary}</p> : null}
                    {node.failure_kind ? <p><strong>Failure:</strong> {formatLabel(node.failure_kind)}</p> : null}
                    {node.changed_files && node.changed_files.length > 0
                      ? renderStringList('Node Changed Files', node.changed_files)
                      : null}
                    {node.output_artifacts && node.output_artifacts.length > 0 ? (
                      <details>
                        <summary>Output artifacts ({node.output_artifacts.length})</summary>
                        {renderJsonBlock(node.output_artifacts)}
                      </details>
                    ) : null}
                    {node.attempts && node.attempts.length > 0 ? (
                      <details>
                        <summary>Attempt evidence ({node.attempts.length})</summary>
                        {node.attempts.map((attempt) => (
                          <div key={attempt.attempt_number} className="task-detail-attempt">
                            <div className="task-detail-grid">
                              <p><strong>Attempt:</strong> {attempt.attempt_number} ({formatLabel(attempt.status)})</p>
                              <p><strong>Duration:</strong> {attempt.duration_ms != null ? `${attempt.duration_ms} ms` : attempt.status === 'started' ? 'running' : 'n/a'}</p>
                              <p><strong>Runtime:</strong> {attempt.worker_type || 'unknown'} / {attempt.runtime_mode || 'unknown'}</p>
                              <p><strong>Trace:</strong> {attempt.task_trace_id || 'not captured'}</p>
                              <p><strong>Input digest:</strong> <code>{attempt.effective_input_digest}</code></p>
                            </div>
                            {hasRecordValues(attempt.effective_input_summary)
                              ? renderJsonBlock(attempt.effective_input_summary)
                              : null}
                          </div>
                        ))}
                      </details>
                    ) : null}
                  </li>
                ))}
              </ol>
            ) : (
              <p className="task-detail-muted">No decomposed execution plan captured.</p>
            )}
          </section>

          {hasPendingInteractions ? (
            <section className="task-detail-section">
              <h4>Pending Interactions</h4>
              <ul className="task-interactions-list">
                {task.pending_interactions!.map((interaction) => (
                  <li key={interaction.interaction_id}>
                    <p>
                      <strong>{formatLabel(interaction.interaction_type)}:</strong>{' '}
                      {interaction.summary}
                    </p>
                    <p className="task-detail-muted">Status: {formatLabel(interaction.status)}</p>
                    {interaction.interaction_type === 'clarification' && (
                      <>
                        {clarificationQuestions(interaction.data).length > 0 ? (
                          <div className="task-detail-group">
                            <h5>Clarification needed</h5>
                            <ul>
                              {clarificationQuestions(interaction.data).map((question, index) => (
                                <li key={`${interaction.interaction_id}-${index}`}>{question}</li>
                              ))}
                            </ul>
                          </div>
                        ) : null}
                        <div className="task-interaction-input">
                          <textarea
                            className="task-interaction-textarea"
                            placeholder="Type your response here..."
                            value={interactionResponses[interaction.interaction_id] || ''}
                            onChange={(e) => {
                              const val = e.target.value;
                              setInteractionResponses((prev) => ({
                                ...prev,
                                [interaction.interaction_id]: val,
                              }));
                            }}
                            disabled={isSubmittingAction || isTaskTerminal}
                          />
                        </div>
                      </>
                    )}
                    <div className="task-interaction-actions">
                      <button
                        type="button"
                        className="btn btn-approve"
                        onClick={() => handleResolveInteraction(interaction.interaction_id)}
                        disabled={
                          isSubmittingAction ||
                          loading ||
                          isTaskTerminal ||
                          (interaction.interaction_type === 'clarification' &&
                            !(interactionResponses[interaction.interaction_id] || '').trim())
                        }
                      >
                        {resolvingInteractionId === interaction.interaction_id
                          ? 'Resolving...'
                          : 'Resolve'}
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
              {interactionError ? (
                <p className="task-detail-error">{interactionError}</p>
              ) : null}
            </section>
          ) : null}

          <section className="task-detail-section">
            <h4>Run Observability</h4>
            {run ? (
              <>
                <div className="task-detail-grid">
                  <p>
                    <strong>Worker:</strong> {formatLabel(run.worker_type || task.chosen_worker || 'unknown')}
                  </p>
                  <p>
                    <strong>Profile:</strong> {run.worker_profile || task.chosen_profile ? formatLabel(run.worker_profile || task.chosen_profile) : 'N/A'}
                  </p>
                  <p>
                    <strong>Runtime Mode:</strong>{' '}
                    {formatLabel(run.runtime_mode || task.runtime_mode || 'n/a')}
                  </p>
                  <p>
                    <strong>Workspace:</strong> {run.workspace_id || 'n/a'}
                  </p>
                  <p>
                    <strong>Started:</strong> {formatTimestamp(run.started_at)}
                  </p>
                  <p>
                    <strong>Finished:</strong>{' '}
                    {run.finished_at ? formatTimestamp(run.finished_at) : 'In progress'}
                  </p>
                  <p>
                    <strong>Duration:</strong> {runDuration || 'Unknown duration'}
                  </p>
                  <p>
                    <strong>Status:</strong> {formatLabel(run.status)}
                  </p>
                </div>

                {changedFiles.length > 0 ? (
                  renderStringList('Changed Files', changedFiles)
                ) : (
                  <p className="task-detail-muted">No changed files captured for the latest run.</p>
                )}

                {verifierOutcome.status || verifierOutcome.summary || verifierOutcome.items.length > 0 ? (
                  <div className="task-detail-group">
                    <h5>Verification Outcome</h5>
                    <p>
                      <strong>Status:</strong> {formatLabel(verifierOutcome.status || 'unknown')}
                    </p>
                    <p>
                      <strong>Summary:</strong> {verifierOutcome.summary || 'No summary reported.'}
                    </p>
                    {verifierOutcome.items.length > 0 ? (
                      <ul>
                        {verifierOutcome.items.map((item) => (
                          <li key={item.id}>
                            <strong>{formatLabel(item.label)}:</strong> {formatLabel(item.status)}
                            {item.message ? ` - ${item.message}` : ''}
                          </li>
                        ))}
                      </ul>
                    ) : null}
                  </div>
                ) : (
                  <p className="task-detail-muted">
                    No verifier outcome captured for the latest run.
                  </p>
                )}
              </>
            ) : (
              <p className="task-detail-muted">No run observability metadata available yet.</p>
            )}
          </section>

          <section className="task-detail-section">
            <h4>Delivery Metadata</h4>
            {(() => {
              if (!deliveryMeta) {
                return <p className="task-detail-muted">No delivery metadata available.</p>;
              }

              const checkRuns = Array.isArray(deliveryMeta.check_runs)
                ? deliveryMeta.check_runs
                : [];

              return (
                <>
                  <div className="task-detail-grid">
                    <p>
                      <strong>Source Issue:</strong>{' '}
                      {deliveryMeta.source_issue_number != null ? (
                        deliveryMeta.source_issue_url && isValidHttpUrl(deliveryMeta.source_issue_url) ? (
                          <a
                            href={deliveryMeta.source_issue_url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            #{deliveryMeta.source_issue_number}{' '}
                            <ExternalLink size={12} />
                          </a>
                        ) : (
                          `#${deliveryMeta.source_issue_number}`
                        )
                      ) : (
                        'N/A'
                      )}
                    </p>
                    <p>
                      <strong>PR:</strong>{' '}
                      {deliveryMeta.pr_number != null ? (
                        deliveryMeta.pr_url && isValidHttpUrl(deliveryMeta.pr_url) ? (
                          <a
                            href={deliveryMeta.pr_url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            #{deliveryMeta.pr_number} ·{' '}
                            {deliveryMeta.pr_draft ? 'Draft' : 'Ready'}
                            {deliveryMeta.pr_state ? ` (${deliveryMeta.pr_state})` : ''}{' '}
                            <ExternalLink size={12} />
                          </a>
                        ) : (
                          `#${deliveryMeta.pr_number} · ${deliveryMeta.pr_draft ? 'Draft' : 'Ready'}`
                        )
                      ) : deliveryMeta.pr_url && isValidHttpUrl(deliveryMeta.pr_url) ? (
                        <a
                          href={deliveryMeta.pr_url}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          {deliveryMeta.pr_url} <ExternalLink size={12} />
                        </a>
                      ) : (
                        'N/A'
                      )}
                    </p>
                    <p>
                      <strong>Base Branch:</strong>{' '}
                      {(deliveryMeta.base_branch as string) || 'N/A'}
                    </p>
                    <p>
                      <strong>Branch:</strong>{' '}
                      {(deliveryMeta.branch_name as string) || 'N/A'}
                    </p>
                    <p>
                      <strong>Head SHA:</strong>{' '}
                      {(deliveryMeta.head_sha as string) || 'N/A'}
                    </p>
                    <p>
                      <strong>CI Status:</strong>{' '}
                      {formatLabel((deliveryMeta.ci_status as string) || 'unknown')}
                    </p>
                  </div>

                  <div className="task-detail-delivery-next-action">
                    <div className="task-detail-action-text">
                      <strong>Safe Next Action:</strong>{' '}
                      {deliveryMeta.ci_status === 'failed' ? (
                        <span>
                          CI failed on GitHub — inspect check logs or replay task.
                        </span>
                      ) : deliveryMeta.ci_status === 'pending' ? (
                        <span>
                          CI checks in progress — monitor draft PR checks.
                        </span>
                      ) : deliveryMeta.ci_status === 'passed' && deliveryMeta.pr_draft ? (
                        <span>
                          CI passed — review draft PR on GitHub when ready.
                        </span>
                      ) : deliveryMeta.ci_status === 'passed' ? (
                        <span>
                          CI passed — ready for operator review on GitHub.
                        </span>
                      ) : deliveryMeta.pr_state === 'merged' ? (
                        <span>Pull request merged.</span>
                      ) : !deliveryMeta.pr_url && deliveryMeta.pr_number == null && !deliveryMeta.ci_status ? (
                        <span>Draft PR has not been created yet — task in progress or delivery pending.</span>
                      ) : (
                        <span>Review pull request or check status on GitHub.</span>
                      )}
                    </div>
                  </div>

                  {Array.isArray(deliveryMeta.ci_failed_jobs) &&
                    deliveryMeta.ci_failed_jobs.length > 0 &&
                    renderStringList(
                      'Failed CI Jobs',
                      deliveryMeta.ci_failed_jobs as string[]
                    )}

                  {checkRuns.length > 0 && (
                    <div className="task-detail-group">
                      <h5>Check Runs</h5>
                      <ul className="task-detail-check-runs">
                        {checkRuns.map((check) => (
                          <li key={check.id} className="task-detail-check-run-item">
                            <span className="check-run-name">
                              <strong>{check.name}</strong>
                            </span>
                            <span
                              className={`check-run-status check-run-${check.conclusion || check.status || 'unknown'}`}
                            >
                              {check.conclusion || check.status || 'unknown'}
                            </span>
                            {check.html_url && isValidHttpUrl(check.html_url) && (
                              <a
                                href={check.html_url}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="btn-link"
                              >
                                View Check <ExternalLink size={11} />
                              </a>
                            )}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {Array.isArray(deliveryMeta.review_comments) &&
                  deliveryMeta.review_comments.length > 0 ? (
                    <div className="task-detail-group">
                      <h5>Review Comments</h5>
                      <ul>
                        {deliveryMeta.review_comments.map((comment) => (
                          <li key={comment.id}>
                            <strong>{comment.path}</strong>
                            {comment.line != null ? `:${comment.line}` : ''}{' '}
                            <span className="task-detail-muted">
                              (by @{comment.user_login}
                              {comment.replied ? ' · replied' : ''})
                            </span>
                            <p>{comment.body}</p>
                          </li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                </>
              );
            })()}
          </section>

          <section className="task-detail-section task-internals-section">
            <button
              type="button"
              className="task-internals-toggle"
              aria-expanded={isInternalsOpen}
              aria-controls="task-debug-internals"
              onClick={() => setIsInternalsOpen((prev) => !prev)}
            >
              <span className="task-internals-toggle-title">
                Debug / Internals
                <span className="task-internals-counts">{internalsCountsSummary}</span>
              </span>
              {isInternalsOpen ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
            </button>

            {isInternalsOpen ? (
              <div id="task-debug-internals" className="task-internals-drawer">
                {outcomeSummary.fullText ? (
                  <section className="task-detail-section">
                    <h4>Full Outcome Details</h4>
                    <pre className="task-detail-json">{outcomeSummary.fullText}</pre>
                  </section>
                ) : null}

                <section className="task-detail-section">
                  <h4>Memory Trace</h4>
            {memoryTraceError ? <p className="task-detail-error">{memoryTraceError}</p> : null}
            {memoryTraceLoading ? (
              <p className="task-detail-muted">Loading memory trace...</p>
            ) : memoryTraceError ? null : memoryObservations.length === 0 &&
              memoryAdmissionDecisions.length === 0 ? (
              <p className="task-detail-muted">No memory trace records for this task.</p>
            ) : (
              <>
                <div className="task-detail-group">
                  <h5>Observations</h5>
                  {memoryObservations.length === 0 ? (
                    <p className="task-detail-muted">No observations captured for this task.</p>
                  ) : (
                    <ul>
                      {memoryObservations.map((observation) => (
                        <li key={observation.observation_id}>
                          <strong>{formatLabel(observation.event_type)}:</strong> {observation.summary}
                          {observation.decision_id ? ` (decision ${observation.decision_id})` : ''}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
                <div className="task-detail-group">
                  <h5>Admission Decisions</h5>
                  {memoryAdmissionDecisions.length === 0 ? (
                    <p className="task-detail-muted">No admission decisions captured for this task.</p>
                  ) : (
                    <ul>
                      {memoryAdmissionDecisions.map((decision) => (
                        <li key={decision.decision_id}>
                          <strong>{decision.memory_key}:</strong> {formatLabel(decision.decision)}
                          {decision.source_observation_id
                            ? ` (observation ${decision.source_observation_id})`
                            : ''}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </>
            )}
          </section>

          <section className="task-detail-section">
            <h4>Timeline</h4>
            {sortedTimeline.length > 0 ? (
              <ol className="task-timeline-list">
                {sortedTimeline.map((event, idx) => (
                  <li key={event.id}>
                    <p>
                      <strong>{formatLabel(event.event_type)}</strong>
                      <span className="task-detail-muted task-inline-meta">
                        #{event.sequence_number ?? idx} · attempt {event.attempt_number ?? 0} ·{' '}
                        {formatTimestamp(event.created_at)}
                      </span>
                    </p>
                    {event.message ? <p>{event.message}</p> : null}
                    {renderTimelinePayload(event.event_type, event.payload)}
                  </li>
                ))}
              </ol>
            ) : (
              <p className="task-detail-muted">No timeline events recorded yet.</p>
            )}
          </section>

          <section className="task-detail-section">
            <h4>Commands &amp; Logs</h4>
            {run ? (
              runCommands.length > 0 ? (
                <ol className="task-command-list">
                  {runCommands.map((command, idx) => {
                    const duration = formatDuration(command.duration_seconds);
                    return (
                      <li key={command.id}>
                        <p>
                          <strong>{command.command || `Command ${idx + 1}`}</strong>
                        </p>
                        <p className="task-detail-muted">
                          Exit: {command.exit_code ?? 'unknown'}
                          {command.timed_out ? ' · timed out' : ''}
                          {duration ? ` · ${duration}` : ''}
                        </p>
                        {(command.stdout_artifact_uri || command.stderr_artifact_uri) && (
                          <ul className="task-command-artifacts">
                            {command.stdout_artifact_uri && (
                              <li>
                                stdout: <code>{command.stdout_artifact_uri}</code>
                              </li>
                            )}
                            {command.stderr_artifact_uri && (
                              <li>
                                stderr: <code>{command.stderr_artifact_uri}</code>
                              </li>
                            )}
                          </ul>
                        )}
                      </li>
                    );
                  })}
                </ol>
              ) : (
                <p className="task-detail-muted">No commands captured for the latest run.</p>
              )
            ) : (
              <p className="task-detail-muted">No run metadata available yet.</p>
            )}
          </section>

          <section className="task-detail-section">
            <h4>Trace Observability</h4>
            {hasTraceObservability ? (
              <>
                {traceObservability.traceIds.length > 0 ? (
                  <div className="task-detail-group">
                    <h5>Trace IDs</h5>
                    <ul className="task-trace-list">
                      {traceObservability.traceIds.map((traceId) => (
                        <li key={traceId}>
                          <code>{traceId}</code>
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                {traceObservability.providerLinks.length > 0 ? (
                  <div className="task-detail-group">
                    <h5>Provider Deep Links</h5>
                    <ul className="task-trace-list">
                      {traceObservability.providerLinks.map((link) => (
                        <li key={link.url}>
                          <strong className="task-trace-provider">{link.provider}</strong>
                          <a
                            className="task-trace-url"
                            href={link.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            title={link.url}
                          >
                            {link.url}
                          </a>
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                {traceObservability.spanStatusCounts.length > 0 ? (
                  <div className="task-detail-group">
                    <h5>Span Status Summary</h5>
                    <ul className="task-trace-list">
                      {traceObservability.spanStatusCounts.map((entry) => (
                        <li key={entry.status}>
                          <strong>{formatLabel(entry.status)}:</strong> {entry.count}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}
              </>
            ) : (
              <p className="task-detail-muted">No trace metadata available yet.</p>
            )}
          </section>

          <ContextEnvelopeSection artifacts={artifacts} />

                  <section className="task-detail-section">
                    <h4>Artifacts</h4>
                    {artifacts.length > 0 ? (
                      <ul className="task-artifact-list">
                        {artifacts.map((artifact) => (
                          <li key={artifact.key}>
                            <p>
                              <strong>{artifact.name}</strong>
                              <span className="task-detail-muted task-inline-meta">
                                {formatLabel(artifact.type)}
                              </span>
                            </p>
                            <p>
                              <code>{artifact.uri || 'No URI'}</code>
                            </p>
                            {renderJsonBlock(artifact.metadata)}
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="task-detail-muted">No artifacts persisted for the latest run.</p>
                    )}
                  </section>
                </div>
              ) : null}
          </section>
        </div>
      )}
    </aside>
  );
}
