
import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { TaskCard } from './TaskCard';
import { TaskStatus, ApprovalStatus, TaskSnapshot, TaskSummarySnapshot } from '../types/task';
import { api } from '../services/api';

vi.mock('../services/api', () => ({
  api: {
    decideTaskApproval: vi.fn(),
    replayTask: vi.fn(),
  },
}));

describe('TaskCard', () => {
  beforeEach(() => {
    vi.mocked(api.decideTaskApproval).mockClear();
    vi.mocked(api.replayTask).mockClear();
  });

  const mockTask = {
    task_id: 'test-task-1',
    task_text: 'Test task description',
    status: TaskStatus.IN_PROGRESS,
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
    session_id: 'session-123',
    priority: 0,
    repo_url: 'https://github.com/user/repo',
    branch: 'main',
    chosen_worker: 'antigravity',
    latest_run_status: TaskStatus.IN_PROGRESS,
    latest_run_worker: 'antigravity',
  };

  it('renders task details correctly', () => {
    const { container } = render(<TaskCard task={mockTask} />);

    expect(screen.getByText('Test task description')).toBeInTheDocument();
    expect(container.querySelector('.status-badge')).toHaveTextContent('in progress');
    expect(screen.getByText('repo')).toBeInTheDocument();
    expect(screen.getByText('main')).toBeInTheDocument();
    expect(screen.getByText('Antigravity')).toBeInTheDocument();
  });

  it('handles click events', () => {
    const handleClick = vi.fn();
    render(<TaskCard task={mockTask} onClick={handleClick} />);

    fireEvent.click(screen.getByText('Test task description'));
    expect(handleClick).toHaveBeenCalledTimes(1);
  });

  it('renders different status badges correctly', () => {
    const completedTask = { ...mockTask, status: TaskStatus.COMPLETED };
    const { rerender, container } = render(<TaskCard task={completedTask} />);
    expect(container.querySelector('.status-badge')).toHaveTextContent('completed');
    expect(container.querySelector('.status-badge')).toHaveClass('status-success');

    const failedTask = { ...mockTask, status: TaskStatus.FAILED };
    rerender(<TaskCard task={failedTask} />);
    expect(container.querySelector('.status-badge')).toHaveTextContent('failed');
    expect(container.querySelector('.status-badge')).toHaveClass('status-error');

    const cancelledTask = { ...mockTask, status: TaskStatus.CANCELLED };
    rerender(<TaskCard task={cancelledTask} />);
    expect(container.querySelector('.status-badge')).toHaveTextContent('cancelled');
    expect(container.querySelector('.status-badge')).toHaveClass('status-error');

    const pendingTask = { ...mockTask, status: TaskStatus.PENDING };
    rerender(<TaskCard task={pendingTask} />);
    expect(container.querySelector('.status-badge')).toHaveTextContent('pending');
    expect(container.querySelector('.status-badge')).toHaveClass('status-pending');
  });

  it('formats dates correctly for today', () => {
    const today = new Date().toISOString();
    const task = { ...mockTask, created_at: today };
    render(<TaskCard task={task} />);

    // Should contain AM or PM
    expect(screen.getByText(/AM|PM/)).toBeInTheDocument();
  });

  it('formats dates correctly for past days', () => {
    const lastYear = new Date();
    lastYear.setFullYear(lastYear.getFullYear() - 1);
    const task = { ...mockTask, created_at: lastYear.toISOString() };
    render(<TaskCard task={task} />);

    // Should contain month name (short)
    const month = lastYear.toLocaleDateString('en-US', { month: 'short' });
    expect(screen.getByText(new RegExp(month))).toBeInTheDocument();
  });

  it('handles missing or invalid dates', () => {
    const taskMissing = { ...mockTask, created_at: null };
    const { rerender } = render(<TaskCard task={taskMissing as unknown as import('../types/task').TaskSummarySnapshot} />);
    expect(screen.getByText('N/A')).toBeInTheDocument();

    const taskInvalid = { ...mockTask, created_at: 'invalid-date' };
    rerender(<TaskCard task={taskInvalid} />);
    expect(screen.getByText('N/A')).toBeInTheDocument();
  });

  it('derives repo name from various URL formats', () => {
    const testCases = [
      { url: 'https://github.com/user/my-repo.git', expected: 'my-repo' },
      { url: 'https://github.com/', expected: 'Unknown Repo' },
      { url: 'git@github.com:user/ssh-repo.git', expected: 'ssh-repo' },
      { url: 'git@github.com:', expected: 'git@github.com' },
      { url: ':', expected: 'Unknown Repo' },
      { url: '.git', expected: 'Unknown Repo' },
      { url: 'just-a-name', expected: 'just-a-name' },
      { url: '', expected: 'Unknown Repo' },
      { url: '   ', expected: 'Unknown Repo' },
    ];

    testCases.forEach(({ url, expected }) => {
      const task = { ...mockTask, repo_url: url };
      const { unmount } = render(<TaskCard task={task} />);

      if (!url) {
        expect(screen.queryByText('Unknown Repo')).toBeNull();
      } else {
        expect(screen.getByText(expected)).toBeInTheDocument();
      }

      unmount();
    });
  });

  it('handles run status classes correctly', () => {
    const statuses = [
      { status: TaskStatus.COMPLETED, expected: 'success' },
      { status: TaskStatus.FAILED, expected: 'error' },
      { status: TaskStatus.CANCELLED, expected: 'error' },
      { status: TaskStatus.IN_PROGRESS, expected: 'running' },
      { status: 'unknown', expected: 'unknown' },
    ];

    statuses.forEach(({ status, expected }) => {
      const task = { ...mockTask, latest_run_status: status };
      const { unmount, container } = render(<TaskCard task={task} />);
      const badge = container.querySelector('.run-status');
      if (badge) {
        expect(badge).toHaveTextContent(status.replace(/_/g, ' '));
        expect(badge).toHaveClass(expected);
      }
      unmount();
    });
  });

  it('handles missing run status gracefully', () => {
    const task = { ...mockTask, latest_run_status: null };
    const { container } = render(<TaskCard task={task} />);
    expect(container.querySelector('.run-status')).toBeNull();
  });

  it('handles undefined run status gracefully', () => {
    const task = { ...mockTask, latest_run_status: undefined };
    const { container } = render(<TaskCard task={task} />);
    expect(container.querySelector('.run-status')).toBeNull();
  });

  it('provides fallback for missing approval type', () => {
    const task = { ...mockTask, approval_status: 'pending' as ApprovalStatus, approval_type: null };
    render(<TaskCard task={task} />);
    expect(screen.getByText('Approval Required')).toBeInTheDocument();
  });

  describe('Approval UI', () => {
    const approvalTask = {
      ...mockTask,
      approval_status: 'pending' as ApprovalStatus,
      approval_type: 'permission_escalation',
      approval_reason: 'Testing approval',
      latest_run_requested_permission: 'dangerous_command',
    };

    it('renders approval banner when pending', () => {
      render(<TaskCard task={approvalTask} />);
      expect(screen.getByText('Permission Escalation')).toBeInTheDocument();
      expect(screen.getByText('Testing approval')).toBeInTheDocument();
      expect(screen.getByText('dangerous_command')).toBeInTheDocument();
      expect(screen.getByText('Approve')).toBeInTheDocument();
      expect(screen.getByText('Reject')).toBeInTheDocument();
    });

    it('does not render approval banner when not pending', () => {
      const approvedTask = { ...approvalTask, approval_status: 'approved' as ApprovalStatus };
      render(<TaskCard task={approvedTask} />);
      expect(screen.queryByText('Approve')).toBeNull();
    });

    it('hides approval section when task status is terminal even if approval_status is pending', () => {
      for (const status of [TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED]) {
        const { unmount } = render(<TaskCard task={{ ...approvalTask, status }} />);
        expect(screen.queryByText('Approve')).toBeNull();
        expect(screen.queryByText('Reject')).toBeNull();
        expect(screen.queryByText('Permission Escalation')).toBeNull();
        unmount();
      }
    });

    it('still displays replay error on terminal tasks with stale pending approval_status', async () => {
      vi.mocked(api.replayTask).mockRejectedValueOnce(new Error('Replay blocked'));
      const terminalTask = {
        ...approvalTask,
        status: TaskStatus.FAILED,
      };
      const { container } = render(<TaskCard task={terminalTask} />);
      fireEvent.click(container.querySelector('.btn-replay')!);

      await vi.waitFor(() => {
        expect(screen.getByText('Replay blocked')).toBeInTheDocument();
      });
    });

    it('handles approval click', async () => {
      const onRefresh = vi.fn();
      vi.mocked(api.decideTaskApproval).mockResolvedValueOnce({});
      render(<TaskCard task={approvalTask} onRefresh={onRefresh} />);

      fireEvent.click(screen.getByText('Approve'));
      expect(api.decideTaskApproval).toHaveBeenCalledWith(approvalTask.task_id, true);
      // Wait for async handler
      await vi.waitFor(() => expect(onRefresh).toHaveBeenCalled());
    });

    it('handles rejection click', async () => {
      const onRefresh = vi.fn();
      vi.mocked(api.decideTaskApproval).mockResolvedValueOnce({});
      render(<TaskCard task={approvalTask} onRefresh={onRefresh} />);

      fireEvent.click(screen.getByText('Reject'));
      expect(api.decideTaskApproval).toHaveBeenCalledWith(approvalTask.task_id, false);
      await vi.waitFor(() => expect(onRefresh).toHaveBeenCalled());
    });

    it('disables buttons during processing', async () => {
      // Create a promise we can control
      let resolveApproval: (value: unknown) => void;
      const approvalPromise = new Promise((resolve) => {
        resolveApproval = resolve;
      });
      vi.mocked(api.decideTaskApproval).mockReturnValueOnce(approvalPromise);

      render(<TaskCard task={approvalTask} />);
      const approveBtn = screen.getByText('Approve').closest('button');
      const rejectBtn = screen.getByText('Reject').closest('button');

      fireEvent.click(approveBtn!);
      expect(approveBtn).toBeDisabled();
      expect(rejectBtn).toBeDisabled();

      // @ts-expect-error: resolveApproval is captured from promise constructor
      resolveApproval({});
      await vi.waitFor(() => expect(approveBtn).not.toBeDisabled());
    });

    it('displays error message when approval fails', async () => {
      vi.mocked(api.decideTaskApproval).mockRejectedValueOnce(new Error('Conflict: Task already approved'));
      render(<TaskCard task={approvalTask} />);

      fireEvent.click(screen.getByText('Approve'));

      await vi.waitFor(() => {
        expect(screen.getByText('Conflict: Task already approved')).toBeInTheDocument();
      });
    });

    it('prevents duplicate clicks while processing', async () => {
      vi.mocked(api.decideTaskApproval).mockReturnValueOnce(new Promise(() => {})); // Never resolves
      render(<TaskCard task={approvalTask} />);

      const approveBtn = screen.getByText('Approve');
      fireEvent.click(approveBtn);
      fireEvent.click(approveBtn);

      expect(api.decideTaskApproval).toHaveBeenCalledTimes(1);
    });
  });

  describe('Replay Control', () => {
    it('renders replay controls for terminal tasks', () => {
      const completedTask = { ...mockTask, status: TaskStatus.COMPLETED };
      const { container } = render(<TaskCard task={completedTask} />);
      expect(container.querySelector('.btn-replay')).toBeInTheDocument();
      expect(container.querySelector('.btn-replay-overrides')).toBeInTheDocument();

      const failedTask = { ...mockTask, status: TaskStatus.FAILED };
      const { container: containerFailed } = render(<TaskCard task={failedTask} />);
      expect(containerFailed.querySelector('.btn-replay')).toBeInTheDocument();
      expect(containerFailed.querySelector('.btn-replay-overrides')).toBeInTheDocument();

      const cancelledTask = { ...mockTask, status: TaskStatus.CANCELLED };
      const { container: containerCancelled } = render(<TaskCard task={cancelledTask} />);
      expect(containerCancelled.querySelector('.btn-replay')).toBeInTheDocument();
      expect(containerCancelled.querySelector('.btn-replay-overrides')).toBeInTheDocument();
    });

    it('does not render replay controls for non-terminal tasks', () => {
      const runningTask = { ...mockTask, status: TaskStatus.IN_PROGRESS };
      const { container } = render(<TaskCard task={runningTask} />);
      expect(container.querySelector('.btn-replay')).toBeNull();
      expect(container.querySelector('.btn-replay-overrides')).toBeNull();

      const pendingTask = { ...mockTask, status: TaskStatus.PENDING };
      const { container: containerPending } = render(<TaskCard task={pendingTask} />);
      expect(containerPending.querySelector('.btn-replay')).toBeNull();
      expect(containerPending.querySelector('.btn-replay-overrides')).toBeNull();
    });

    it('handles replay click and prevents propagation', async () => {
      const onRefresh = vi.fn();
      const onCardClick = vi.fn();
      const completedTask = { ...mockTask, status: TaskStatus.COMPLETED };
      vi.mocked(api.replayTask).mockResolvedValueOnce({} as TaskSnapshot);

      const { container } = render(
        <TaskCard task={completedTask} onRefresh={onRefresh} onClick={onCardClick} />
      );

      const replayBtn = container.querySelector('.btn-replay');
      fireEvent.click(replayBtn!);

      expect(api.replayTask).toHaveBeenCalledWith(completedTask.task_id);
      expect(onCardClick).not.toHaveBeenCalled();
      await vi.waitFor(() => expect(onRefresh).toHaveBeenCalled());
    });

    it('disables replay button during processing', async () => {
      const completedTask = { ...mockTask, status: TaskStatus.COMPLETED };
      let resolveReplay: (value: TaskSnapshot) => void;
      const replayPromise = new Promise<TaskSnapshot>((resolve) => {
        resolveReplay = resolve;
      });
      vi.mocked(api.replayTask).mockReturnValueOnce(replayPromise);

      const { container } = render(<TaskCard task={completedTask} />);
      const replayBtn = container.querySelector('.btn-replay') as HTMLButtonElement;
      const replayOverridesBtn = container.querySelector(
        '.btn-replay-overrides'
      ) as HTMLButtonElement;

      fireEvent.click(replayBtn);
      expect(replayBtn.disabled).toBe(true);
      expect(replayOverridesBtn.disabled).toBe(true);

      // @ts-expect-error: resolveReplay is captured
      resolveReplay({});
      await vi.waitFor(() => expect(replayBtn.disabled).toBe(false));
    });

    it('displays error message when replay fails', async () => {
      const completedTask = { ...mockTask, status: TaskStatus.COMPLETED };
      vi.mocked(api.replayTask).mockRejectedValueOnce(new Error('Replay failed server-side'));

      const { container } = render(<TaskCard task={completedTask} />);
      const replayBtn = container.querySelector('.btn-replay');

      fireEvent.click(replayBtn!);

      await vi.waitFor(() => {
        expect(screen.getByText('Replay failed server-side')).toBeInTheDocument();
      });
    });

    it('handles non-Error objects in catch blocks', async () => {
      vi.mocked(api.replayTask).mockRejectedValueOnce('String error');
      const completedTask = { ...mockTask, status: TaskStatus.COMPLETED };
      render(<TaskCard task={completedTask} />);

      fireEvent.click(screen.getByTitle('Replay task (unchanged)'));

      await vi.waitFor(() => {
        expect(screen.getByText('Failed to replay task')).toBeInTheDocument();
      });
    });

    it('handles empty run status string', () => {
      const task = { ...mockTask, latest_run_status: '' };
      const { container } = render(<TaskCard task={task} />);
      expect(container.querySelector('.run-status')).toBeNull();
    });

    it('requests replay-with-overrides open and prevents propagation', () => {
      const onCardClick = vi.fn();
      const onReplayWithOverrides = vi.fn();
      const completedTask = { ...mockTask, status: TaskStatus.COMPLETED };
      render(
        <TaskCard
          task={completedTask}
          onClick={onCardClick}
          onReplayWithOverrides={onReplayWithOverrides}
        />
      );

      fireEvent.click(screen.getByTitle('Replay task with overrides'));

      expect(onReplayWithOverrides).toHaveBeenCalledWith(completedTask.task_id);
      expect(onCardClick).not.toHaveBeenCalled();
    });
  });

  describe('Delivery Metadata Lineage', () => {
    it('renders issue, PR, and CI status chips when delivery_metadata is present', () => {
      const taskWithDelivery: TaskSummarySnapshot = {
        ...mockTask,
        delivery_metadata: {
          source_issue_number: 42,
          pr_number: 105,
          pr_draft: true,
          ci_status: 'passed',
        },
      };

      render(<TaskCard task={taskWithDelivery} />);

      expect(screen.getByText('Issue #42')).toBeInTheDocument();
      expect(screen.getByText('Draft PR #105')).toBeInTheDocument();
      expect(screen.getByText('CI: passed')).toBeInTheDocument();
    });
  });

  describe('Phase 4 Scannability', () => {
    it('renders elapsed time for terminal tasks and hides redundant run status', () => {
      const completedTask: TaskSummarySnapshot = {
        ...mockTask,
        status: TaskStatus.COMPLETED,
        latest_run_status: 'success',
        created_at: '2026-06-18T12:00:00.000Z',
        updated_at: '2026-06-18T12:00:45.000Z',
      };
      const { container } = render(<TaskCard task={completedTask} />);

      expect(screen.getByText(/45s/)).toBeInTheDocument();
      expect(screen.getByText('Replay')).toBeInTheDocument();
      expect(container.querySelector('.run-status')).toBeNull();
    });

    it('renders relative time for active tasks in minutes/hours/days', () => {
      const tenMinutesAgo = new Date(Date.now() - 10 * 60 * 1000).toISOString();
      const { rerender } = render(
        <TaskCard task={{ ...mockTask, created_at: tenMinutesAgo }} />
      );
      expect(screen.getByText(/10m ago/)).toBeInTheDocument();

      const twoHoursAgo = new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString();
      rerender(<TaskCard task={{ ...mockTask, created_at: twoHoursAgo }} />);
      expect(screen.getByText(/2h ago/)).toBeInTheDocument();

      const twoDaysAgo = new Date(Date.now() - 2 * 24 * 60 * 60 * 1000).toISOString();
      rerender(<TaskCard task={{ ...mockTask, created_at: twoDaysAgo }} />);
      expect(screen.getByText(/2d ago/)).toBeInTheDocument();
    });

    it('applies pr-merged and pr-open pill styling based on PR state', () => {
      const mergedTask: TaskSummarySnapshot = {
        ...mockTask,
        delivery_metadata: { pr_number: 77, pr_draft: false, pr_state: 'merged' },
      };
      const { container, rerender } = render(<TaskCard task={mergedTask} />);
      expect(container.querySelector('.pr-badge')).toHaveClass('pr-merged');

      const openTask: TaskSummarySnapshot = {
        ...mockTask,
        delivery_metadata: { pr_number: 78, pr_draft: false, pr_state: 'open' },
      };
      rerender(<TaskCard task={openTask} />);
      expect(container.querySelector('.pr-badge')).toHaveClass('pr-open');
    });
  });
});
