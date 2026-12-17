export type DeploymentState =
  | 'queued'
  | 'deployed'
  | 'already_current'
  | 'rejected'
  | 'failed'
  | 'rolled_back'
  | 'rollback_failed';

export interface SeenemAllRelease {
  run_id: string;
  commit: string;
  created_at: string;
  stage: 'building' | 'awaiting_approval' | 'ready' | 'unavailable';
  deployment: DeploymentState | null;
}

export interface DeploymentStatus {
  run_id: string;
  state: DeploymentState;
}
