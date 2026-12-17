import { useMutation, useQuery } from '@tanstack/react-query';
import { ExternalLink, Rocket } from 'lucide-react';
import { api } from '../services/api';
import { DeploymentState, SeenemAllRelease } from '../types/release';
import { DashboardLayout } from './layout/DashboardLayout';
import './DeploymentsPage.css';

const actionsUrl = 'https://github.com/natanayalo/SeenemAll/actions';
const releaseDate = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
const stageLabel: Record<SeenemAllRelease['stage'], string> = {
  building: 'Preparing release',
  awaiting_approval: 'Awaiting GitHub approval',
  ready: 'Ready to deploy',
  unavailable: 'Release unavailable',
};
const deploymentLabel: Record<DeploymentState, string> = {
  queued: 'Deployment queued',
  deployed: 'Deployed locally',
  already_current: 'Already up to date',
  rejected: 'Deployment rejected',
  failed: 'Deployment failed',
  rolled_back: 'Previous version restored',
  rollback_failed: 'Rollback needs attention',
};

function ReleaseRow({ release }: { release: SeenemAllRelease }) {
  const deploy = useMutation({ mutationFn: () => api.deployments.deploy(release.run_id) });
  const initialStatus = deploy.data?.state ?? release.deployment;
  const status = useQuery({
    queryKey: ['seenemall-deployment', release.run_id],
    queryFn: () => api.deployments.status(release.run_id),
    enabled: initialStatus === 'queued',
    refetchInterval: ({ state }) => !state.data || state.data.state === 'queued' ? 4000 : false,
  });
  const currentStatus = status.data?.state ?? initialStatus;

  return (
    <li className="deployment-row">
      <div>
        <p className="deployment-version">
          <code>{release.commit.slice(0, 8)}</code>
          <time dateTime={release.created_at}>{releaseDate.format(new Date(release.created_at))}</time>
        </p>
        <p className="deployment-status" role="status">
          {currentStatus ? deploymentLabel[currentStatus] : stageLabel[release.stage]}
        </p>
        {status.isError && <p role="alert">Couldn’t check deployment progress. Retrying…</p>}
        {deploy.isError && <p role="alert">Couldn’t queue deployment. Try again.</p>}
      </div>
      <div className="deployment-actions">
        <a
          className="deployment-link"
          href={`${actionsUrl}/runs/${encodeURIComponent(release.run_id)}`}
          target="_blank"
          rel="noreferrer"
        >
          {release.stage === 'awaiting_approval' ? 'Review in GitHub' : 'View in GitHub'}
          <ExternalLink size={15} aria-hidden="true" />
        </a>
        {release.stage === 'ready' && !currentStatus && (
          <button type="button" className="btn-primary" onClick={() => deploy.mutate()} disabled={deploy.isPending}>
            {deploy.isPending ? 'Queuing…' : 'Deploy locally'}
          </button>
        )}
      </div>
    </li>
  );
}

export function DeploymentsPage() {
  const releases = useQuery({
    queryKey: ['seenemall-releases'],
    queryFn: () => api.deployments.list(),
    retry: false,
    refetchOnWindowFocus: 'always',
  });

  return (
    <DashboardLayout>
      <div className="dashboard-content-inner deployments-page">
        <div className="panel-header deployment-header">
          <h2><Rocket size={24} aria-hidden="true" /> Deployments</h2>
          <button type="button" className="deployment-refresh" onClick={() => void releases.refetch()} disabled={releases.isFetching}>
            Refresh releases
          </button>
        </div>
        <section className="deployment-card" aria-labelledby="seenemall-releases">
          <div className="deployment-header">
            <h3 id="seenemall-releases">SeenemAll</h3>
            <a className="deployment-link" href={`${actionsUrl}/workflows/release.yml`} target="_blank" rel="noreferrer">
              Start release in GitHub <ExternalLink size={15} aria-hidden="true" />
            </a>
          </div>
          {releases.isPending && <p className="loading-spinner" role="status">Loading releases…</p>}
          {releases.isError && <p className="error-banner" role="alert">Couldn’t load SeenemAll releases.</p>}
          {releases.data?.length === 0 && <p className="deployment-status">No release runs yet.</p>}
          {releases.data && releases.data.length > 0 && (
            <ul className="deployment-list">
              {releases.data.map((release) => <ReleaseRow key={release.run_id} release={release} />)}
            </ul>
          )}
        </section>
      </div>
    </DashboardLayout>
  );
}
