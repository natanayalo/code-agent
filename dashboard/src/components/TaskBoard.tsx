import React, { useState, useMemo } from 'react';
import { TaskSummarySnapshot, TaskStatus, isTerminalTaskStatus } from '../types/task';
import { TaskCard } from './TaskCard';
import { ReplayWithOverridesModal } from './ReplayWithOverridesModal';
import { RefreshCw, LayoutGrid, List } from 'lucide-react';

const COLUMNS = [
  {
    id: 'active',
    title: 'Active',
    statuses: [TaskStatus.PENDING, TaskStatus.IN_PROGRESS]
  },
  {
    id: 'completed',
    title: 'Completed',
    statuses: [TaskStatus.COMPLETED]
  },
  {
    id: 'failed',
    title: 'Failed',
    statuses: [TaskStatus.FAILED, TaskStatus.CANCELLED]
  },
];

const MOBILE_TAB_ORDER = [
  { id: 'active', label: 'Active' },
  { id: 'failed', label: 'Failed' },
  { id: 'completed', label: 'Completed' },
] as const;

type MobileTabId = (typeof MOBILE_TAB_ORDER)[number]['id'];

const STATUS_TO_COLUMN: Partial<Record<TaskStatus, string>> = Object.fromEntries(
  COLUMNS.flatMap(col => col.statuses.map(status => [status, col.id] as const))
);

interface TaskBoardProps {
  tasks: TaskSummarySnapshot[];
  loading: boolean;
  isFetching: boolean;
  error: unknown;
  refetch: () => void;
  selectedTaskId?: string | null;
  onTaskSelect?: (taskId: string) => void;
}

export function TaskBoard({
  tasks,
  loading,
  isFetching,
  error,
  refetch,
  selectedTaskId = null,
  onTaskSelect,
}: TaskBoardProps) {
  const [viewMode, setViewMode] = useState<'grid' | 'list'>('grid');
  const [selectedMobileTab, setSelectedMobileTab] = useState<MobileTabId | null>(null);
  const [activeReplayTaskId, setActiveReplayTaskId] = useState<string | null>(null);
  const hasError = error != null;
  const isInitialLoading = loading && tasks.length === 0;

  const groupedTasks = useMemo(() => {
    const groups: Record<string, TaskSummarySnapshot[]> = {};
    COLUMNS.forEach(col => {
      groups[col.id] = [];
    });

    tasks.forEach(task => {
      let columnId = STATUS_TO_COLUMN[task.status];
      // Force non-terminal tasks awaiting approval into the Active column for operator visibility (T-134)
      if (task.approval_status === 'pending' && !isTerminalTaskStatus(task.status)) {
        columnId = 'active';
      }
      if (columnId) {
        groups[columnId].push(task);
      }
    });

    Object.values(groups).forEach(group => {
      group.sort((a, b) => {
        const aTime = a.created_at ? new Date(a.created_at).getTime() : 0;
        const bTime = b.created_at ? new Date(b.created_at).getTime() : 0;
        return bTime - aTime;
      });
    });

    return groups;
  }, [tasks]);

  const errorMessage = error instanceof Error ? error.message : 'Failed to connect to the agent service.';
  const effectiveMobileTab: MobileTabId =
    selectedMobileTab ??
    ((groupedTasks.active?.length ?? 0) > 0
      ? 'active'
      : (groupedTasks.failed?.length ?? 0) > 0
        ? 'failed'
        : 'completed');

  return (
    <div className="task-board-container">
      {hasError && (
        <div className="board-error-banner">
          <p>{errorMessage}</p>
          <button onClick={() => refetch()}>Try Again</button>
        </div>
      )}
      <div className="board-header">
        <div className="board-info">
          <h2 className="board-title">Task Status Board</h2>
          <p className="board-subtitle">Real-time view of agent execution pipeline</p>
        </div>
        <div className="board-actions">
          <button
            className="icon-button"
            onClick={() => refetch()}
            disabled={isFetching}
            aria-label="Refresh tasks"
          >
            <RefreshCw size={18} className={isFetching ? 'spin' : ''} />
          </button>
          <div className="view-toggle">
            <button
              className={`toggle-button ${viewMode === 'grid' ? 'active' : ''}`}
              onClick={() => setViewMode('grid')}
              aria-label="Grid view"
            >
              <LayoutGrid size={18} />
            </button>
            <button
              className={`toggle-button ${viewMode === 'list' ? 'active' : ''}`}
              onClick={() => setViewMode('list')}
              aria-label="List view"
            >
              <List size={18} />
            </button>
          </div>
        </div>
      </div>

      <div className="board-mobile-tabs" role="tablist" aria-label="Filter task status">
        {MOBILE_TAB_ORDER.map(tab => {
          const count = groupedTasks[tab.id]?.length ?? 0;
          const isSelected = effectiveMobileTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={isSelected}
              className={`board-mobile-tab ${isSelected ? 'active' : ''}`}
              onClick={() => setSelectedMobileTab(tab.id)}
            >
              {`${tab.label} (${count})`}
            </button>
          );
        })}
      </div>

      <div className={`task-board view-${viewMode}`}>
        {COLUMNS.map(column => {
          const columnTasks = groupedTasks[column.id] || [];
          const isMobileHidden = column.id !== effectiveMobileTab;
          return (
            <div
              key={column.id}
              className={`board-column ${isMobileHidden ? 'mobile-column-hidden' : ''}`}
            >
              <div className="column-header">
                <h3 className="column-title">{column.title}</h3>
                <span className="column-count">{columnTasks.length}</span>
              </div>
              <div className="column-tasks">
                {isInitialLoading && (
                  <div className="empty-column">Loading tasks...</div>
                )}
                {columnTasks.map(task => (
                  <TaskCard
                    key={task.task_id}
                    task={task}
                    onRefresh={refetch}
                    onReplayWithOverrides={setActiveReplayTaskId}
                    isSelected={selectedTaskId === task.task_id}
                    onClick={onTaskSelect ? () => onTaskSelect(task.task_id) : undefined}
                  />
                ))}
                {columnTasks.length === 0 && !loading && (
                  <div className="empty-column">No tasks</div>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {activeReplayTaskId && (
        <ReplayWithOverridesModal
          taskId={activeReplayTaskId}
          isOpen={true}
          onClose={() => setActiveReplayTaskId(null)}
          onReplaySuccess={refetch}
        />
      )}
    </div>
  );
}
