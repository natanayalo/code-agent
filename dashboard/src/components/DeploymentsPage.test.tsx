import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../services/api';
import { SeenemAllRelease } from '../types/release';
import { DeploymentsPage } from './DeploymentsPage';

vi.mock('../services/api', () => ({
  api: { deployments: { list: vi.fn(), deploy: vi.fn(), status: vi.fn(), mergeDeployments: vi.fn() } },
}));

const release: SeenemAllRelease = {
  run_id: '49934409222',
  commit: 'd'.repeat(40),
  created_at: '2026-12-17T07:00:00Z',
  stage: 'ready',
  deployment: null,
};

function showDeployments() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter><DeploymentsPage /></MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('DeploymentsPage', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(api.deployments.mergeDeployments).mockResolvedValue([]);
  });

  it('shows a completed merge and deploy request after reopening the page', async () => {
    vi.mocked(api.deployments.list).mockResolvedValue([]);
    vi.mocked(api.deployments.mergeDeployments).mockResolvedValue([{
      pr_number: 54, head_sha: 'a'.repeat(40), state: 'deployed',
      commit: 'b'.repeat(40), run_id: release.run_id,
    }]);
    showDeployments();

    expect(await screen.findByText('Deployed locally')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'View release in GitHub' })).toHaveAttribute(
      'href', `https://github.com/natanayalo/SeenemAll/actions/runs/${release.run_id}`,
    );
  });

  it('opens the pending review in GitHub and refreshes the release after approval', async () => {
    vi.mocked(api.deployments.list)
      .mockResolvedValueOnce([{ ...release, stage: 'awaiting_approval' }])
      .mockResolvedValueOnce([release]);
    showDeployments();

    expect(await screen.findByRole('link', { name: 'Review in GitHub' })).toHaveAttribute(
      'href', `https://github.com/natanayalo/SeenemAll/actions/runs/${release.run_id}`,
    );
    expect(screen.queryByRole('button', { name: 'Deploy locally' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Refresh releases' }));
    expect(await screen.findByRole('button', { name: 'Deploy locally' })).toBeEnabled();
  });

  it('queues an approved release on click and shows the host result', async () => {
    vi.mocked(api.deployments.list).mockResolvedValue([release]);
    vi.mocked(api.deployments.deploy).mockResolvedValue({ run_id: release.run_id, state: 'queued' });
    vi.mocked(api.deployments.status)
      .mockResolvedValue({ run_id: release.run_id, state: 'already_current' });
    showDeployments();

    fireEvent.click(await screen.findByRole('button', { name: 'Deploy locally' }));
    expect(await screen.findByText('Already up to date')).toBeInTheDocument();
    expect(api.deployments.deploy).toHaveBeenCalledExactlyOnceWith(release.run_id);
    expect(api.deployments.status).toHaveBeenCalledWith(release.run_id);
    expect(screen.queryByRole('button', { name: 'Deploy locally' })).not.toBeInTheDocument();
  });

  it('resumes status checks for a queued deployment after reopening the page', async () => {
    vi.mocked(api.deployments.list).mockResolvedValue([{ ...release, deployment: 'queued' }]);
    vi.mocked(api.deployments.status).mockResolvedValue({ run_id: release.run_id, state: 'rolled_back' });
    showDeployments();

    expect(await screen.findByText('Previous version restored')).toBeInTheDocument();
    expect(api.deployments.deploy).not.toHaveBeenCalled();
  });

  it('can recover from an unavailable release listing', async () => {
    vi.mocked(api.deployments.list).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce([]);
    showDeployments();

    expect(await screen.findByRole('alert')).toHaveTextContent('Couldn’t load SeenemAll releases.');
    fireEvent.click(screen.getByRole('button', { name: 'Refresh releases' }));
    expect(await screen.findByText('No release runs yet.')).toBeInTheDocument();
  });

  it('keeps the action available if the request fails', async () => {
    vi.mocked(api.deployments.list).mockResolvedValue([release]);
    vi.mocked(api.deployments.deploy).mockRejectedValue(new Error('queue unavailable'));
    showDeployments();

    fireEvent.click(await screen.findByRole('button', { name: 'Deploy locally' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Couldn’t queue deployment.');
    expect(screen.getByRole('button', { name: 'Deploy locally' })).toBeEnabled();
  });

  it('replaces a cached queued status once Refresh releases reports a terminal state', async () => {
    vi.mocked(api.deployments.list)
      .mockResolvedValueOnce([{ ...release, deployment: 'queued' }])
      .mockResolvedValueOnce([{ ...release, deployment: 'deployed' }]);
    vi.mocked(api.deployments.status).mockResolvedValue({ run_id: release.run_id, state: 'queued' });
    showDeployments();

    expect(await screen.findByText('Deployment queued')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Refresh releases' }));
    expect(await screen.findByText('Deployed locally')).toBeInTheDocument();
  });
});
