import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../services/api';
import { seenemallMergeDeploymentsKey } from '../types/release';

export function SeenemAllMergeDeployButton({ pr, head }: { pr: number; head: string }) {
  const queryClient = useQueryClient();
  const eligibility = useQuery({
    queryKey: ['seenemall-merge-eligibility', pr, head],
    queryFn: () => api.deployments.mergeEligibility(pr, head),
    retry: false,
    refetchOnWindowFocus: 'always',
  });
  const deployment = useMutation({
    mutationFn: () => api.deployments.mergeAndDeploy(pr, head),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: seenemallMergeDeploymentsKey }),
  });

  if (deployment.isSuccess) return <span role="status">Track deployment in Deployments.</span>;
  if (!eligibility.data?.eligible) return null;

  return (
    <>
      <button type="button" className="btn-secondary-sm" disabled={deployment.isPending}
        onClick={() => deployment.mutate()}>
        {deployment.isPending ? 'Merging…' : 'Merge & Deploy'}
      </button>
      {deployment.isError && <span role="alert">Couldn’t confirm the merge. Check the PR and Deployments.</span>}
    </>
  );
}
