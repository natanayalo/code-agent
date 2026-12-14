
import React from 'react';
import { render, screen, fireEvent, within } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import { TaskBoard } from './TaskBoard';
import { TaskStatus } from '../types/task';

describe('TaskBoard', () => {
  const mockTasks = [
    {
      task_id: '1',
      task_text: 'Task 1',
      status: TaskStatus.PENDING,
      created_at: '2024-01-01T10:00:00Z',
    },
    {
      task_id: '2',
      task_text: 'Task 2',
      status: TaskStatus.COMPLETED,
      created_at: '2024-01-01T11:00:00Z',
    },
    {
      task_id: '3',
      task_text: 'Task 3',
      status: TaskStatus.FAILED,
      created_at: '2024-01-01T09:00:00Z',
    },
  ] as unknown as import('../types/task').TaskSummarySnapshot[];

  const mockRefetch = vi.fn();

  it('renders tasks in correct columns', () => {
    render(
      <TaskBoard
        tasks={mockTasks}
        loading={false}
        isFetching={false}
        error={null}
        refetch={mockRefetch}
      />
    );

    expect(screen.getByText('Active')).toBeInTheDocument();
    expect(screen.getByText('Completed')).toBeInTheDocument();
    expect(screen.getByText('Failed')).toBeInTheDocument();

    expect(screen.getByText('Task 1')).toBeInTheDocument();
    expect(screen.getByText('Task 2')).toBeInTheDocument();
    expect(screen.getByText('Task 3')).toBeInTheDocument();
  });

  it('toggles view mode', () => {
    render(
      <TaskBoard
        tasks={mockTasks}
        loading={false}
        isFetching={false}
        error={null}
        refetch={mockRefetch}
      />
    );

    const listToggle = screen.getByLabelText('List view');
    const gridToggle = screen.getByLabelText('Grid view');

    expect(gridToggle).toHaveClass('active');

    fireEvent.click(listToggle);
    expect(listToggle).toHaveClass('active');
    expect(gridToggle).not.toHaveClass('active');

    fireEvent.click(gridToggle);
    expect(gridToggle).toHaveClass('active');
  });

  it('handles loading state', () => {
    render(
      <TaskBoard
        tasks={[]}
        loading={true}
        isFetching={true}
        error={null}
        refetch={mockRefetch}
      />
    );

    expect(screen.getAllByText('Loading tasks...')).toHaveLength(3);
  });

  it('handles error state', () => {
    const error = new Error('Network Error');
    render(
      <TaskBoard
        tasks={[]}
        loading={false}
        isFetching={false}
        error={error}
        refetch={mockRefetch}
      />
    );

    expect(screen.getByText('Network Error')).toBeInTheDocument();
    const retryButton = screen.getByText('Try Again');
    fireEvent.click(retryButton);
    expect(mockRefetch).toHaveBeenCalled();
  });

  it('handles refresh button', () => {
    const { container } = render(
      <TaskBoard
        tasks={mockTasks}
        loading={false}
        isFetching={false}
        error={null}
        refetch={mockRefetch}
      />
    );

    const refreshButton = screen.getByLabelText('Refresh tasks');
    expect(container.querySelector('.board-header')).toContainElement(screen.getByText('Task Status Board'));
    expect(container.querySelector('.board-actions')).toContainElement(refreshButton);
    fireEvent.click(refreshButton);
    expect(mockRefetch).toHaveBeenCalled();
  });

  it('keeps long task text and metadata in constrained card regions', () => {
    const longToken = `edge-${'x'.repeat(96)}`;
    const longTask = {
      task_id: 'long-task',
      task_text: `Investigate ${longToken}`,
      status: TaskStatus.PENDING,
      created_at: new Date().toISOString(),
      repo_url: `https://github.com/natanayalo/${longToken}.git`,
      branch: `feature/${longToken}`,
      latest_run_worker: `codex-${longToken}`,
      approval_status: 'pending',
      approval_type: 'shell',
      approval_reason: `Needs permission for ${longToken}`,
    } as unknown as import('../types/task').TaskSummarySnapshot;

    const { container } = render(
      <TaskBoard
        tasks={[longTask]}
        loading={false}
        isFetching={false}
        error={null}
        refetch={mockRefetch}
      />
    );

    expect(screen.getByText(`Investigate ${longToken}`)).toHaveClass('task-title-text');
    expect(container.querySelector('.task-board')).toBeInTheDocument();
    expect(container.querySelector('.task-meta span')).toHaveTextContent(`Codex Edge Xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`);
    expect(screen.getByText(`Needs permission for ${longToken}`)).toHaveClass(
      'approval-reason',
      'truncate'
    );
  });

  it('sorts tasks by date in columns', () => {
    const sameStatusTasks = [
      {
        task_id: 'old',
        session_id: 'session-old',
        task_text: 'Old Task',
        status: TaskStatus.COMPLETED,
        priority: 0,
        created_at: '2024-01-01T10:00:00Z',
        updated_at: '2024-01-01T10:00:00Z',
      },
      {
        task_id: 'new',
        session_id: 'session-new',
        task_text: 'New Task',
        status: TaskStatus.COMPLETED,
        priority: 0,
        created_at: '2024-01-01T11:00:00Z',
        updated_at: '2024-01-01T11:00:00Z',
      },
    ];

    render(
      <TaskBoard
        tasks={sameStatusTasks}
        loading={false}
        isFetching={false}
        error={null}
        refetch={mockRefetch}
      />
    );

    const completedColumn = screen.getByText('Completed').closest('.board-column')!;
    const taskElements = within(completedColumn as HTMLElement).getAllByRole('heading', { level: 3 });
    const taskTexts = taskElements.map(el => el.textContent).slice(1);

    expect(taskTexts[0]).toBe('New Task');
    expect(taskTexts[1]).toBe('Old Task');
  });

  it('handles missing created_at in sorting', () => {
    const tasksWithMissingDate = [
      {
        task_id: 'no-date',
        task_text: 'No Date Task',
        status: TaskStatus.COMPLETED,
        created_at: null,
      },
      {
        task_id: 'with-date',
        task_text: 'With Date Task',
        status: TaskStatus.COMPLETED,
        created_at: '2024-01-01T10:00:00Z',
      },
    ];

    render(
      <TaskBoard
        // @ts-expect-error: testing missing created_at
        tasks={tasksWithMissingDate}
        loading={false}
        isFetching={false}
        error={null}
        refetch={mockRefetch}
      />
    );

    const completedColumn = screen.getByText('Completed').closest('.board-column')!;
    const taskElements = within(completedColumn as HTMLElement).getAllByRole('heading', { level: 3 });
    const taskTexts = taskElements.map(el => el.textContent).slice(1);

    expect(taskTexts[0]).toBe('With Date Task');
    expect(taskTexts[1]).toBe('No Date Task');
  });

  it('handles unknown status gracefully', () => {
    const unknownTask = {
      task_id: 'unknown',
      task_text: 'Unknown Status Task',
      status: 'invalid_status',
      created_at: new Date().toISOString(),
    };

    render(
      <TaskBoard
        tasks={[unknownTask] as unknown as import('../types/task').TaskSummarySnapshot[]}
        loading={false}
        isFetching={false}
        error={null}
        refetch={mockRefetch}
      />
    );

    expect(screen.queryByText('Unknown Status Task')).toBeNull();
  });

  it('forces non-terminal tasks awaiting approval into the Active column', () => {
    const pendingTask = {
      task_id: 'approval-pending',
      task_text: 'Pending Approval',
      status: TaskStatus.PENDING,
      approval_status: 'pending',
      created_at: new Date().toISOString(),
    };
    const inProgressTask = {
      task_id: 'approval-in-progress',
      task_text: 'In Progress Approval',
      status: TaskStatus.IN_PROGRESS,
      approval_status: 'pending',
      created_at: new Date().toISOString(),
    };

    render(
      <TaskBoard
        // @ts-expect-error: testing pending approval logic
        tasks={[pendingTask, inProgressTask]}
        loading={false}
        isFetching={false}
        error={null}
        refetch={mockRefetch}
      />
    );

    const activeColumn = screen.getByText('Active').closest('.board-column')!;
    expect(within(activeColumn as HTMLElement).getByText('Pending Approval')).toBeInTheDocument();
    expect(within(activeColumn as HTMLElement).getByText('In Progress Approval')).toBeInTheDocument();
    expect(within(activeColumn as HTMLElement).getAllByRole('button', { name: 'Approve' })).toHaveLength(2);
    expect(within(activeColumn as HTMLElement).getAllByRole('button', { name: 'Reject' })).toHaveLength(2);
  });

  it('keeps terminal tasks with stale pending approval in their terminal columns without approval controls', () => {
    const terminalTasks = [
      {
        task_id: 'stale-completed',
        task_text: 'Stale Completed Task',
        status: TaskStatus.COMPLETED,
        approval_status: 'pending',
        created_at: new Date().toISOString(),
      },
      {
        task_id: 'stale-failed',
        task_text: 'Stale Failed Task',
        status: TaskStatus.FAILED,
        approval_status: 'pending',
        created_at: new Date().toISOString(),
      },
      {
        task_id: 'stale-cancelled',
        task_text: 'Stale Cancelled Task',
        status: TaskStatus.CANCELLED,
        approval_status: 'pending',
        created_at: new Date().toISOString(),
      },
    ];

    render(
      <TaskBoard
        // @ts-expect-error: testing stale pending approval on terminal tasks
        tasks={terminalTasks}
        loading={false}
        isFetching={false}
        error={null}
        refetch={mockRefetch}
      />
    );

    const activeColumn = screen.getByText('Active').closest('.board-column')!;
    const completedColumn = screen.getByText('Completed').closest('.board-column')!;
    const failedColumn = screen.getByText('Failed').closest('.board-column')!;

    expect(within(activeColumn as HTMLElement).queryByText('Stale Completed Task')).toBeNull();
    expect(within(activeColumn as HTMLElement).queryByText('Stale Failed Task')).toBeNull();
    expect(within(activeColumn as HTMLElement).queryByText('Stale Cancelled Task')).toBeNull();

    expect(within(completedColumn as HTMLElement).getByText('Stale Completed Task')).toBeInTheDocument();
    expect(within(failedColumn as HTMLElement).getByText('Stale Failed Task')).toBeInTheDocument();
    expect(within(failedColumn as HTMLElement).getByText('Stale Cancelled Task')).toBeInTheDocument();

    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Reject' })).toBeNull();
  });

  it('uses one shared replay-overrides modal instance', () => {
    render(
      <TaskBoard
        tasks={mockTasks}
        loading={false}
        isFetching={false}
        error={null}
        refetch={mockRefetch}
      />
    );

    const replayOverrideButtons = screen.getAllByTitle('Replay task with overrides');
    fireEvent.click(replayOverrideButtons[0]);
    expect(screen.getAllByRole('dialog', { name: 'Replay With Overrides' })).toHaveLength(1);

    fireEvent.click(replayOverrideButtons[1]);
    expect(screen.getAllByRole('dialog', { name: 'Replay With Overrides' })).toHaveLength(1);
  });

  it('renders mobile status tabs, defaults to Failed when Active is empty, and switches tabs', () => {
    const failedAndCompleted = [
      {
        task_id: 'failed-1',
        task_text: 'Failed Audit Task',
        status: TaskStatus.FAILED,
        created_at: '2024-01-01T12:00:00Z',
      },
      {
        task_id: 'completed-1',
        task_text: 'Completed Task',
        status: TaskStatus.COMPLETED,
        created_at: '2024-01-01T11:00:00Z',
      },
    ] as unknown as import('../types/task').TaskSummarySnapshot[];

    render(
      <TaskBoard
        tasks={failedAndCompleted}
        loading={false}
        isFetching={false}
        error={null}
        refetch={mockRefetch}
      />
    );

    const activeTab = screen.getByRole('tab', { name: 'Active (0)' });
    const failedTab = screen.getByRole('tab', { name: 'Failed (1)' });
    const completedTab = screen.getByRole('tab', { name: 'Completed (1)' });

    expect(failedTab).toHaveAttribute('aria-selected', 'true');
    expect(activeTab).toHaveAttribute('aria-selected', 'false');
    expect(completedTab).toHaveAttribute('aria-selected', 'false');

    const failedColumn = screen.getByText('Failed').closest('.board-column')!;
    const completedColumn = screen.getByText('Completed').closest('.board-column')!;
    expect(failedColumn).not.toHaveClass('mobile-column-hidden');
    expect(completedColumn).toHaveClass('mobile-column-hidden');

    fireEvent.click(completedTab);
    expect(completedTab).toHaveAttribute('aria-selected', 'true');
    expect(completedColumn).not.toHaveClass('mobile-column-hidden');
    expect(failedColumn).toHaveClass('mobile-column-hidden');
  });
});
