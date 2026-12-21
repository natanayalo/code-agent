import { useMutation, useQuery } from '@tanstack/react-query';
import { ExternalLink, Rocket } from 'lucide-react';
import { api } from '../services/api';
import { DeploymentState, MergeDeployment, SeenemAllRelease, seenemallMergeDeploymentsKey } from '../types/release';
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
const mergeLabel: Record<MergeDeployment['state'], string> = {
  ...deploymentLabel,
  merging: 'Merging PR',
  testing: 'Testing and building',
  deploying: 'Deploying locally',
};

function ReleaseRow({ release }: { release: SeenemAllRelease }) {
  const deploy = useMutation({ mutationFn: () => api.deployments.deploy(release.run_id) });
  const initialStatus = deploy.data?.state ?? release.deployment;
  const releaseIsTerminal = release.deployment !== null && release.deployment !== 'queued';
  const status = useQuery({
    queryKey: ['seenemall-deployment', release.run_id],
    queryFn: () => api.deployments.status(release.run_id),
    enabled: initialStatus === 'queued' && !releaseIsTerminal,
    refetchInterval: ({ state }) => !state.data || state.data.state === 'queued' ? 4000 : false,
  });
  const currentStatus = releaseIsTerminal ? release.deployment : (status.data?.state ?? initialStatus);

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
  const merges = useQuery({
    queryKey: seenemallMergeDeploymentsKey,
    queryFn: () => api.deployments.mergeDeployments(),
    retry: false,
    refetchOnWindowFocus: 'always',
    refetchInterval: ({ state }) => state.data?.some(
      (item) => ['merging', 'testing', 'deploying'].includes(item.state),
    ) ? 4000 : false,
  });

  return (
    <DashboardLayout>
      <div className="dashboard-content-inner deployments-page">
        <div className="panel-header deployment-header">
          <h2><Rocket size={24} aria-hidden="true" /> Deployments</h2>
          <button type="button" className="deployment-refresh" onClick={() => {
            void releases.refetch();
            void merges.refetch();
          }} disabled={releases.isFetching || merges.isFetching}>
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
          {releases.data?.length === 0 && !merges.data?.length && <p className="deployment-status">No release runs yet.</p>}
          {merges.isError && <p role="alert">Couldn’t load merge and deploy progress.</p>}
          {!!merges.data?.length && (
            <ul className="deployment-list">
              {merges.data.map((item) => (
                <li className="deployment-row" key={`${item.pr_number}-${item.head_sha}`}>
                  <div>
                    <p className="deployment-version">PR #{item.pr_number} <code>{(item.commit ?? item.head_sha).slice(0, 8)}</code></p>
                    <p className="deployment-status" role="status">{mergeLabel[item.state]}</p>
                  </div>
                  <a className="deployment-link" target="_blank" rel="noreferrer"
                    href={item.run_id ? `${actionsUrl}/runs/${encodeURIComponent(item.run_id)}` :
                      `https://github.com/natanayalo/SeenemAll/pull/${item.pr_number}`}>
                    {item.run_id ? 'View release in GitHub' : 'View PR in GitHub'}
                    <ExternalLink size={15} aria-hidden="true" />
                  </a>
                </li>
              ))}
            </ul>
          )}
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
