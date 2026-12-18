import { useMemo, useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import {
  CheckCircle,
  ChevronDown,
  ChevronUp,
  FolderGit2,
  Lightbulb,
  Sparkles,
  XCircle,
} from 'lucide-react';
import { api } from '../services/api';
import {
  FrictionReportMetadata,
  ImprovementScoringMetadata,
  ImprovementSuggestionMetadata,
  ProposalSnapshot,
  ProposalStatus,
  ProposalType,
  ScoutProposalMetadata,
} from '../types/proposal';
import { DashboardLayout } from './layout/DashboardLayout';

type ProposalFilter = 'all' | ProposalType;

const PROPOSAL_FILTERS: Array<{ label: string; value: ProposalFilter }> = [
  { label: 'All', value: 'all' },
  { label: 'Ideas', value: ProposalType.SCOUT },
  { label: 'Improvements', value: ProposalType.REFLECTION },
  { label: 'Reliability', value: ProposalType.WORKER_RELIABILITY },
];

const SCORE_METRIC_LABELS = new Set(['Value', 'Effort', 'Risk', 'HITL']);

interface ProposalField {
  label: string;
  value: unknown;
}

interface ScoutDisplay {
  title: string;
  summary: string;
  fields: ProposalField[];
  validation: string | null;
  evidence: string[];
  implementationSlice: string | null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return isRecord(value) ? value : null;
}

function hasRecordValues(value: unknown): value is Record<string, unknown> {
  return isRecord(value) && Object.keys(value).length > 0;
}

function getProposalTypeLabel(filter: ProposalFilter): string {
  if (filter === ProposalType.SCOUT) {
    return 'ideas';
  }
  if (filter === ProposalType.REFLECTION) {
    return 'improvements';
  }
  if (filter === ProposalType.WORKER_RELIABILITY) return 'reliability recommendations';
  return 'proposals';
}

function formatLabel(value: unknown, fallback = 'Not set'): string {
  if (typeof value === 'string' && value.trim().length > 0) {
    return value
      .replace(/_/g, ' ')
      .replace(/\b\w/g, (letter) => letter.toUpperCase());
  }
  if (typeof value === 'number' || typeof value === 'boolean') {
    return String(value);
  }
  return fallback;
}

function formatText(value: unknown, fallback = 'Not set'): string {
  if (typeof value === 'string' && value.trim().length > 0) {
    return value.trim();
  }
  if (typeof value === 'number' || typeof value === 'boolean') {
    return String(value);
  }
  return fallback;
}

function formatDate(value: string | null | undefined): string {
  if (!value) {
    return 'N/A';
  }
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? 'N/A'
    : date.toLocaleString('en-US', { timeZone: 'UTC', timeZoneName: 'short' });
}

function resolveProposalRepo(proposal: ProposalSnapshot): { label: string; raw: string } | null {
  const meta = proposal.metadata_payload;
  const scout = asRecord(meta?.scout_proposal);
  const candidates = [
    meta?.repo_url,
    meta?.target_repo,
    meta?.repo_key,
    scout?.repo_url,
    scout?.target_repo,
    scout?.repo_key,
  ];
  const raw = candidates.find((val): val is string => typeof val === 'string' && val.trim().length > 0)?.trim();
  if (!raw) {
    return null;
  }
  try {
    const parsed = new URL(raw);
    const parts = parsed.pathname.split('/').filter(Boolean);
    const repo = parts.length > 0 ? parts[parts.length - 1].replace(/\.git$/i, '') : raw;
    return { label: repo || raw, raw };
  } catch {
    const normalized = raw.replace(/[:/]+$/, '');
    const parts = normalized.split(/[/:]/).filter(Boolean);
    const repo = parts.length > 0 ? parts[parts.length - 1].replace(/\.git$/i, '') : raw;
    return { label: repo || raw, raw };
  }
}

function getProposalType(proposal: ProposalSnapshot): ProposalType {
  if (proposal.proposal_type === ProposalType.WORKER_RELIABILITY) return ProposalType.WORKER_RELIABILITY;
  return proposal.proposal_type === ProposalType.REFLECTION
    ? ProposalType.REFLECTION
    : ProposalType.SCOUT;
}

function getImprovementSuggestion(
  proposal: ProposalSnapshot,
): ImprovementSuggestionMetadata | null {
  const candidate = asRecord(proposal.metadata_payload?.improvement_suggestion);
  return candidate ? (candidate as ImprovementSuggestionMetadata) : null;
}

function getFrictionReport(proposal: ProposalSnapshot): FrictionReportMetadata | null {
  const candidate = asRecord(proposal.metadata_payload?.friction_report);
  return candidate ? (candidate as FrictionReportMetadata) : null;
}

function getScoring(proposal: ProposalSnapshot): ImprovementScoringMetadata | null {
  const candidate = asRecord(proposal.metadata_payload?.scoring);
  return candidate ? (candidate as ImprovementScoringMetadata) : null;
}

function getScoutProposal(proposal: ProposalSnapshot): ScoutProposalMetadata | null {
  const candidate = asRecord(proposal.metadata_payload?.scout_proposal);
  return candidate ? (candidate as ScoutProposalMetadata) : null;
}

function scoreTone(label: string, value: unknown): string {
  if (!SCORE_METRIC_LABELS.has(label) || typeof value !== 'string') {
    return 'neutral';
  }
  const normalized = value.trim().toLowerCase();
  const isHighSignal = ['high', 'large', 'required'].includes(normalized);
  const isLowSignal = ['low', 'small', 'none'].includes(normalized);

  if (label === 'Value') {
    if (isHighSignal) {
      return 'success';
    }
    if (isLowSignal) {
      return 'warning';
    }
    return 'medium';
  }

  if (isHighSignal) {
    return 'warning';
  }
  if (isLowSignal) {
    return 'success';
  }
  return 'medium';
}

function renderMetadataValue(value: unknown): string {
  if (Array.isArray(value)) {
    return value.map(String).join('\n');
  }
  if (isRecord(value)) {
    return 'Unserializable Object value';
  }
  return String(value);
}

function describeCount(value: unknown): string | null {
  if (Array.isArray(value)) {
    return value.length === 1 ? '1 item' : `${value.length} items`;
  }
  return value != null ? 'Captured' : null;
}

function getScoutMetadataFields(proposal: ProposalSnapshot): ProposalField[] {
  const fields: ProposalField[] = [];
  const metadata = proposal.metadata_payload;
  if (metadata == null) {
    return fields;
  }
  if (metadata.scout_mode != null) {
    fields.push({ label: 'Mode', value: metadata.scout_mode });
  }
  if (metadata.scout_depth != null) {
    fields.push({ label: 'Depth', value: metadata.scout_depth });
  }
  const filesChanged = describeCount(metadata.files_changed);
  if (filesChanged) {
    fields.push({ label: 'Files', value: filesChanged });
  }
  const artifacts = describeCount(metadata.artifacts);
  if (artifacts) {
    fields.push({ label: 'Artifacts', value: artifacts });
  }
  return fields;
}

function getScoutScoreFields(scoutProposal: ScoutProposalMetadata): ProposalField[] {
  return [
    { label: 'Value', value: scoutProposal.value },
    { label: 'Effort', value: scoutProposal.effort },
    { label: 'Risk', value: scoutProposal.risk },
    { label: 'Layer', value: scoutProposal.layer_impact },
    { label: 'HITL', value: scoutProposal.hitl_need },
  ];
}

function getScoutEvidence(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value
    .map((item) => formatText(item, ''))
    .filter((item) => item.length > 0);
}

function getScoutDisplay(proposal: ProposalSnapshot): ScoutDisplay {
  const scoutProposal = getScoutProposal(proposal);
  if (scoutProposal) {
    return {
      title: formatText(scoutProposal.title, proposal.title),
      summary: formatText(
        scoutProposal.description,
        formatText(proposal.summary, 'Scout found a proposal for operator review.'),
      ),
      fields: getScoutScoreFields(scoutProposal),
      validation: formatText(scoutProposal.validation_path, ''),
      evidence: getScoutEvidence(scoutProposal.evidence),
      implementationSlice: formatText(scoutProposal.implementation_slice, ''),
    };
  }

  return {
    title: proposal.title,
    summary: formatText(proposal.summary, 'Scout found a proposal for operator review.'),
    fields: getScoutMetadataFields(proposal),
    validation: null,
    evidence: [],
    implementationSlice: null,
  };
}

function ProposalSummary({
  proposal,
  proposalType,
  scoutDisplay,
}: {
  proposal: ProposalSnapshot;
  proposalType: ProposalType;
  scoutDisplay?: ScoutDisplay;
}) {
  if (proposalType === ProposalType.SCOUT) {
    return (
      <p className="proposal-summary proposal-summary-scout">
        {scoutDisplay?.summary || 'Scout found a proposal for operator review.'}
      </p>
    );
  }

  const summary = formatText(proposal.summary, 'No summary provided.');
  return <p className="proposal-summary">{summary}</p>;
}

function ProposalTypeBadge({ proposal }: { proposal: ProposalSnapshot }) {
  const proposalType = getProposalType(proposal);
  if (proposalType === ProposalType.WORKER_RELIABILITY) {
    return <span className="proposal-type-badge">Reliability</span>;
  }
  if (proposalType === ProposalType.REFLECTION) {
    return (
      <span className="proposal-type-badge proposal-type-reflection">
        <Sparkles size={14} />
        Improvement
      </span>
    );
  }
  return (
    <span className="proposal-type-badge proposal-type-scout">
      <Lightbulb size={14} />
      Scout idea
    </span>
  );
}

function ReliabilityProposalDetails({ proposal }: { proposal: ProposalSnapshot }) {
  const metadata = proposal.metadata_payload;
  const recommendation = asRecord(metadata.recommendation);
  const limitations = Array.isArray(recommendation?.limitations)
    ? recommendation.limitations.filter((value): value is string => typeof value === 'string')
    : [];
  return (
    <div className="proposal-reflection-details">
      {limitations.length > 0 && <ul>{limitations.map((value, index) => <li key={index}>{value}</li>)}</ul>}
      {typeof metadata.snapshot_id === 'string' && (
        <Link to={`/metrics?reliability_snapshot=${encodeURIComponent(metadata.snapshot_id)}`}>
          View pinned reliability snapshot
        </Link>
      )}
      <p>Acceptance records your decision for this snapshot.</p>
    </div>
  );
}

function ReflectionProposalDetails({ proposal }: { proposal: ProposalSnapshot }) {
  const suggestion = getImprovementSuggestion(proposal);
  const scoring = getScoring(proposal);

  if (!suggestion && !scoring?.rationale) {
    return null;
  }

  const scoreFields = suggestion
    ? [
        { label: 'Value', value: suggestion.value },
        { label: 'Effort', value: suggestion.effort },
        { label: 'Risk', value: suggestion.risk },
        { label: 'Layer', value: suggestion.layer_impact },
        { label: 'HITL', value: suggestion.hitl_need },
      ]
    : [];

  return (
    <div className="proposal-reflection-details">
      {suggestion ? (
        <>
          <dl className="proposal-score-grid" aria-label="Improvement scoring fields">
            {scoreFields.map((field) => (
              <div key={field.label} className="proposal-score-item">
                <dt>{field.label}</dt>
                <dd className={`proposal-score-value score-${scoreTone(field.label, field.value)}`}>
                  {formatLabel(field.value)}
                </dd>
              </div>
            ))}
          </dl>
          <div className="proposal-validation-path">
            <strong>Validation:</strong> {formatText(suggestion.validation_path)}
          </div>
        </>
      ) : null}

      {scoring?.rationale ? (
        <p className="proposal-scoring-rationale">{scoring.rationale}</p>
      ) : null}
    </div>
  );
}

function ReflectionProposalExpandedDetails({ proposal }: { proposal: ProposalSnapshot }) {
  const frictionReport = getFrictionReport(proposal);

  return (
    <>
      {frictionReport ? (
        <div className="proposal-expanded-section">
          <strong>Friction evidence:</strong>
          <dl className="proposal-evidence-grid">
            <div>
              <dt>Source</dt>
              <dd>{formatLabel(frictionReport.source)}</dd>
            </div>
            <div>
              <dt>Impact</dt>
              <dd>{formatLabel(frictionReport.impact)}</dd>
            </div>
            {frictionReport.description ? (
              <div className="proposal-evidence-wide">
                <dt>Description</dt>
                <dd>{frictionReport.description}</dd>
              </div>
            ) : null}
            {hasRecordValues(frictionReport.context) ? (
              <div className="proposal-evidence-wide">
                <dt>Context</dt>
                <dd>
                  <pre className="json-viewer">
                    {JSON.stringify(frictionReport.context, null, 2)}
                  </pre>
                </dd>
              </div>
            ) : null}
          </dl>
        </div>
      ) : null}
      {proposal.content ? (
        <div className="metadata-section">
          <strong>Details:</strong>
          <div className="proposal-text-block">{proposal.content}</div>
        </div>
      ) : null}
    </>
  );
}

function ScoutProposalPreview({
  proposal,
  scoutDisplay,
}: {
  proposal: ProposalSnapshot;
  scoutDisplay: ScoutDisplay;
}) {
  const scoutFocus = proposal.metadata_payload?.scout_focus;
  const hasFields = scoutDisplay.fields.length > 0;

  if (!hasFields && !scoutDisplay.validation && scoutFocus == null) {
    return null;
  }

  return (
    <div className="proposal-reflection-details">
      {hasFields ? (
        <dl className="proposal-score-grid" aria-label="Scout proposal fields">
          {scoutDisplay.fields.map((field) => (
            <div key={field.label} className="proposal-score-item">
              <dt>{field.label}</dt>
              <dd className={`proposal-score-value score-${scoreTone(field.label, field.value)}`}>
                {formatLabel(field.value)}
              </dd>
            </div>
          ))}
        </dl>
      ) : null}

      {scoutDisplay.validation ? (
        <div className="proposal-validation-path">
          <strong>Validation:</strong> {scoutDisplay.validation}
        </div>
      ) : null}

      {scoutFocus != null ? (
        <div className="proposal-validation-path">
          <strong>Focus:</strong> {formatText(scoutFocus)}
        </div>
      ) : null}
    </div>
  );
}

function ScoutProposalExpandedDetails({
  proposal,
  scoutDisplay,
}: {
  proposal: ProposalSnapshot;
  scoutDisplay: ScoutDisplay;
}) {
  const filesChanged = proposal.metadata_payload?.files_changed;
  const diffText = proposal.metadata_payload?.diff_text;

  const hasEvidence = scoutDisplay.evidence.length > 0;
  const hasImplementationSlice = Boolean(scoutDisplay.implementationSlice);

  return (
    <>
      {hasEvidence ? (
        <div className="metadata-section">
          <strong>Evidence:</strong>
          <ul className="proposal-evidence-list">
            {scoutDisplay.evidence.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      ) : null}

      {hasImplementationSlice ? (
        <div className="metadata-section">
          <strong>Implementation Slice:</strong>
          <div className="proposal-text-block">{scoutDisplay.implementationSlice}</div>
        </div>
      ) : null}

      {proposal.content ? (
        <div className="metadata-section">
          <strong>Details:</strong>
          <div className="proposal-text-block">{proposal.content}</div>
        </div>
      ) : null}

      {filesChanged != null ? (
        <div className="metadata-section">
          <strong>Files Changed:</strong>
          <pre className="json-viewer">{renderMetadataValue(filesChanged)}</pre>
        </div>
      ) : null}
      {diffText != null ? (
        <div className="metadata-section">
          <strong>Diff:</strong>
          <pre className="json-viewer">{renderMetadataValue(diffText)}</pre>
        </div>
      ) : null}
    </>
  );
}

function ProposalCard({
  proposal,
  isBusy,
  onAccept,
  onReject,
}: {
  proposal: ProposalSnapshot;
  isBusy: boolean;
  onAccept: (proposal: ProposalSnapshot) => void;
  onReject: (proposal: ProposalSnapshot) => void;
}) {
  const [isDetailsOpen, setIsDetailsOpen] = useState(false);
  const proposalType = getProposalType(proposal);
  const scoutDisplay = proposalType === ProposalType.SCOUT ? getScoutDisplay(proposal) : null;
  const targetRepo = resolveProposalRepo(proposal);
  const acceptLabel = proposalType === ProposalType.REFLECTION
    ? 'Approve Improvement'
    : proposalType === ProposalType.WORKER_RELIABILITY ? 'Record acceptance' : 'Accept Idea';

  const hasScoutDetails = Boolean(
    scoutDisplay &&
      (proposal.content ||
        (Array.isArray(proposal.metadata_payload?.files_changed)
          ? proposal.metadata_payload.files_changed.length > 0
          : proposal.metadata_payload?.files_changed != null) ||
        (typeof proposal.metadata_payload?.diff_text === 'string'
          ? proposal.metadata_payload.diff_text.trim().length > 0
          : proposal.metadata_payload?.diff_text != null) ||
        scoutDisplay.evidence.length > 0 ||
        Boolean(scoutDisplay.implementationSlice)),
  );
  const hasReflectionDetails = Boolean(
    proposalType === ProposalType.REFLECTION &&
      (getFrictionReport(proposal) || proposal.content),
  );
  const hasDetails = hasScoutDetails || hasReflectionDetails;
  const detailsId = `proposal-details-${proposal.proposal_id}`;

  return (
    <article className={`memory-card proposal-card proposal-card-${proposalType}`}>
      <div className="proposal-card-header">
        <div className="proposal-title-group">
          <div className="proposal-meta-row">
            <ProposalTypeBadge proposal={proposal} />
            {targetRepo ? (
              <span className="proposal-repo-badge" title={targetRepo.raw}>
                <FolderGit2 size={12} />
                {targetRepo.label}
              </span>
            ) : null}
            <span className="proposal-created-at">{formatDate(proposal.created_at)}</span>
          </div>
          <h3 className="memory-key">{scoutDisplay?.title || proposal.title}</h3>
        </div>
      </div>

      <div className="memory-content proposal-card-content">
        <ProposalSummary
          proposal={proposal}
          proposalType={proposalType}
          scoutDisplay={scoutDisplay || undefined}
        />
        {proposalType === ProposalType.REFLECTION ? (
          <ReflectionProposalDetails proposal={proposal} />
        ) : proposalType === ProposalType.WORKER_RELIABILITY ? (
          <ReliabilityProposalDetails proposal={proposal} />
        ) : scoutDisplay ? (
          <ScoutProposalPreview proposal={proposal} scoutDisplay={scoutDisplay} />
        ) : null}

        {hasDetails ? (
          <div className="proposal-details-panel">
            <button
              type="button"
              className="proposal-details-toggle"
              aria-expanded={isDetailsOpen}
              aria-controls={detailsId}
              onClick={() => setIsDetailsOpen((prev) => !prev)}
            >
              <span>Details</span>
              {isDetailsOpen ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
            </button>
            {isDetailsOpen ? (
              <div id={detailsId} className="proposal-details-content">
                {proposalType === ProposalType.REFLECTION ? (
                  <ReflectionProposalExpandedDetails proposal={proposal} />
                ) : scoutDisplay ? (
                  <ScoutProposalExpandedDetails
                    proposal={proposal}
                    scoutDisplay={scoutDisplay}
                  />
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>

      <div className="memory-footer proposal-actions">
        <button
          type="button"
          className="button button-success"
          onClick={() => onAccept(proposal)}
          disabled={isBusy}
        >
          <CheckCircle size={16} /> {acceptLabel}
        </button>
        <button
          type="button"
          className="button button-danger"
          onClick={() => onReject(proposal)}
          disabled={isBusy}
        >
          <XCircle size={16} /> Reject
        </button>
      </div>
    </article>
  );
}

export function IdeaInboxPage() {
  const queryClient = useQueryClient();
  const [actionError, setActionError] = useState<string | null>(null);
  const [activeFilter, setActiveFilter] = useState<ProposalFilter>('all');

  const { data: proposals = [], isLoading, error, refetch } = useQuery({
    queryKey: ['proposals', ProposalStatus.PENDING_REVIEW],
    queryFn: () => api.listProposals(ProposalStatus.PENDING_REVIEW),
    refetchInterval: 30000,
  });

  const counts = useMemo<Record<ProposalFilter, number>>(() => {
    return proposals.reduce(
      (acc, proposal) => {
        acc.all += 1;
        acc[getProposalType(proposal)] += 1;
        return acc;
      },
      { all: 0, [ProposalType.SCOUT]: 0, [ProposalType.REFLECTION]: 0, [ProposalType.WORKER_RELIABILITY]: 0 },
    );
  }, [proposals]);

  const filteredProposals = useMemo(() => {
    if (activeFilter === 'all') {
      return proposals;
    }
    return proposals.filter((proposal) => getProposalType(proposal) === activeFilter);
  }, [activeFilter, proposals]);

  const acceptMutation = useMutation({
    mutationFn: (proposalId: string) => api.acceptProposal(proposalId),
    onMutate: () => {
      setActionError(null);
    },
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ['proposals'] });
      if (result && !('proposal_id' in result)) {
        queryClient.invalidateQueries({ queryKey: ['tasks'] });
      }
      setActionError(null);
    },
    onError: (err) => {
      const msg = err instanceof Error ? err.message : 'Failed to accept proposal';
      setActionError(msg);
    },
  });

  const rejectMutation = useMutation({
    mutationFn: (proposalId: string) => api.rejectProposal(proposalId),
    onMutate: () => {
      setActionError(null);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['proposals'] });
      setActionError(null);
    },
    onError: (err) => {
      const msg = err instanceof Error ? err.message : 'Failed to reject proposal';
      setActionError(msg);
    },
  });

  const handleAccept = (proposal: ProposalSnapshot) => {
    acceptMutation.mutate(proposal.proposal_id);
  };

  const handleReject = (proposal: ProposalSnapshot) => {
    const noun = getProposalType(proposal) === ProposalType.REFLECTION ? 'improvement' : 'idea';
    if (window.confirm(`Are you sure you want to reject this ${noun}?`)) {
      rejectMutation.mutate(proposal.proposal_id);
    }
  };

  return (
    <DashboardLayout>
      <div className="metrics-page proposals-page">
        <header className="metrics-header proposals-header">
          <div className="header-title">
            <Lightbulb className="header-icon" />
            <h2>Review Queue</h2>
          </div>
          <p className="header-description">
            Scout ideas, structural improvements, and reliability recommendations waiting for review.
          </p>
        </header>

        <div className="proposal-filter-bar" role="group" aria-label="Proposal type filters">
          {PROPOSAL_FILTERS.map((filter) => (
            <button
              key={filter.value}
              className={`proposal-filter-button ${activeFilter === filter.value ? 'active' : ''}`}
              aria-pressed={activeFilter === filter.value}
              aria-label={`Show ${filter.label.toLowerCase()} proposals`}
              onClick={() => setActiveFilter(filter.value)}
            >
              <span>{filter.label}</span>
              <span className="proposal-filter-count">{counts[filter.value]}</span>
            </button>
          ))}
        </div>

        {error ? (
          <div className="error-banner">
            Failed to load proposals: {error instanceof Error ? error.message : String(error)}
            <button onClick={() => refetch()} className="retry-button">Retry</button>
          </div>
        ) : null}

        {actionError ? (
          <div className="error-banner">
            Action failed: {actionError}
            <button onClick={() => setActionError(null)} className="retry-button">Dismiss</button>
          </div>
        ) : null}

        <div className="proposals-list">
          {isLoading ? (
            <div className="loading-state">Loading proposals...</div>
          ) : filteredProposals.length === 0 ? (
            <div className="empty-state">
              <Lightbulb size={48} className="empty-icon" />
              <h3>No pending {getProposalTypeLabel(activeFilter)}</h3>
              <p>New items appear when they are ready for operator review.</p>
            </div>
          ) : (
            <div className="card-grid proposals-grid">
              {filteredProposals.map((proposal) => (
                <ProposalCard
                  key={proposal.proposal_id}
                  proposal={proposal}
                  isBusy={acceptMutation.isPending || rejectMutation.isPending}
                  onAccept={handleAccept}
                  onReject={handleReject}
                />
              ))}
            </div>
          )}
        </div>
      </div>
    </DashboardLayout>
  );
}
