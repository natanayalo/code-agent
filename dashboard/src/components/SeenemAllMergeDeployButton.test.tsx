import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { api } from '../services/api';
import { SeenemAllMergeDeployButton } from './SeenemAllMergeDeployButton';

vi.mock('../services/api', () => ({
  api: { deployments: { mergeEligibility: vi.fn(), mergeAndDeploy: vi.fn() } },
}));

const head = 'a'.repeat(40);

function showAction() {
  const client = new QueryClient();
  render(<QueryClientProvider client={client}>
    <SeenemAllMergeDeployButton pr={54} head={head} />
  </QueryClientProvider>);
}

beforeEach(() => vi.resetAllMocks());

it('requests merge and deploy for exactly the eligible revision', async () => {
  vi.mocked(api.deployments.mergeEligibility).mockResolvedValue({ eligible: true, reason: null });
  vi.mocked(api.deployments.mergeAndDeploy).mockResolvedValue({
    pr_number: 54, head_sha: head, state: 'merging', commit: null, run_id: null,
  });
  showAction();

  fireEvent.click(await screen.findByRole('button', { name: 'Merge & Deploy' }));
  expect(await screen.findByText('Track deployment in Deployments.')).toBeInTheDocument();
  expect(api.deployments.mergeAndDeploy).toHaveBeenCalledExactlyOnceWith(54, head);
});

it('keeps the action hidden while the PR needs approval', async () => {
  vi.mocked(api.deployments.mergeEligibility).mockResolvedValue({ eligible: false, reason: 'Approve this revision.' });
  showAction();

  await waitFor(() => expect(api.deployments.mergeEligibility).toHaveBeenCalledWith(54, head));
  expect(screen.queryByRole('button', { name: 'Merge & Deploy' })).not.toBeInTheDocument();
});
