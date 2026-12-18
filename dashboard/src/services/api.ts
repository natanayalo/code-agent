import {
  TaskReplayRequest,
  TaskSubmissionRequest,
  TaskSummarySnapshot,
  TaskSnapshot,
  ScoutTriggerRequest,
  InteractionInboxCard,
} from '../types/task';
import { SessionSnapshot } from '../types/session';
import {
  DependencyReviewScheduleSnapshot,
  OperationalMetrics,
  ReadinessAlertAcknowledgmentSnapshot,
  ReadinessAlertDeliverySnapshot,
  ReadinessAlertStateSnapshot,
  ReadinessSnapshot,
  ScheduledTaskSnapshot,
  ScheduleSpec,
} from '../types/metrics';
import {
  KnowledgeBaseStatsSnapshot,
  MemoryAdmissionDecisionSnapshot,
  MemoryObservationSnapshot,
  MemoryProposalCreateRequest,
  MemoryProposalSnapshot,
  MemoryProposalStatus,
  PersonalMemorySnapshot,
  PersonalMemoryUpsertRequest,
  ProjectMemorySnapshot,
  ProjectMemoryUpsertRequest,
} from '../types/memory';
import { ProposalSnapshot, ProposalStatus, ProposalType } from '../types/proposal';
import type { ReliabilitySnapshot, ReliabilityView } from '../types/workerReliability';
import { DeploymentStatus, MergeDeployment, MergeDeploymentEligibility, SeenemAllRelease } from '../types/release';
import { ToolDefinition, SandboxStatusResponse, RuntimeManifest } from '../types/system';

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '/api';
const SEENEMALL_DEPLOYMENTS_PATH = '/system/deployments/seenemall';
const SEENEMALL_MERGE_DEPLOY_PATH = `${SEENEMALL_DEPLOYMENTS_PATH}/merge-deploy`;
type InteractionResponseStatus = 'resolved' | 'rejected' | 'cancelled' | 'pending';

interface TaskInteractionResponsePayload {
  response_data: Record<string, unknown>;
  status?: InteractionResponseStatus;
}

function coerceMemoryCount(value: unknown) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return null;
  }
  const candidate = value as Partial<{ total: unknown; requires_verification: unknown }>;
  if (
    typeof candidate.total !== 'number' ||
    typeof candidate.requires_verification !== 'number'
  ) {
    return null;
  }
  return {
    total: candidate.total,
    requires_verification: candidate.requires_verification,
  };
}

function isReadinessComponent(value: unknown): boolean {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const component = value as Record<string, unknown>;
  return (
    ['ready', 'not_ready', 'unknown'].includes(String(component.status)) &&
    Array.isArray(component.reasons) &&
    component.reasons.every((reason) => typeof reason === 'string') &&
    (component.last_observed_at === null || typeof component.last_observed_at === 'string')
  );
}

function parseReadinessSnapshot(value: unknown): ReadinessSnapshot {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error('Readiness response did not match the expected contract');
  }
  const candidate = value as Partial<ReadinessSnapshot>;
  if (
    !['ready', 'not_ready'].includes(candidate.status ?? '') ||
    typeof candidate.checked_at !== 'string' ||
    !candidate.components ||
    typeof candidate.components !== 'object' ||
    Array.isArray(candidate.components) ||
    !Object.values(candidate.components).every(isReadinessComponent) ||
    !Array.isArray(candidate.degraded_reasons) ||
    !candidate.degraded_reasons.every((reason) => typeof reason === 'string')
  ) {
    throw new Error('Readiness response did not match the expected contract');
  }
  return candidate as ReadinessSnapshot;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    Object.setPrototypeOf(this, ApiError.prototype);
  }
}

async function fetchWithAuth(
  endpoint: string,
  options: RequestInit = {},
  acceptedResponseStatuses: readonly number[] = [],
) {
  const headers = {
    'Content-Type': 'application/json',
    ...options.headers,
  };

  const baseUrl = API_BASE_URL.endsWith('/') ? API_BASE_URL : `${API_BASE_URL}/`;
  const url = new URL(endpoint.replace(/^\//, ''), new URL(baseUrl, window.location.origin)).toString();

  const response = await fetch(url, {
    ...options,
    headers,
    credentials: 'include', // Enable HttpOnly cookies
  });

  if (!response.ok && !acceptedResponseStatuses.includes(response.status)) {
    let errorMessage = `API Error: ${response.status} ${response.statusText}`;
    const contentType = response.headers.get('content-type') || '';
    try {
      if (contentType.includes('application/json')) {
        const errorData = await response.json();
        if (errorData && errorData.detail) {
          errorMessage = typeof errorData.detail === 'string'
            ? errorData.detail
            : JSON.stringify(errorData.detail);
        }
      }
    } catch {
      // Fallback to default message
    }
    throw new ApiError(response.status, errorMessage);
  }

  if (response.status === 204) {
    return null;
  }

  const contentType = response.headers.get('content-type') || '';
  if (!contentType.includes('application/json')) {
    throw new Error(`Expected JSON response but received content-type: ${contentType || 'unknown'}`);
  }

  try {
    return await response.json();
  } catch {
    throw new Error('Failed to parse server response as JSON');
  }
}

export const api = {
  deployments: {
    async list(): Promise<SeenemAllRelease[]> {
      return await fetchWithAuth(SEENEMALL_DEPLOYMENTS_PATH);
    },

    async deploy(runId: string): Promise<DeploymentStatus> {
      return await fetchWithAuth(SEENEMALL_DEPLOYMENTS_PATH, {
        method: 'POST',
        body: JSON.stringify({ run_id: runId }),
      });
    },

    async status(runId: string): Promise<DeploymentStatus> {
      return await fetchWithAuth(`${SEENEMALL_DEPLOYMENTS_PATH}/${encodeURIComponent(runId)}`);
    },

    async mergeDeployments(): Promise<MergeDeployment[]> {
      return await fetchWithAuth(SEENEMALL_MERGE_DEPLOY_PATH);
    },

    async mergeEligibility(pr: number, head: string): Promise<MergeDeploymentEligibility> {
      return await fetchWithAuth(`${SEENEMALL_MERGE_DEPLOY_PATH}/eligibility/${pr}/${encodeURIComponent(head)}`);
    },

    async mergeAndDeploy(pr: number, head: string): Promise<MergeDeployment> {
      return await fetchWithAuth(SEENEMALL_MERGE_DEPLOY_PATH, {
        method: 'POST',
        body: JSON.stringify({ pr_number: pr, head_sha: head }),
      });
    },
  },

  auth: {
    async login(secret: string): Promise<{ status: string }> {
      return await fetchWithAuth('/auth/login', {
        method: 'POST',
        body: JSON.stringify({ secret }),
      });
    },

    async logout(): Promise<void> {
      await fetchWithAuth('/auth/logout', { method: 'POST' });
    },

    async status(): Promise<{ authenticated: boolean }> {
      return await fetchWithAuth('/auth/status');
    },
  },

  async listTasks(): Promise<TaskSummarySnapshot[]> {
    try {
      const data = await fetchWithAuth('/tasks');
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to fetch tasks from API', error);
      throw error;
    }
  },

  async submitTask(payload: TaskSubmissionRequest): Promise<TaskSnapshot> {
    try {
      return await fetchWithAuth('/tasks', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
    } catch (error) {
      console.warn('Failed to submit task from dashboard', error);
      throw error;
    }
  },

  async triggerScoutTask(payload?: ScoutTriggerRequest): Promise<TaskSnapshot> {
    try {
      return await fetchWithAuth('/tasks/scout/trigger', {
        method: 'POST',
        ...(payload ? { body: JSON.stringify(payload) } : {}),
      });
    } catch (error) {
      console.warn('Failed to trigger scout task', error);
      throw error;
    }
  },

  async getTask(taskId: string): Promise<TaskSnapshot> {
    try {
      return await fetchWithAuth(`/tasks/${taskId}`);
    } catch (error) {
      console.warn(`Failed to fetch task ${taskId}`, error);
      throw error;
    }
  },

  async listPendingInteractions(): Promise<InteractionInboxCard[]> {
    try {
      const data = await fetchWithAuth('/tasks/interactions/pending');
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to fetch pending interactions', error);
      throw error;
    }
  },

  async listSessions(): Promise<SessionSnapshot[]> {
    try {
      const data = await fetchWithAuth('/sessions');
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to fetch sessions from API', error);
      throw error;
    }
  },

  async listPersonalMemory(
    limit?: number,
    offset?: number,
  ): Promise<PersonalMemorySnapshot[]> {
    try {
      const query = new URLSearchParams();
      if (typeof limit === 'number') {
        query.set('limit', String(limit));
      }
      if (typeof offset === 'number') {
        query.set('offset', String(offset));
      }
      const queryString = query.toString();
      const data = await fetchWithAuth(
        `/knowledge-base/personal${queryString.length > 0 ? `?${queryString}` : ''}`
      );
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to fetch personal memory from API', error);
      throw error;
    }
  },

  async getKnowledgeBaseStats(
    repoUrl?: string,
  ): Promise<KnowledgeBaseStatsSnapshot> {
    const emptyStats: KnowledgeBaseStatsSnapshot = {
      personal: { total: 0, requires_verification: 0 },
      project: null,
      project_global: { total: 0, requires_verification: 0 },
    };
    try {
      const query = new URLSearchParams();
      if (repoUrl) {
        query.set('repo_url', repoUrl);
      }
      const queryString = query.toString();
      const data = await fetchWithAuth(
        `/knowledge-base/stats${queryString.length > 0 ? `?${queryString}` : ''}`
      );
      if (!data || typeof data !== 'object' || Array.isArray(data)) {
        return emptyStats;
      }
      const payload = data as Partial<KnowledgeBaseStatsSnapshot>;
      const personal = coerceMemoryCount(payload.personal);
      const projectGlobal = coerceMemoryCount(payload.project_global);
      if (!personal || !projectGlobal) {
        return emptyStats;
      }
      return {
        personal,
        project: coerceMemoryCount(payload.project),
        project_global: projectGlobal,
      };
    } catch (error) {
      console.warn('Failed to fetch knowledge-base stats from API', error);
      throw error;
    }
  },

  async listMemoryProposals(
    status?: MemoryProposalStatus | MemoryProposalStatus[],
    category?: 'personal' | 'project',
    repoUrl?: string,
    limit?: number,
    offset?: number,
  ): Promise<MemoryProposalSnapshot[]> {
    try {
      const query = new URLSearchParams();
      if (status) {
        const statuses = Array.isArray(status) ? status : [status];
        statuses.forEach((statusValue) => query.append('status', statusValue));
      }
      if (category) {
        query.set('category', category);
      }
      if (repoUrl) {
        query.set('repo_url', repoUrl);
      }
      if (typeof limit === 'number') {
        query.set('limit', String(limit));
      }
      if (typeof offset === 'number') {
        query.set('offset', String(offset));
      }
      const queryString = query.toString();
      const data = await fetchWithAuth(
        `/knowledge-base/memory-proposals${queryString ? `?${queryString}` : ''}`
      );
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to fetch memory proposals from API', error);
      throw error;
    }
  },

  async listMemoryObservations(
    filters: {
      repoUrl?: string;
      taskId?: string;
      sessionId?: string;
      source?: string;
      eventType?: string;
      admissionStatus?: string;
      query?: string;
      limit?: number;
      offset?: number;
    } = {},
  ): Promise<MemoryObservationSnapshot[]> {
    try {
      const query = new URLSearchParams();
      if (filters.repoUrl) {
        query.set('repo_url', filters.repoUrl);
      }
      if (filters.taskId) {
        query.set('task_id', filters.taskId);
      }
      if (filters.sessionId) {
        query.set('session_id', filters.sessionId);
      }
      if (filters.source) {
        query.set('source', filters.source);
      }
      if (filters.eventType) {
        query.set('event_type', filters.eventType);
      }
      if (filters.admissionStatus) {
        query.set('admission_status', filters.admissionStatus);
      }
      if (filters.query) {
        query.set('q', filters.query);
      }
      if (typeof filters.limit === 'number') {
        query.set('limit', String(filters.limit));
      }
      if (typeof filters.offset === 'number') {
        query.set('offset', String(filters.offset));
      }
      const queryString = query.toString();
      const data = await fetchWithAuth(
        `/knowledge-base/observations${queryString ? `?${queryString}` : ''}`
      );
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to fetch memory observations from API', error);
      throw error;
    }
  },

  async getMemoryObservation(observationId: string): Promise<MemoryObservationSnapshot> {
    try {
      return await fetchWithAuth(`/knowledge-base/observations/${observationId}`);
    } catch (error) {
      console.warn(`Failed to fetch memory observation ${observationId}`, error);
      throw error;
    }
  },

  async listMemoryAdmissionDecisions(
    filters: {
      repoUrl?: string;
      taskId?: string;
      sessionId?: string;
      decision?: string;
      sourceObservationId?: string;
      limit?: number;
      offset?: number;
    } = {},
  ): Promise<MemoryAdmissionDecisionSnapshot[]> {
    try {
      const query = new URLSearchParams();
      if (filters.repoUrl) {
        query.set('repo_url', filters.repoUrl);
      }
      if (filters.taskId) {
        query.set('task_id', filters.taskId);
      }
      if (filters.sessionId) {
        query.set('session_id', filters.sessionId);
      }
      if (filters.decision) {
        query.set('decision', filters.decision);
      }
      if (filters.sourceObservationId) {
        query.set('source_observation_id', filters.sourceObservationId);
      }
      if (typeof filters.limit === 'number') {
        query.set('limit', String(filters.limit));
      }
      if (typeof filters.offset === 'number') {
        query.set('offset', String(filters.offset));
      }
      const queryString = query.toString();
      const data = await fetchWithAuth(
        `/knowledge-base/admission-decisions${queryString ? `?${queryString}` : ''}`
      );
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to fetch memory admission decisions from API', error);
      throw error;
    }
  },

  async createMemoryProposal(
    payload: MemoryProposalCreateRequest,
  ): Promise<MemoryProposalSnapshot> {
    try {
      return await fetchWithAuth('/knowledge-base/memory-proposals', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
    } catch (error) {
      console.warn('Failed to create memory proposal', error);
      throw error;
    }
  },

  async acceptMemoryProposal(proposalId: string): Promise<MemoryProposalSnapshot> {
    try {
      return await fetchWithAuth(`/knowledge-base/memory-proposals/${proposalId}/accept`, {
        method: 'POST',
      });
    } catch (error) {
      console.warn(`Failed to accept memory proposal ${proposalId}`, error);
      throw error;
    }
  },

  async rejectMemoryProposal(proposalId: string): Promise<MemoryProposalSnapshot> {
    try {
      return await fetchWithAuth(`/knowledge-base/memory-proposals/${proposalId}/reject`, {
        method: 'POST',
      });
    } catch (error) {
      console.warn(`Failed to reject memory proposal ${proposalId}`, error);
      throw error;
    }
  },

  async searchPersonalMemory(
    queryText: string,
    limit?: number,
  ): Promise<PersonalMemorySnapshot[]> {
    try {
      const query = new URLSearchParams({
        q: queryText,
      });
      if (typeof limit === 'number') {
        query.set('limit', String(limit));
      }
      const data = await fetchWithAuth(`/knowledge-base/personal/search?${query.toString()}`);
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to search personal memory from API', error);
      throw error;
    }
  },

  async upsertPersonalMemory(
    payload: PersonalMemoryUpsertRequest,
  ): Promise<PersonalMemorySnapshot> {
    try {
      return await fetchWithAuth('/knowledge-base/personal', {
        method: 'PUT',
        body: JSON.stringify(payload),
      });
    } catch (error) {
      console.warn('Failed to upsert personal memory entry', error);
      throw error;
    }
  },

  async deletePersonalMemory(memoryKey: string): Promise<void> {
    try {
      const query = new URLSearchParams({
        memory_key: memoryKey,
      });
      await fetchWithAuth(`/knowledge-base/personal?${query.toString()}`, {
        method: 'DELETE',
      });
    } catch (error) {
      console.warn('Failed to delete personal memory entry', error);
      throw error;
    }
  },

  async listProjectMemory(
    repoUrl?: string,
    limit?: number,
    offset?: number,
  ): Promise<ProjectMemorySnapshot[]> {
    try {
      const query = new URLSearchParams();
      if (repoUrl) {
        query.set('repo_url', repoUrl);
      }
      if (typeof limit === 'number') {
        query.set('limit', String(limit));
      }
      if (typeof offset === 'number') {
        query.set('offset', String(offset));
      }
      const queryString = query.toString();
      const data = await fetchWithAuth(
        `/knowledge-base/project${queryString.length > 0 ? `?${queryString}` : ''}`
      );
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to fetch project memory from API', error);
      throw error;
    }
  },

  async searchProjectMemory(
    repoUrl: string,
    queryText: string,
    limit?: number,
  ): Promise<ProjectMemorySnapshot[]> {
    try {
      const query = new URLSearchParams({
        repo_url: repoUrl,
        q: queryText,
      });
      if (typeof limit === 'number') {
        query.set('limit', String(limit));
      }
      const data = await fetchWithAuth(`/knowledge-base/project/search?${query.toString()}`);
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to search project memory from API', error);
      throw error;
    }
  },

  async upsertProjectMemory(payload: ProjectMemoryUpsertRequest): Promise<ProjectMemorySnapshot> {
    try {
      return await fetchWithAuth('/knowledge-base/project', {
        method: 'PUT',
        body: JSON.stringify(payload),
      });
    } catch (error) {
      console.warn('Failed to upsert project memory entry', error);
      throw error;
    }
  },

  async deleteProjectMemory(repoUrl: string, memoryKey: string): Promise<void> {
    try {
      const query = new URLSearchParams({
        repo_url: repoUrl,
        memory_key: memoryKey,
      });
      await fetchWithAuth(`/knowledge-base/project?${query.toString()}`, {
        method: 'DELETE',
      });
    } catch (error) {
      console.warn('Failed to delete project memory entry', error);
      throw error;
    }
  },

  async decideTaskApproval(taskId: string, approved: boolean): Promise<unknown> {
    try {
      return await fetchWithAuth(`/tasks/${taskId}/approval`, {
        method: 'POST',
        body: JSON.stringify({ approved }),
      });
    } catch (error) {
      console.warn(`Failed to ${approved ? 'approve' : 'reject'} task ${taskId}`, error);
      throw error;
    }
  },

  async replayTask(taskId: string, replayRequest?: TaskReplayRequest): Promise<TaskSnapshot> {
    try {
      return await fetchWithAuth(`/tasks/${taskId}/replay`, {
        method: 'POST',
        ...(replayRequest ? { body: JSON.stringify(replayRequest) } : {}),
      });
    } catch (error) {
      console.warn(`Failed to replay task ${taskId}`, error);
      throw error;
    }
  },

  async cancelTask(taskId: string): Promise<TaskSnapshot> {
    try {
      return await fetchWithAuth(`/tasks/${taskId}/cancel`, {
        method: 'POST',
      });
    } catch (error) {
      console.warn(`Failed to cancel task ${taskId}`, error);
      throw error;
    }
  },

  async listProposals(
    status?: ProposalStatus | string,
    proposalType?: ProposalType | string,
  ): Promise<ProposalSnapshot[]> {
    try {
      const query = new URLSearchParams();
      if (status) {
        query.set('status', status);
      }
      if (proposalType) {
        query.set('proposal_type', proposalType);
      }
      const queryString = query.toString();
      const data = await fetchWithAuth(`/proposals${queryString ? `?${queryString}` : ''}`);
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to fetch proposals from API', error);
      throw error;
    }
  },

  async acceptProposal(proposalId: string): Promise<TaskSnapshot | ProposalSnapshot> {
    try {
      return await fetchWithAuth(`/proposals/${proposalId}/accept`, {
        method: 'POST',
      });
    } catch (error) {
      console.warn(`Failed to accept proposal ${proposalId}`, error);
      throw error;
    }
  },

  async getWorkerReliability(): Promise<ReliabilityView> {
    return fetchWithAuth('/metrics/worker-reliability');
  },

  async getWorkerReliabilitySnapshot(snapshotId: string): Promise<ReliabilitySnapshot> {
    return fetchWithAuth(`/metrics/worker-reliability/snapshots/${encodeURIComponent(snapshotId)}`);
  },

  async refreshWorkerReliability(): Promise<{ status: string }> {
    return fetchWithAuth('/metrics/worker-reliability/refresh', { method: 'POST' });
  },

  async rejectProposal(proposalId: string): Promise<ProposalSnapshot> {
    try {
      return await fetchWithAuth(`/proposals/${proposalId}/reject`, {
        method: 'POST',
      });
    } catch (error) {
      console.warn(`Failed to reject proposal ${proposalId}`, error);
      throw error;
    }
  },

  async recordInteractionResponse(
    taskId: string,
    interactionId: string,
    payload: TaskInteractionResponsePayload,
  ): Promise<TaskSnapshot> {
    try {
      return await fetchWithAuth(`/tasks/${taskId}/interactions/${interactionId}/response`, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
    } catch (error) {
      console.warn(
        `Failed to record interaction response for task ${taskId} interaction ${interactionId}`,
        error
      );
      throw error;
    }
  },

  async getMetrics(windowHours: number = 24): Promise<OperationalMetrics> {
    try {
      return await fetchWithAuth(`/metrics?window_hours=${windowHours}`);
    } catch (error) {
      console.warn('Failed to fetch metrics from API', error);
      throw error;
    }
  },

  async getReadiness(): Promise<ReadinessSnapshot> {
    try {
      return parseReadinessSnapshot(await fetchWithAuth('/ready', {}, [503]));
    } catch (error) {
      console.warn('Failed to fetch execution readiness from API', error);
      throw error;
    }
  },

  async listReadinessAlertStates(): Promise<ReadinessAlertStateSnapshot[]> {
    try {
      const data = await fetchWithAuth('/alerts/readiness');
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to fetch readiness alert states', error);
      throw error;
    }
  },

  async listReadinessAlertDeliveries(limit: number = 100): Promise<ReadinessAlertDeliverySnapshot[]> {
    try {
      const data = await fetchWithAuth(`/alerts/readiness/deliveries?limit=${limit}`);
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to fetch readiness alert deliveries', error);
      throw error;
    }
  },

  async acknowledgeReadinessIncident(
    reason: string,
    transitionNumber: number,
  ): Promise<ReadinessAlertAcknowledgmentSnapshot> {
    try {
      return await fetchWithAuth('/alerts/readiness/acknowledgments', {
        method: 'POST',
        body: JSON.stringify({ reason, transition_number: transitionNumber }),
      });
    } catch (error) {
      console.warn(`Failed to acknowledge readiness incident ${reason}`, error);
      throw error;
    }
  },

  async listDependencyReviewSchedules(): Promise<DependencyReviewScheduleSnapshot[]> {
    try {
      const data = await fetchWithAuth('/schedules');
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to fetch dependency review schedules', error);
      throw error;
    }
  },

  async createSchedule(id: string, spec: ScheduleSpec): Promise<DependencyReviewScheduleSnapshot> {
    try {
      return await fetchWithAuth(`/schedules/${encodeURIComponent(id)}`, {
        method: 'PUT', body: JSON.stringify(spec),
      });
    } catch (error) {
      console.warn('Failed to create schedule', error);
      throw error;
    }
  },

  async manageSchedule(id: string, operation: 'pause' | 'resume' | 'trigger'): Promise<DependencyReviewScheduleSnapshot> {
    try {
      return await fetchWithAuth(`/schedules/${encodeURIComponent(id)}/${operation}`, { method: 'POST' });
    } catch (error) {
      console.warn(`Failed to ${operation} schedule`, error);
      throw error;
    }
  },

  async listScheduledTasks(scheduleId: string, limit: number = 50, offset: number = 0): Promise<ScheduledTaskSnapshot[]> {
    try {
      const query = new URLSearchParams({ limit: String(limit), offset: String(offset) });
      const data = await fetchWithAuth(`/schedules/${encodeURIComponent(scheduleId)}/runs?${query}`);
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn(`Failed to fetch runs for schedule ${scheduleId}`, error);
      throw error;
    }
  },

  async getSystemTools(): Promise<ToolDefinition[]> {
    try {
      const data = await fetchWithAuth('/system/tools');
      return Array.isArray(data) ? data : [];
    } catch (error) {
      console.warn('Failed to fetch system tools from API', error);
      throw error;
    }
  },

  async getSandboxStatus(): Promise<SandboxStatusResponse> {
    try {
      return await fetchWithAuth('/system/sandbox');
    } catch (error) {
      console.warn('Failed to fetch sandbox status from API', error);
      throw error;
    }
  },

  async getRuntimeManifest(): Promise<RuntimeManifest> {
    try {
      return await fetchWithAuth('/system/runtime-manifest');
    } catch (error) {
      console.warn('Failed to fetch runtime manifest from API', error);
      throw error;
    }
  },
};

// --- Mock Data for Development ---
// (Mocks removed to prevent masking integration issues)
