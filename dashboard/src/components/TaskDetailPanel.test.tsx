
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TaskDetailPanel } from './TaskDetailPanel';
import { TaskSnapshot, TaskStatus } from '../types/task';
import { api } from '../services/api';

vi.mock('../services/api', () => ({
  api: {
    cancelTask: vi.fn(),
    listMemoryAdmissionDecisions: vi.fn(),
    listMemoryObservations: vi.fn(),
    recordInteractionResponse: vi.fn(),
    replayTask: vi.fn(),
  },
}));

const baseTask: TaskSnapshot = {
  task_id: 'task-1',
  session_id: 'session-1',
  status: TaskStatus.IN_PROGRESS,
  task_text: 'Review task detail behavior',
  priority: 0,
  created_at: '2026-04-28T00:00:00.000Z',
  updated_at: '2026-04-28T00:00:00.000Z',
  timeline: [],
  task_spec: {
    goal: 'Show task detail data',
    assumptions: [],
    acceptance_criteria: ['Criterion A'],
    non_goals: [],
    risk_level: 'low',
    task_type: 'feature',
    allowed_actions: [],
    forbidden_actions: [],
    verification_commands: [],
    expected_artifacts: [],
    requires_clarification: false,
    clarification_questions: ['Question A'],
    requires_permission: false,
    delivery_mode: 'summary',
  },
  pending_interactions: [],
};

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function buildTask(overrides: Partial<TaskSnapshot> = {}): any {
  return { ...baseTask, ...overrides };
}

function buildLatestRun(overrides: Partial<NonNullable<TaskSnapshot['latest_run']>> = {}) {
  return {
    run_id: 'run-base',
    session_id: 'session-1',
    worker_type: 'codex',
    worker_profile: 'codex-native-executor',
    runtime_mode: 'native_agent',
    workspace_id: 'workspace-1',
    status: 'success',
    started_at: '2026-04-28T00:01:05.000Z',
    finished_at: '2026-04-28T00:01:10.000Z',
    summary: 'Done',
    requested_permission: null,
    budget_usage: {},
    verifier_outcome: {},
    commands_run: [],
    files_changed_count: 0,
    files_changed: [],
    artifact_index: [],
    artifacts: [],
    ...overrides,
  };
}

function expandDebugInternals() {
  const toggle = screen.getByRole('button', { name: /Debug \/ Internals/i });
  expect(toggle).toHaveAttribute('aria-expanded', 'false');
  fireEvent.click(toggle);
  expect(toggle).toHaveAttribute('aria-expanded', 'true');
  return toggle;
}

describe('TaskDetailPanel', () => {
  beforeEach(() => {
    vi.mocked(api.listMemoryObservations).mockResolvedValue([]);
    vi.mocked(api.listMemoryAdmissionDecisions).mockResolvedValue([]);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.clearAllMocks();
  });

  it('renders task-scoped memory trace records', async () => {
    vi.mocked(api.listMemoryObservations).mockResolvedValue([
      {
        observation_id: 'obs-1',
        task_id: 'task-1',
        source: 'worker',
        event_type: 'worker_completed',
        observed_at: '2026-04-28T00:01:00.000Z',
        summary: 'Worker completed run',
        content: 'Worker run details',
        metadata_payload: {},
        privacy_stripped: false,
        admission_status: 'processed',
        decision_id: 'dec-1',
        created_at: '2026-04-28T00:01:00.000Z',
        updated_at: '2026-04-28T00:01:00.000Z',
      },
    ]);
    vi.mocked(api.listMemoryAdmissionDecisions).mockResolvedValue([
      {
        decision_id: 'dec-1',
        category: 'project',
        memory_key: 'verification_commands',
        candidate_payload: {},
        decision: 'create',
        risk_level: 'low',
        reason: 'low-risk evidenced project memory can be created.',
        task_id: 'task-1',
        source_observation_id: 'obs-1',
        created_at: '2026-04-28T00:01:02.000Z',
        updated_at: '2026-04-28T00:01:02.000Z',
      },
    ]);

    render(<TaskDetailPanel task={baseTask} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.queryByText(/Worker completed run/i)).not.toBeInTheDocument();
    expandDebugInternals();

    expect(await screen.findByText(/Worker completed run/i)).toBeInTheDocument();
    expect(screen.getByText(/verification_commands/i)).toBeInTheDocument();
  });

  it('renders decomposed execution plan nodes and evidence', () => {
    const task = buildTask({
      execution_plan: {
        plan_id: 'plan-1',
        task_id: 'task-1',
        created_at: '2026-04-28T00:00:00.000Z',
        updated_at: '2026-04-28T00:01:00.000Z',
        nodes: [
          {
            node_id: 'implement',
            goal: 'Implement the change',
            status: 'completed',
            node_kind: 'implement',
            depends_on: ['inspect'],
            retry_count: 1,
            worker_run_id: 'run-node-1',
            result_summary: 'Implementation completed',
            changed_files: ['src/example.ts'],
            attempts: [
              {
                attempt_number: 1,
                started_at: '2026-04-28T00:00:00.000Z',
                duration_ms: 42,
                status: 'completed',
                worker_type: 'codex',
                runtime_mode: 'native_agent',
                effective_input_summary: { node_id: 'implement' },
                effective_input_digest: 'a'.repeat(64),
              },
            ],
            created_at: '2026-04-28T00:00:00.000Z',
            updated_at: '2026-04-28T00:01:00.000Z',
          },
        ],
      },
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.getByText('Execution Plan')).toBeInTheDocument();
    expect(screen.getByText('Implementation completed')).toBeInTheDocument();
    expect(screen.getByText('src/example.ts')).toBeInTheDocument();
    expect(screen.getByText('run-node-1')).toBeInTheDocument();
    expect(screen.getByText(/Attempt evidence \(1\)/)).toBeInTheDocument();
  });

  it('renders empty attempt evidence without exposing optional runtime fields', () => {
    const task = buildTask({
      execution_plan: {
        plan_id: 'plan-1',
        task_id: 'task-1',
        created_at: '2026-04-28T00:00:00.000Z',
        updated_at: '2026-04-28T00:01:00.000Z',
        nodes: [
          {
            node_id: 'inspect',
            goal: 'Inspect the change',
            status: 'completed',
            retry_count: 0,
            attempts: [],
            created_at: '2026-04-28T00:00:00.000Z',
            updated_at: '2026-04-28T00:01:00.000Z',
          },
          {
            node_id: 'verify',
            goal: 'Verify the change',
            status: 'active',
            retry_count: 0,
            attempts: [
              {
                attempt_number: 1,
                started_at: '2026-04-28T00:00:00.000Z',
                status: 'started',
                effective_input_summary: {},
                effective_input_digest: 'b'.repeat(64),
              },
              {
                attempt_number: 2,
                started_at: '2026-04-28T00:01:00.000Z',
                status: 'failed',
                effective_input_summary: {},
                effective_input_digest: 'd'.repeat(64),
              },
            ],
            created_at: '2026-04-28T00:00:00.000Z',
            updated_at: '2026-04-28T00:01:00.000Z',
          },
        ],
      },
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.queryByText(/Attempt evidence \(0\)/)).not.toBeInTheDocument();
    expect(screen.getAllByText('Duration:')[0].parentElement).toHaveTextContent('running');
    expect(screen.getAllByText('Duration:')[1].parentElement).toHaveTextContent('n/a');
    expect(screen.getAllByText('Runtime:')[0].parentElement).toHaveTextContent('unknown / unknown');
    expect(screen.getAllByText('Trace:')[0].parentElement).toHaveTextContent('not captured');
  });

  it('does not render malformed or empty attempt input summaries', () => {
    const task = buildTask({
      execution_plan: {
        plan_id: 'plan-1',
        task_id: 'task-1',
        created_at: '2026-04-28T00:00:00.000Z',
        updated_at: '2026-04-28T00:01:00.000Z',
        nodes: [{
          node_id: 'verify',
          goal: 'Verify the change',
          status: 'active',
          retry_count: 0,
          attempts: [{
            attempt_number: 1,
            started_at: '2026-04-28T00:00:00.000Z',
            status: 'started',
            effective_input_summary: null as unknown as Record<string, unknown>,
            effective_input_digest: 'c'.repeat(64),
          }],
          created_at: '2026-04-28T00:00:00.000Z',
          updated_at: '2026-04-28T00:01:00.000Z',
        }],
      },
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.queryByText('Unserializable object value')).not.toBeInTheDocument();
  });

  it('renders partial memory trace empty states when only one side has records', async () => {
    vi.mocked(api.listMemoryObservations).mockResolvedValue([
      {
        observation_id: 'obs-1',
        task_id: 'task-1',
        source: 'worker',
        event_type: 'worker_completed',
        observed_at: '2026-04-28T00:01:00.000Z',
        summary: 'Worker completed run',
        content: 'Worker run details',
        metadata_payload: {},
        privacy_stripped: false,
        admission_status: 'processed',
        created_at: '2026-04-28T00:01:00.000Z',
        updated_at: '2026-04-28T00:01:00.000Z',
      },
    ]);
    vi.mocked(api.listMemoryAdmissionDecisions).mockResolvedValue([]);

    render(<TaskDetailPanel task={baseTask} loading={false} error={null} onClose={vi.fn()} />);

    expandDebugInternals();

    expect(await screen.findByText(/Worker completed run/i)).toBeInTheDocument();
    expect(screen.getByText('No admission decisions captured for this task.')).toBeInTheDocument();
  });

  it('does not emit duplicate-key warnings for repeated list items', () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {});
    const task = buildTask({
      task_spec: {
        ...baseTask.task_spec!,
        acceptance_criteria: ['Repeat me', 'Repeat me'],
        clarification_questions: ['Same question?', 'Same question?'],
      },
    });

    render(
      <TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />
    );

    const duplicateKeyWarnings = consoleError.mock.calls.filter(([message]) =>
      typeof message === 'string' && message.includes('unique "key"')
    );
    expect(duplicateKeyWarnings).toHaveLength(0);
    expect(screen.getAllByText('Repeat me')).toHaveLength(1);
  });

  it('handles nullish labels without crashing when payload fields are missing', () => {
    const malformedTask = {
      ...baseTask,
      status: undefined,
      task_spec: {
        ...baseTask.task_spec!,
        risk_level: undefined,
        task_type: null,
        delivery_mode: undefined,
      },
      pending_interactions: [
        {
          interaction_id: 'interaction-1',
          interaction_type: undefined,
          status: null,
          summary: 'Need operator input',
          hitl_mode: 'require_approval',
          data: {},
          response_data: null,
          created_at: '2026-04-28T00:00:00.000Z',
          updated_at: '2026-04-28T00:00:00.000Z',
        },
      ],
    } as unknown as TaskSnapshot;

    expect(() =>
      render(
        <TaskDetailPanel task={malformedTask} loading={false} error={null} onClose={vi.fn()} />
      )
    ).not.toThrow();
    expect(screen.getAllByText('Need operator input').length).toBeGreaterThanOrEqual(1);
  });

  it('exposes an accessible label for the close button', () => {
    render(<TaskDetailPanel task={baseTask} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.getByRole('button', { name: 'Close task detail' })).toBeInTheDocument();
  });

  it('renders timeline, command logs, and artifact metadata when run details exist', () => {
    const task = buildTask({
      timeline: [
        {
          id: 'timeline-worker-selected',
          event_type: 'worker_selected',
          attempt_number: 0,
          sequence_number: 1,
          message: 'Selected codex for execution',
          payload: { worker: 'codex' },
          created_at: '2026-04-28T00:01:00.000Z',
        },
      ],
      latest_run: {
        run_id: 'run-1',
        session_id: 'session-1',
        worker_type: 'codex',
        worker_profile: 'codex-native-executor',
        runtime_mode: 'native_agent',
        workspace_id: 'workspace-1',
        status: 'success',
        started_at: '2026-04-28T00:01:05.000Z',
        finished_at: '2026-04-28T00:01:10.000Z',
        summary: 'Done',
        requested_permission: null,
        budget_usage: { iterations_used: 1 },
        verifier_outcome: { status: 'passed' },
        commands_run: [
          {
            id: 'command-done',
            command: "printf 'done\\n' > note.txt",
            exit_code: 0,
            duration_seconds: 0.1,
            stdout_artifact_uri: 'artifacts/stdout.log',
            stderr_artifact_uri: 'artifacts/stderr.log',
          },
        ],
        files_changed_count: 1,
        files_changed: ['note.txt'],
        artifact_index: [
          {
            id: 'artifact-index-workspace',
            name: 'workspace',
            uri: '/tmp/workspace-task-1',
            artifact_type: 'workspace',
            artifact_metadata: { retained: true },
          },
        ],
        artifacts: [],
      },
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.getByText('Run Observability')).toBeInTheDocument();
    expect(screen.getByText('Codex Native Executor')).toBeInTheDocument();
    expect(screen.getByText('Native Agent')).toBeInTheDocument();
    expect(screen.getAllByText('note.txt').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('Verification Outcome')).toBeInTheDocument();
    expect(screen.getByText('No summary reported.')).toBeInTheDocument();
    expect(screen.queryByText('Timeline')).not.toBeInTheDocument();
    expect(screen.queryByText('Commands & Logs')).not.toBeInTheDocument();

    expandDebugInternals();

    expect(screen.getByText('Timeline')).toBeInTheDocument();
    expect(screen.getByText('Selected codex for execution')).toBeInTheDocument();
    expect(screen.getByText(/worker selected/i)).toBeInTheDocument();
    expect(screen.getByText('Commands & Logs')).toBeInTheDocument();
    expect(screen.getByText("printf 'done\\n' > note.txt")).toBeInTheDocument();
    expect(screen.getByText(/artifacts\/stdout\.log/i)).toBeInTheDocument();
    expect(screen.getByText(/artifacts\/stderr\.log/i)).toBeInTheDocument();
    expect(screen.getByText('Artifacts')).toBeInTheDocument();
    expect(screen.getByText('/tmp/workspace-task-1')).toBeInTheDocument();
    expect(screen.getByText(/"retained": true/)).toBeInTheDocument();
  });

  it('renders no-data states for timeline, commands, and artifacts', () => {
    render(<TaskDetailPanel task={baseTask} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.getByText('No run observability metadata available yet.')).toBeInTheDocument();
    expandDebugInternals();
    expect(screen.getByText('No timeline events recorded yet.')).toBeInTheDocument();
    expect(screen.getByText('No run metadata available yet.')).toBeInTheDocument();
    expect(screen.getByText('No trace metadata available yet.')).toBeInTheDocument();
    expect(screen.getByText('No artifacts persisted for the latest run.')).toBeInTheDocument();
  });

  it('renders memory retrieval details for memory_loaded timeline events', () => {
    const task = buildTask({
      timeline: [
        {
          id: 'timeline-memory-loaded',
          event_type: 'memory_loaded',
          attempt_number: 0,
          sequence_number: 2,
          message: 'Loaded memory',
          payload: {
            retrieval_mode: 'full_text',
            search_query: 'pytest command',
            search_limit: 20,
            personal_count: 1,
            project_count: 2,
            session_loaded: true,
            personal_keys: ['preferred_test'],
            project_keys: ['build_command', 'lint_command'],
          },
          created_at: '2026-04-28T00:02:00.000Z',
        },
      ],
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expandDebugInternals();

    expect(screen.getByText('Retrieval Mode:')).toBeInTheDocument();
    expect(screen.getByText('Full Text')).toBeInTheDocument();
    expect(screen.getByText('pytest command')).toBeInTheDocument();
    expect(screen.getByText('Personal Keys (1)')).toBeInTheDocument();
    expect(screen.getByText('Project Keys (2)')).toBeInTheDocument();
    expect(screen.getByText('preferred_test')).toBeInTheDocument();
    expect(screen.getByText('build_command')).toBeInTheDocument();
    expect(screen.getByText('lint_command')).toBeInTheDocument();
  });

  it('falls back gracefully for malformed memory_loaded payloads', () => {
    const task = buildTask({
      timeline: [
        {
          id: 'timeline-memory-loaded-malformed',
          event_type: 'memory_loaded',
          attempt_number: 0,
          sequence_number: 3,
          message: 'Loaded malformed memory payload',
          payload: 'not-an-object' as unknown as Record<string, unknown>,
          created_at: '2026-04-28T00:03:00.000Z',
        },
        {
          id: 'timeline-memory-loaded-empty',
          event_type: 'memory_loaded',
          attempt_number: 0,
          sequence_number: 4,
          message: 'Loaded sparse memory payload',
          payload: {
            retrieval_mode: null,
            search_query: '',
            search_limit: 'unknown',
            personal_count: null,
            project_count: undefined,
            session_loaded: false,
            personal_keys: 'not-a-list',
            project_keys: [],
          },
          created_at: '2026-04-28T00:04:00.000Z',
        },
      ],
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expandDebugInternals();

    expect(screen.getByText('"not-an-object"')).toBeInTheDocument();
    expect(screen.getByText('Unknown')).toBeInTheDocument();
    expect(screen.getAllByText('n/a')).toHaveLength(2);
    expect(screen.getByText('no')).toBeInTheDocument();
    expect(screen.queryByText(/Personal Keys \(/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Project Keys \(/)).not.toBeInTheDocument();
  });

  it('renders verifier outcome status, summary, and item details when present', () => {
    const task = buildTask({
      latest_run: buildLatestRun({
        files_changed: ['workers/codex_cli_worker.py'],
        verifier_outcome: {
          status: 'warning',
          summary: 'Independent verifier reported one warning.',
          items: [
            {
              label: 'independent_verifier',
              status: 'warning',
              message: 'Verifier found a flaky assertion.',
            },
          ],
        },
      }),
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.getByText('Verification Outcome')).toBeInTheDocument();
    expect(screen.getAllByText('Independent verifier reported one warning.').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('Independent Verifier:')).toBeInTheDocument();
    expect(screen.getAllByText(/flaky assertion\./i).length).toBeGreaterThanOrEqual(1);
  });

  it('handles sparse verifier payloads without crashing', () => {
    const task = buildTask({
      latest_run: buildLatestRun({
        verifier_outcome: {
          status: 123,
          items: [{ status: 'passed' }, 'bad item'],
        } as unknown as Record<string, unknown>,
      }),
    });

    expect(() =>
      render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />)
    ).not.toThrow();
    expect(screen.getByText('No verifier outcome captured for the latest run.')).toBeInTheDocument();
  });

  it('renders trace observability details from run and timeline metadata', () => {
    const task = buildTask({
      timeline: [
        {
          id: 'timeline-worker-completed',
          event_type: 'worker_completed',
          attempt_number: 0,
          sequence_number: 10,
          message: 'Worker completed',
          payload: {
            telemetry: {
              spans: [{ status: 'ok' }, { status: 'error' }, { status: 'ok' }],
              trace_ids: ['trace-from-array'],
            },
          },
          created_at: '2026-04-28T00:10:00.000Z',
        },
      ],
      latest_run: buildLatestRun({
        budget_usage: {
          telemetry: {
            trace_id: 'trace-123',
            trace_url: 'https://smith.langchain.com/public/trace/trace-123',
            span_status_counts: {
              ok: 4,
              warning: 1,
            },
          },
        },
        verifier_outcome: {
          traceparent: '00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01',
        },
      }),
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expandDebugInternals();

    expect(screen.getByText('Trace Observability')).toBeInTheDocument();
    expect(screen.getByText('Trace IDs')).toBeInTheDocument();
    expect(screen.getByText('trace-123')).toBeInTheDocument();
    expect(screen.getByText('4bf92f3577b34da6a3ce929d0e0e4736')).toBeInTheDocument();
    expect(screen.getByText('trace-from-array')).toBeInTheDocument();
    expect(screen.getByText('Provider Deep Links')).toBeInTheDocument();
    expect(
      screen.getByRole('link', {
        name: 'https://smith.langchain.com/public/trace/trace-123',
      })
    ).toHaveAttribute('href', 'https://smith.langchain.com/public/trace/trace-123');
    expect(
      screen.getByRole('link', {
        name: 'https://smith.langchain.com/public/trace/trace-123',
      })
    ).toHaveAttribute('title', 'https://smith.langchain.com/public/trace/trace-123');
    expect(
      screen.getByRole('link', {
        name: 'https://smith.langchain.com/public/trace/trace-123',
      })
    ).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.getByText('Span Status Summary')).toBeInTheDocument();
    const okRow = screen.getByText('Ok:').closest('li');
    const warningRow = screen.getByText('Warning:').closest('li');
    const errorRow = screen.getByText('Error:').closest('li');
    expect(okRow).not.toBeNull();
    expect(warningRow).not.toBeNull();
    expect(errorRow).not.toBeNull();
    expect(within(okRow as HTMLElement).getByText('6')).toBeInTheDocument();
    expect(within(warningRow as HTMLElement).getByText('1')).toBeInTheDocument();
    expect(within(errorRow as HTMLElement).getByText('1')).toBeInTheDocument();
  });

  it('renders trace observability from explicit task fields', () => {
    const task = buildTask({
      trace_id: 'explicit-trace-id',
      trace_url: 'http://localhost:6006/projects/code-agent/traces/explicit-trace-id',
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expandDebugInternals();

    expect(screen.getByText('Trace Observability')).toBeInTheDocument();
    expect(screen.getByText('Trace IDs')).toBeInTheDocument();
    expect(screen.getByText('explicit-trace-id')).toBeInTheDocument();
    expect(screen.getByText('Provider Deep Links')).toBeInTheDocument();
    expect(
      screen.getByRole('link', {
        name: 'http://localhost:6006/projects/code-agent/traces/explicit-trace-id',
      })
    ).toHaveAttribute('href', 'http://localhost:6006/projects/code-agent/traces/explicit-trace-id');
  });

  it('does not map deceptive hostnames to trusted trace providers', () => {
    const task = buildTask({
      latest_run: buildLatestRun({
        budget_usage: {
          telemetry: {
            trace_url: 'https://smith.langchain.com.evil.example/public/trace/abc',
            langfuse_trace_url: 'https://langfuse.evil.com/public/trace/def',
            phoenix_trace_url: 'https://phoenix.attacker.example/trace/ghi',
          },
        },
      }),
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expandDebugInternals();

    expect(screen.getByText('Provider Deep Links')).toBeInTheDocument();
    expect(screen.queryByText('LangSmith')).not.toBeInTheDocument();
    expect(screen.queryByText('Langfuse')).not.toBeInTheDocument();
    expect(screen.queryByText('Phoenix')).not.toBeInTheDocument();
    expect(screen.getByText('smith.langchain.com.evil.example')).toBeInTheDocument();
    expect(screen.getByText('langfuse.evil.com')).toBeInTheDocument();
    expect(screen.getByText('phoenix.attacker.example')).toBeInTheDocument();
  });

  it('renders loading and fallback error states without task data', () => {
    const { rerender } = render(
      <TaskDetailPanel task={null} loading={true} error={null} onClose={vi.fn()} />
    );
    expect(screen.getByText('Loading task detail...')).toBeInTheDocument();

    rerender(<TaskDetailPanel task={null} loading={false} error={'oops'} onClose={vi.fn()} />);
    expect(screen.getByText('Failed to load task detail.')).toBeInTheDocument();
  });

  it('renders Error instance messages when detail loading fails', () => {
    render(
      <TaskDetailPanel task={null} loading={false} error={new Error('Boom')} onClose={vi.fn()} />
    );
    expect(screen.getByText('Boom')).toBeInTheDocument();
  });

  it('falls back to persisted artifact rows and handles edge-case timeline/log branches', () => {
    const circularPayload: { self?: unknown } = {};
    circularPayload.self = circularPayload;

    const task = buildTask({
      task_spec: null,
      timeline: [
        {
          id: 'timeline-circular-payload',
          event_type: 'worker_selected',
          attempt_number: 2,
          sequence_number: 7,
          message: null,
          payload: circularPayload as unknown as Record<string, unknown>,
          created_at: 'not-a-date',
        },
      ],
      latest_run: buildLatestRun({
        commands_run: [
          {
            id: 'command-timeout',
            command: 'sleep 2',
            exit_code: 124,
            timed_out: true,
            duration_seconds: 2,
          },
          {
            id: 'command-no-duration',
            command: 'echo no-duration',
            exit_code: 0,
          },
          {
            id: 'command-bad-duration',
            command: 'echo bad-duration',
            exit_code: 0,
            duration_seconds: Number.NaN,
          },
        ],
        artifact_index: [],
        artifacts: [
          {
            artifact_id: 'artifact-1',
            artifact_type: 'log',
            name: 'stderr.log',
            uri: 'artifacts/stderr.log',
            artifact_metadata: null,
          },
        ],
      }),
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.getByText('No TaskSpec captured for this task.')).toBeInTheDocument();
    expandDebugInternals();
    expect(screen.getByText(/attempt 2/i)).toBeInTheDocument();
    expect(screen.getByText(/not-a-date/i)).toBeInTheDocument();
    expect(screen.getByText(/Unserializable Object value/i)).toBeInTheDocument();
    expect(screen.getByText(/timed out/i)).toBeInTheDocument();
    expect(screen.getByText(/2\.0s/i)).toBeInTheDocument();
    expect(screen.getByText('artifacts/stderr.log')).toBeInTheDocument();
  });

  it('renders latest-run empty command/artifact states when arrays are present but empty', () => {
    const task = buildTask({
      latest_run: buildLatestRun(),
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expandDebugInternals();
    expect(screen.getByText('No commands captured for the latest run.')).toBeInTheDocument();
    expect(screen.getByText('No artifacts persisted for the latest run.')).toBeInTheDocument();
  });

  it('prefers canonical artifact metadata when the artifact index is metadata-light', () => {
    const task = buildTask({
      latest_run: buildLatestRun({
        artifact_index: [
          {
            id: 'env-index',
            name: 'context_envelope',
            uri: 'envelope://env-canonical',
            artifact_type: 'context_envelope',
          },
        ],
        artifacts: [
          {
            artifact_id: 'env-row',
            artifact_type: 'context_envelope',
            name: 'context_envelope',
            uri: 'envelope://env-canonical',
            artifact_metadata: {
              schema_version: 1,
              envelope_id: 'env-canonical',
              objective: 'Canonical envelope objective',
              logical_attempt: 1,
            },
          },
        ],
      }),
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.queryByTestId('envelope-count-badge')).not.toBeInTheDocument();
    expandDebugInternals();

    expect(screen.getAllByText(/Canonical envelope objective/)).toHaveLength(2);
    expect(screen.getByTestId('envelope-count-badge')).toHaveTextContent('1 envelope');
  });

  it('covers sparse payload fallbacks and event-type tie-break ordering', () => {
    const task = buildTask({
      task_spec: {
        ...baseTask.task_spec!,
        acceptance_criteria: [],
        clarification_questions: [],
      },
      timeline: [
        {
          id: 'timeline-z-event',
          event_type: 'z_event',
          attempt_number: 0,
          sequence_number: 1,
          message: 'Second alphabetical event',
          payload: null,
          created_at: '',
        },
        {
          id: 'timeline-a-event',
          event_type: 'a_event',
          attempt_number: 0,
          sequence_number: 1,
          message: 'First alphabetical event',
          payload: null,
          created_at: '',
        },
      ],
      latest_run: buildLatestRun({
        commands_run: [
          {
            id: 'command-sparse',
            exit_code: 0,
          },
        ],
        artifact_index: [
          { id: 'artifact-index-sparse' },
        ],
      }),
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.queryByText('Acceptance Criteria')).not.toBeInTheDocument();
    expect(screen.queryByText('Clarification Questions')).not.toBeInTheDocument();
    expandDebugInternals();
    expect(screen.getAllByText(/unknown time/i).length).toBeGreaterThan(0);
    expect(screen.getByText('Command 1')).toBeInTheDocument();
    expect(screen.getByText('artifact')).toBeInTheDocument();
    expect(screen.getByText('No URI')).toBeInTheDocument();

    const first = screen.getByText('First alphabetical event');
    const second = screen.getByText('Second alphabetical event');
    expect(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('renders timeline in stable order by sequence then created_at', () => {
    const task = buildTask({
      timeline: [
        {
          id: 'timeline-third',
          event_type: 'worker_selected',
          attempt_number: 0,
          sequence_number: 2,
          message: 'Third event',
          payload: null,
          created_at: '2026-04-28T00:03:00.000Z',
        },
        {
          id: 'timeline-second',
          event_type: 'task_ingested',
          attempt_number: 0,
          sequence_number: 1,
          message: 'Second event',
          payload: null,
          created_at: '2026-04-28T00:02:00.000Z',
        },
        {
          id: 'timeline-first',
          event_type: 'task_ingested',
          attempt_number: 0,
          sequence_number: 1,
          message: 'First event',
          payload: null,
          created_at: '2026-04-28T00:01:00.000Z',
        },
      ],
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expandDebugInternals();

    const first = screen.getByText('First event');
    const second = screen.getByText('Second event');
    const third = screen.getByText('Third event');

    expect(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(second.compareDocumentPosition(third) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('falls back for invalid run timestamps and ignores non-http trace urls', () => {
    const task = buildTask({
      latest_run: buildLatestRun({
        started_at: 'not-a-date',
        finished_at: '2026-04-28T00:01:10.000Z',
        budget_usage: {
          telemetry: {
            trace_url: 'ftp://example.com/trace/abc',
          },
        },
      }),
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.getByText('Unknown duration')).toBeInTheDocument();
    expandDebugInternals();
    expect(screen.queryByText('Provider Deep Links')).not.toBeInTheDocument();
    expect(screen.getByText('No trace metadata available yet.')).toBeInTheDocument();
  });

  it('handles numeric span-status fields exposed directly on metadata objects', () => {
    const task = buildTask({
      latest_run: buildLatestRun({
        verifier_outcome: {
          span_status_counts: 2,
        },
      }),
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expandDebugInternals();
    expect(screen.getByText('Span Status Summary')).toBeInTheDocument();
    const row = screen.getByText('Span Status Counts:').closest('li');
    expect(row).not.toBeNull();
    expect(within(row as HTMLElement).getByText('2')).toBeInTheDocument();
  });

  it('renders and executes interaction resolve action for pending interactions', async () => {
    const onRefresh = vi.fn();
    vi.mocked(api.recordInteractionResponse).mockResolvedValue(baseTask);
    const task = buildTask({
      pending_interactions: [
        {
          interaction_id: 'interaction-1',
          interaction_type: 'clarification',
          status: 'pending',
          summary: 'Need a quick operator answer',
          hitl_mode: 'require_approval',
          data: {},
          response_data: null,
          created_at: '2026-04-28T00:00:00.000Z',
          updated_at: '2026-04-28T00:00:00.000Z',
        },
      ],
    });

    render(
      <TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} onRefresh={onRefresh} />
    );

    const textarea = screen.getByPlaceholderText(/type your response here/i);
    fireEvent.change(textarea, { target: { value: 'Test answer' } });

    fireEvent.click(screen.getByRole('button', { name: 'Resolve' }));

    await waitFor(() => expect(api.recordInteractionResponse).toHaveBeenCalledTimes(1));
    expect(api.recordInteractionResponse).toHaveBeenCalledWith(
      'task-1',
      'interaction-1',
      expect.objectContaining({
        status: 'resolved',
        response_data: expect.objectContaining({
          source: 'dashboard_operator',
          action: 'resolve',
        }),
      })
    );
    expect(onRefresh).toHaveBeenCalled();
  });

  it('renders nonempty clarification questions from interaction data', () => {
    const task = buildTask({
      pending_interactions: [
        {
          interaction_id: 'interaction-clarify',
          interaction_type: 'clarification',
          status: 'pending',
          summary: 'Task requires clarification before execution can continue.',
          hitl_mode: 'require_approval',
          data: { questions: ['Which branch should receive the fix?', '   ', 7] },
          response_data: null,
          created_at: '2026-04-28T00:00:00.000Z',
          updated_at: '2026-04-28T00:00:00.000Z',
        },
      ],
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.getByRole('heading', { name: 'Clarification needed' })).toBeInTheDocument();
    expect(screen.getByText('Which branch should receive the fix?')).toBeInTheDocument();
    expect(screen.queryByText('7')).not.toBeInTheDocument();
  });

  it('captures and sends answer text for clarification interactions', async () => {
    vi.mocked(api.recordInteractionResponse).mockResolvedValue(baseTask);
    const task = buildTask({
      pending_interactions: [
        {
          interaction_id: 'interaction-clarify',
          interaction_type: 'clarification',
          status: 'pending',
          summary: 'Need more details',
          hitl_mode: 'require_approval',
          data: {},
          response_data: null,
          created_at: '2026-04-28T00:00:00.000Z',
          updated_at: '2026-04-28T00:00:00.000Z',
        },
      ],
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    const textarea = screen.getByPlaceholderText(/type your response here/i);
    fireEvent.change(textarea, { target: { value: 'Use the main branch' } });

    fireEvent.click(screen.getByRole('button', { name: 'Resolve' }));

    await waitFor(() => expect(api.recordInteractionResponse).toHaveBeenCalledTimes(1));
    expect(api.recordInteractionResponse).toHaveBeenCalledWith(
      'task-1',
      'interaction-clarify',
      expect.objectContaining({
        response_data: expect.objectContaining({
          answer: 'Use the main branch',
        }),
      })
    );
  });

  it('shows interaction resolve errors and recovers loading state', async () => {
    vi.mocked(api.recordInteractionResponse).mockRejectedValueOnce(new Error('Conflict: already resolved'));
    const task = buildTask({
      pending_interactions: [
        {
          interaction_id: 'interaction-1',
          interaction_type: 'clarification',
          status: 'pending',
          summary: 'Need input',
          hitl_mode: 'require_approval',
          data: {},
          response_data: null,
          created_at: '2026-04-28T00:00:00.000Z',
          updated_at: '2026-04-28T00:00:00.000Z',
        },
      ],
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    const textarea = screen.getByPlaceholderText(/type your response here/i);
    fireEvent.change(textarea, { target: { value: 'Test answer' } });

    fireEvent.click(screen.getByRole('button', { name: 'Resolve' }));

    expect(await screen.findByText('Conflict: already resolved')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Resolve' })).not.toBeDisabled());
  });

  it('does not render cancel action for terminal tasks and cancels active tasks', async () => {
    const onRefresh = vi.fn();
    vi.mocked(api.cancelTask).mockResolvedValue(baseTask);
    const activeTask = buildTask({ status: TaskStatus.IN_PROGRESS });

    const { rerender } = render(
      <TaskDetailPanel
        task={activeTask}
        loading={false}
        error={null}
        onClose={vi.fn()}
        onRefresh={onRefresh}
      />
    );

    fireEvent.click(screen.getByRole('button', { name: 'Cancel Task' }));
    await waitFor(() => expect(api.cancelTask).toHaveBeenCalledWith('task-1'));
    expect(onRefresh).toHaveBeenCalled();

    rerender(
      <TaskDetailPanel
        task={buildTask({ status: TaskStatus.CANCELLED })}
        loading={false}
        error={null}
        onClose={vi.fn()}
        onRefresh={onRefresh}
      />
    );
    expect(screen.queryByRole('button', { name: 'Cancel Task' })).not.toBeInTheDocument();
  });

  it('shows cancel errors and re-enables the cancel action', async () => {
    vi.mocked(api.cancelTask).mockRejectedValueOnce(new Error('Cancel conflict'));
    const task = buildTask({ status: TaskStatus.PENDING });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    fireEvent.click(screen.getByRole('button', { name: 'Cancel Task' }));

    expect(await screen.findByText('Cancel conflict')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Cancel Task' })).not.toBeDisabled());
  });

  it('disables action buttons while loading is true', () => {
    const task = buildTask({
      status: TaskStatus.IN_PROGRESS,
      pending_interactions: [
        {
          interaction_id: 'interaction-1',
          interaction_type: 'clarification',
          status: 'pending',
          summary: 'Need input',
          hitl_mode: 'require_approval',
          data: {},
          response_data: null,
          created_at: '2026-04-28T00:00:00.000Z',
          updated_at: '2026-04-28T00:00:00.000Z',
        },
      ],
    });

    render(<TaskDetailPanel task={task} loading={true} error={null} onClose={vi.fn()} />);

    expect(screen.getByRole('button', { name: 'Cancel Task' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Resolve' })).toBeDisabled();
  });

  it('disables resolve action for terminal tasks with pending interactions', () => {
    const task = buildTask({
      status: TaskStatus.CANCELLED,
      pending_interactions: [
        {
          interaction_id: 'interaction-1',
          interaction_type: 'clarification',
          status: 'pending',
          summary: 'No longer actionable',
          hitl_mode: 'require_approval',
          data: {},
          response_data: null,
          created_at: '2026-04-28T00:00:00.000Z',
          updated_at: '2026-04-28T00:00:00.000Z',
        },
      ],
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.getByRole('button', { name: 'Resolve' })).toBeDisabled();
  });

  it('resets local action errors when selected task changes', async () => {
    vi.mocked(api.cancelTask).mockRejectedValueOnce(new Error('Cancel conflict'));
    const initialTask = buildTask({ task_id: 'task-1', status: TaskStatus.PENDING });

    const { rerender } = render(
      <TaskDetailPanel task={initialTask} loading={false} error={null} onClose={vi.fn()} />
    );

    fireEvent.click(screen.getByRole('button', { name: 'Cancel Task' }));
    expect(await screen.findByText('Cancel conflict')).toBeInTheDocument();

    rerender(
      <TaskDetailPanel
        task={buildTask({ task_id: 'task-2', status: TaskStatus.PENDING })}
        loading={false}
        error={null}
        onClose={vi.fn()}
      />
    );

    expect(screen.queryByText('Cancel conflict')).not.toBeInTheDocument();
  });

  it('clears local action errors when panel is closed and reopened for the same task', async () => {
    vi.mocked(api.cancelTask).mockRejectedValueOnce(new Error('Cancel conflict'));
    const task = buildTask({ task_id: 'task-1', status: TaskStatus.PENDING });

    const { rerender } = render(
      <TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />
    );

    fireEvent.click(screen.getByRole('button', { name: 'Cancel Task' }));
    expect(await screen.findByText('Cancel conflict')).toBeInTheDocument();

    rerender(<TaskDetailPanel task={null} loading={false} error={null} onClose={vi.fn()} />);
    rerender(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.queryByText('Cancel conflict')).not.toBeInTheDocument();
  });

  it('clears stale memory trace rows when switching tasks and the new fetch fails', async () => {
    vi.mocked(api.listMemoryObservations)
      .mockResolvedValueOnce([
        {
          observation_id: 'obs-a',
          task_id: 'task-a',
          source: 'worker',
          event_type: 'worker_completed',
          observed_at: '2026-04-28T00:01:00.000Z',
          summary: 'Task A trace',
          content: 'Task A details',
          metadata_payload: {},
          privacy_stripped: false,
          admission_status: 'processed',
          created_at: '2026-04-28T00:01:00.000Z',
          updated_at: '2026-04-28T00:01:00.000Z',
        },
      ])
      .mockRejectedValueOnce(new Error('Trace fetch failed'));
    vi.mocked(api.listMemoryAdmissionDecisions)
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([]);

    const { rerender } = render(
      <TaskDetailPanel
        task={buildTask({ task_id: 'task-a' })}
        loading={false}
        error={null}
        onClose={vi.fn()}
      />
    );

    expandDebugInternals();
    expect(await screen.findByText(/Task A trace/i)).toBeInTheDocument();

    rerender(
      <TaskDetailPanel
        task={buildTask({ task_id: 'task-b' })}
        loading={false}
        error={null}
        onClose={vi.fn()}
      />
    );

    expandDebugInternals();
    expect(await screen.findByText('Trace fetch failed')).toBeInTheDocument();
    expect(screen.queryByText(/Task A trace/i)).not.toBeInTheDocument();
    expect(screen.queryByText('No memory trace records for this task.')).not.toBeInTheDocument();
  });

  it('renders delivery metadata if present', () => {
    const task = buildTask({
      latest_run: buildLatestRun({
        delivery_metadata: {
          pr_url: 'https://github.com/test/repo/pull/123',
          branch_name: 'test-branch',
          head_sha: 'abcdef123',
          ci_status: 'failed',
          ci_failed_jobs: ['test-job-1'],
        },
      }),
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.getByText('Delivery Metadata')).toBeInTheDocument();
    expect(screen.getByText('https://github.com/test/repo/pull/123')).toBeInTheDocument();
    expect(screen.getByText('test-branch')).toBeInTheDocument();
    expect(screen.getByText('abcdef123')).toBeInTheDocument();
    expect(screen.getByText('Failed')).toBeInTheDocument();
    expect(screen.getByText('Failed CI Jobs')).toBeInTheDocument();
    expect(screen.getByText('test-job-1')).toBeInTheDocument();
  });

  it('renders sparse delivery metadata if fields are missing', () => {
    const task = buildTask({
      latest_run: buildLatestRun({
        delivery_metadata: {
          ci_status: 'passed',
        },
      }),
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.getByText('Delivery Metadata')).toBeInTheDocument();
    expect(screen.getAllByText('N/A').length).toBeGreaterThan(0);
    expect(screen.getByText('Passed')).toBeInTheDocument();
    expect(screen.queryByText('Failed CI Jobs')).not.toBeInTheDocument();
  });

  it('renders review comments in delivery metadata when present', () => {
    const task = buildTask({
      latest_run: buildLatestRun({
        delivery_metadata: {
          pr_url: 'https://github.com/test/repo/pull/123',
          branch_name: 'test-branch',
          head_sha: 'abcdef123',
          ci_status: 'passed',
          review_comments: [
            {
              id: 901,
              path: 'src/app.py',
              line: 42,
              body: 'Improve error handling',
              user_login: 'reviewer1',
              created_at: '2026-08-07T12:00:00Z',
              replied: true,
            },
          ],
        },
      }),
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    expect(screen.getByText('Review Comments')).toBeInTheDocument();
    expect(screen.getByText('src/app.py')).toBeInTheDocument();
    expect(screen.getByText('Improve error handling')).toBeInTheDocument();
    expect(screen.getByText(/@reviewer1/)).toBeInTheDocument();
    expect(screen.getByText(/replied/)).toBeInTheDocument();
  });

  it('renders full delivery lineage with linked source issue, PR state, check runs and replay action', async () => {
    const onRefresh = vi.fn();
    (api.replayTask as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      task_id: 'task-1',
      status: TaskStatus.PENDING,
    });

    const task = buildTask({
      status: TaskStatus.FAILED,
      latest_run: buildLatestRun({
        delivery_metadata: {
          source_issue_number: 42,
          source_issue_url: 'https://github.com/octocat/code-agent/issues/42',
          pr_number: 105,
          pr_url: 'https://github.com/octocat/code-agent/pull/105',
          pr_state: 'open',
          pr_draft: true,
          base_branch: 'master',
          branch_name: 'feat/fix-parser',
          head_sha: 'head12345',
          ci_status: 'failed',
          ci_failed_jobs: ['unit-tests'],
          check_runs: [
            {
              id: 9001,
              name: 'unit-tests',
              status: 'completed',
              conclusion: 'failure',
              html_url: 'https://github.com/octocat/code-agent/runs/9001',
            },
          ],
        },
      }),
    });

    render(
      <TaskDetailPanel
        task={task}
        loading={false}
        error={null}
        onClose={vi.fn()}
        onRefresh={onRefresh}
      />
    );

    // Source issue link
    const issueLink = screen.getByRole('link', { name: /#42/ });
    expect(issueLink).toHaveAttribute('href', 'https://github.com/octocat/code-agent/issues/42');

    // PR link
    const prLink = screen.getByRole('link', { name: /#105 · Draft \(open\)/ });
    expect(prLink).toHaveAttribute('href', 'https://github.com/octocat/code-agent/pull/105');

    // Base branch and head sha
    expect(screen.getByText('master')).toBeInTheDocument();
    expect(screen.getByText('head12345')).toBeInTheDocument();

    // Check runs list
    expect(screen.getByText('Check Runs')).toBeInTheDocument();
    const checkLink = screen.getByRole('link', { name: /View Check/ });
    expect(checkLink).toHaveAttribute('href', 'https://github.com/octocat/code-agent/runs/9001');

    // Safe next action guidance banner
    expect(
      screen.getByText('CI failed on GitHub — inspect check logs or replay task.')
    ).toBeInTheDocument();

    // Replay Task button triggers replayTask
    const replayBtn = screen.getByRole('button', { name: /Replay Task/ });
    fireEvent.click(replayBtn);
    expect(api.replayTask).toHaveBeenCalledWith(task.task_id);
    await waitFor(() => {
      expect(onRefresh).toHaveBeenCalled();
    });
  });

  it('renders safe next actions for pending CI, passed draft, merged, and unlinked delivery URLs', () => {
    // 1. Pending CI and unlinked non-http URLs
    const pendingTask = buildTask({
      latest_run: buildLatestRun({
        delivery_metadata: {
          source_issue_number: 99,
          source_issue_url: 'javascript:void(0)',
          pr_number: 88,
          pr_url: 'ftp://ftp.example.com/pr/88',
          pr_draft: false,
          ci_status: 'pending',
        },
      }),
    });

    const { rerender } = render(
      <TaskDetailPanel task={pendingTask} loading={false} error={null} onClose={vi.fn()} />
    );

    expect(screen.getByText('CI checks in progress — monitor draft PR checks.')).toBeInTheDocument();
    expect(screen.getByText('#99')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /#99/ })).toBeNull();
    expect(screen.getAllByText(/#88 · Ready/).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryAllByRole('link', { name: /#88/ })).toHaveLength(0);

    // 2. Passed draft PR
    const passedDraftTask = buildTask({
      latest_run: buildLatestRun({
        delivery_metadata: {
          pr_number: 110,
          pr_draft: true,
          ci_status: 'passed',
        },
      }),
    });
    rerender(<TaskDetailPanel task={passedDraftTask} loading={false} error={null} onClose={vi.fn()} />);
    expect(screen.getByText('CI passed — review draft PR on GitHub when ready.')).toBeInTheDocument();

    // 3. Merged PR
    const mergedTask = buildTask({
      latest_run: buildLatestRun({
        delivery_metadata: {
          pr_number: 111,
          pr_state: 'merged',
        },
      }),
    });
    rerender(<TaskDetailPanel task={mergedTask} loading={false} error={null} onClose={vi.fn()} />);
    expect(screen.getByText('Pull request merged.')).toBeInTheDocument();

    // 4. Pre-PR task with source issue but no PR or CI yet
    const prePrTask = buildTask({
      delivery_metadata: {
        source_issue_number: 50,
        source_issue_url: 'https://github.com/octocat/code-agent/issues/50',
      },
      latest_run: null,
    });
    rerender(<TaskDetailPanel task={prePrTask} loading={false} error={null} onClose={vi.fn()} />);
    expect(
      screen.getByText('Draft PR has not been created yet — task in progress or delivery pending.')
    ).toBeInTheDocument();
  });

  it('preserves task-level issue lineage when latest run delivery metadata omits it', () => {
    const task = buildTask({
      delivery_metadata: {
        source_issue_number: 77,
        source_issue_url: 'https://github.com/octocat/code-agent/issues/77',
        base_branch: 'master',
        branch_name: 'feature/agent-task',
      },
      latest_run: buildLatestRun({
        delivery_metadata: {
          pr_number: 222,
          pr_url: 'https://github.com/octocat/code-agent/pull/222',
          ci_status: 'passed',
          // Note: source_issue_number and source_issue_url omitted on run
        },
      }),
    });

    render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

    // Issue link from task.delivery_metadata is preserved
    const issueLink = screen.getByRole('link', { name: /#77/ });
    expect(issueLink).toHaveAttribute('href', 'https://github.com/octocat/code-agent/issues/77');

    // Run PR metadata is also rendered
    const prLinks = screen.getAllByRole('link', { name: /#222/ });
    expect(prLinks.length).toBeGreaterThanOrEqual(1);
    prLinks.forEach((prLink) => {
      expect(prLink).toHaveAttribute('href', 'https://github.com/octocat/code-agent/pull/222');
    });

    // Branch lineage preserved from task metadata
    expect(screen.getByText('feature/agent-task')).toBeInTheDocument();
  });

  describe('Phase 4 Decision Summary & Debug / Internals Drawer', () => {
    it('renders Decision Summary with status, elapsed time, bounded outcome, PR link, changed files, test/review badges, and terminal replay actions', async () => {
      const longSummary =
        'First sentence explains the fix. Second sentence confirms tests ran. Third sentence notes PR creation. Fourth sentence should be truncated from top summary for readability.';

      const task = buildTask({
        status: TaskStatus.COMPLETED,
        task_text: 'Add Decision Summary card',
        latest_run: buildLatestRun({
          started_at: '2026-04-28T00:00:00.000Z',
          finished_at: '2026-04-28T00:02:15.000Z',
          summary: longSummary,
          files_changed_count: 4,
          files_changed: ['a.ts', 'b.ts', 'c.ts', 'd.ts'],
          verifier_outcome: {
            status: 'passed',
            summary: 'All checks green.',
            items: [
              {
                id: 'v-tests',
                label: 'test_results',
                status: 'passed',
                message: '42 unit tests passed.',
              },
            ],
          },
          delivery_metadata: {
            pr_number: 326,
            pr_url: 'https://github.com/octocat/code-agent/pull/326',
            pr_draft: true,
            ci_status: 'passed',
          },
          artifacts: [
            {
              artifact_id: 'rev-1',
              artifact_type: 'independent_review_result',
              name: 'independent_review_result',
              uri: 'inline://independent_review_result',
              artifact_metadata: {
                independent_review_result: {
                  outcome: 'no_findings',
                  summary: 'Independent review found no regressions.',
                  findings: [],
                },
              },
            },
          ],
        }),
      });

      render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

      const summaryRegion = screen.getByRole('region', { name: 'Decision Summary' });
      expect(within(summaryRegion).getByText('Completed')).toBeInTheDocument();
      expect(within(summaryRegion).getByText('2m 15s')).toBeInTheDocument();
      expect(within(summaryRegion).getByText('CI: Passed')).toBeInTheDocument();
      expect(
        within(summaryRegion).getByText(/First sentence explains the fix\./)
      ).toBeInTheDocument();
      expect(
        within(summaryRegion).queryByText(/Fourth sentence should be truncated/)
      ).not.toBeInTheDocument();

      const prLink = within(summaryRegion).getByRole('link', { name: /Draft PR #326 · Draft/ });
      expect(prLink).toHaveAttribute('href', 'https://github.com/octocat/code-agent/pull/326');

      expect(within(summaryRegion).getByText('4 files changed')).toBeInTheDocument();
      expect(within(summaryRegion).getByText('a.ts')).toBeInTheDocument();
      expect(within(summaryRegion).getByText('+1 more')).toBeInTheDocument();

      expect(within(summaryRegion).getByText('42 unit tests passed.')).toBeInTheDocument();
      expect(
        within(summaryRegion).getByText('Independent review found no regressions.')
      ).toBeInTheDocument();

      // Primary actions for terminal task
      expect(within(summaryRegion).getByRole('button', { name: /Replay Task/ })).toBeInTheDocument();
      const overrideBtn = within(summaryRegion).getByRole('button', {
        name: /Replay with Overrides/,
      });
      fireEvent.click(overrideBtn);
      expect(screen.getByRole('dialog', { name: 'Replay With Overrides' })).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Close replay override modal' }));

      // Full truncated summary preserved inside Debug / Internals
      expandDebugInternals();
      expect(screen.getByText('Full Outcome Details')).toBeInTheDocument();
      expect(screen.getByText(/Fourth sentence should be truncated/)).toBeInTheDocument();
    });

    it('renders failed task last_error and review findings while hiding stale approval actions', () => {
      const task = buildTask({
        status: TaskStatus.FAILED,
        last_error: 'Build failed on TypeScript check.',
        approval_status: 'pending',
        approval_type: 'permission_escalation',
        approval_reason: 'Needs permission to modify CI workflow',
        created_at: '2026-04-28T00:00:00.000Z',
        updated_at: '2026-04-28T01:05:00.000Z',
        latest_run: buildLatestRun({
          started_at: undefined as unknown as string,
          finished_at: null,
          summary: 'Worker exited with error.',
          verifier_outcome: {
            status: 'failed',
            items: [
              {
                id: 'v-det',
                label: 'deterministic_commands',
                status: 'failed',
                message: 'tsc exited with code 2.',
              },
            ],
          },
          artifacts: [
            {
              artifact_id: 'rev-2',
              artifact_type: 'independent_review_result',
              name: 'independent_review_result',
              uri: 'inline://independent_review_result',
              artifact_metadata: {
                independent_review_result: {
                  outcome: 'findings',
                  summary: 'Null dereference in handler.',
                  findings: [{ severity: 'high', title: 'Null check missing' }],
                },
              },
            },
          ],
        }),
      });

      const { rerender } = render(
        <TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />
      );

      const summaryRegion = screen.getByRole('region', { name: 'Decision Summary' });
      expect(within(summaryRegion).getAllByText('Failed')).toHaveLength(2);
      expect(within(summaryRegion).getByText('1h 5m')).toBeInTheDocument();
      expect(within(summaryRegion).getByText('Build failed on TypeScript check.')).toBeInTheDocument();
      expect(within(summaryRegion).getByText('tsc exited with code 2.')).toBeInTheDocument();
      expect(within(summaryRegion).getByText('1 Finding')).toBeInTheDocument();
      expect(within(summaryRegion).getByText('Null dereference in handler.')).toBeInTheDocument();
      expect(within(summaryRegion).queryByText('Approve')).toBeNull();
      expect(within(summaryRegion).queryByText('Reject')).toBeNull();

      rerender(
        <TaskDetailPanel
          task={{ ...task, status: TaskStatus.IN_PROGRESS }}
          loading={false}
          error={null}
          onClose={vi.fn()}
        />
      );
      const activeSummaryRegion = screen.getByRole('region', { name: 'Decision Summary' });
      expect(within(activeSummaryRegion).getByText('Approve')).toBeInTheDocument();
      expect(within(activeSummaryRegion).getByText('Reject')).toBeInTheDocument();
    });

    it('keeps Debug / Internals collapsed by default with item counts and hides raw internals until expanded', () => {
      const task = buildTask({
        status: TaskStatus.PENDING,
        task_spec: null,
        timeline: [
          {
            id: 't1',
            event_type: 'task_created',
            sequence_number: 1,
            attempt_number: 0,
            message: 'Created',
            payload: { raw_key: 'raw_val' },
            created_at: '2026-04-28T00:00:00.000Z',
          },
        ],
        latest_run: buildLatestRun({
          started_at: '2026-04-28T00:00:00.000Z',
          finished_at: null,
          commands_run: [{ id: 'c1', command: 'npm test', exit_code: 0 }],
          artifacts: [
            {
              artifact_id: 'a1',
              artifact_type: 'context_envelope',
              name: 'context_envelope',
              uri: 'envelope://1',
              artifact_metadata: {
                schema_version: 1,
                objective: 'Hidden until expanded',
                logical_attempt: 1,
              },
            },
          ],
        }),
      });

      render(<TaskDetailPanel task={task} loading={false} error={null} onClose={vi.fn()} />);

      const toggle = screen.getByRole('button', { name: /Debug \/ Internals/i });
      expect(toggle).toHaveAttribute('aria-expanded', 'false');
      expect(toggle).toHaveTextContent('1 events · 1 cmds · 1 artifacts · 0 memory');

      expect(screen.queryByText('Memory Trace')).not.toBeInTheDocument();
      expect(screen.queryByText('Timeline')).not.toBeInTheDocument();
      expect(screen.queryByText('Commands & Logs')).not.toBeInTheDocument();
      expect(screen.queryByText('Trace Observability')).not.toBeInTheDocument();
      expect(screen.queryByText('Dispatch Context Envelopes')).not.toBeInTheDocument();
      expect(screen.queryByText('Artifacts')).not.toBeInTheDocument();

      fireEvent.click(toggle);
      expect(toggle).toHaveAttribute('aria-expanded', 'true');

      expect(screen.getByText('Memory Trace')).toBeInTheDocument();
      expect(screen.getByText('Timeline')).toBeInTheDocument();
      expect(screen.getByText('Commands & Logs')).toBeInTheDocument();
      expect(screen.getByText('Trace Observability')).toBeInTheDocument();
      expect(screen.getByText('Dispatch Context Envelopes')).toBeInTheDocument();
      expect(screen.getByText('Artifacts')).toBeInTheDocument();
    });

    it('covers status outcome fallbacks, character truncation, warning review findings, and replay error handling', async () => {
      vi.mocked(api.replayTask).mockRejectedValueOnce(new Error('Replay rejected by server'));

      const longSingleSentence = `${'word '.repeat(65)}end.`;
      const completedTask = buildTask({
        status: TaskStatus.COMPLETED,
        task_spec: null,
        latest_run: buildLatestRun({
          started_at: '2026-04-28T00:00:00.000Z',
          finished_at: '2026-04-28T00:00:00.450Z',
          summary: longSingleSentence,
          files_changed_count: 1,
          files_changed: ['single.ts'],
          verifier_outcome: {
            status: 'warning',
            summary: 'One skipped test.',
            items: [],
          },
          delivery_metadata: {
            pr_url: 'https://github.com/octocat/code-agent/pull/999',
          },
          artifacts: [
            {
              artifact_id: 'rev-warn',
              artifact_type: 'independent_review_result',
              name: 'independent_review_result',
              uri: 'inline://independent_review_result',
              artifact_metadata: {
                independent_review_result: {
                  outcome: 'findings',
                  summary: 'Minor naming suggestion.',
                  findings: [{ severity: 'low', title: 'Rename variable' }],
                },
              },
            },
          ],
        }),
      });

      const { rerender } = render(
        <TaskDetailPanel task={completedTask} loading={false} error={null} onClose={vi.fn()} />
      );

      const summaryRegion = screen.getByRole('region', { name: 'Decision Summary' });
      expect(within(summaryRegion).getByText('0.45s')).toBeInTheDocument();
      expect(within(summaryRegion).getByText('1 file changed')).toBeInTheDocument();
      expect(within(summaryRegion).getByText('One skipped test.')).toBeInTheDocument();
      expect(within(summaryRegion).getByText('Minor naming suggestion.')).toBeInTheDocument();
      expect(within(summaryRegion).getByRole('link', { name: /Open Pull Request/ })).toBeInTheDocument();
      expect(within(summaryRegion).getByText(/…$/)).toBeInTheDocument();

      fireEvent.click(within(summaryRegion).getByRole('button', { name: /Replay Task/ }));
      expect(await screen.findByText('Replay rejected by server')).toBeInTheDocument();

      // Status fallback summaries when no summary/error/goal is present
      const statuses = [
        { status: TaskStatus.IN_PROGRESS, expected: 'Execution is currently in progress.' },
        { status: TaskStatus.PENDING, expected: 'Task is queued and waiting to start.' },
        { status: TaskStatus.COMPLETED, expected: 'Task completed without a detailed summary.' },
        { status: TaskStatus.CANCELLED, expected: 'Task was cancelled.' },
        { status: TaskStatus.FAILED, expected: 'Task failed without an error summary.' },
      ];
      for (const { status, expected } of statuses) {
        rerender(
          <TaskDetailPanel
            task={buildTask({ status, task_spec: null, latest_run: null })}
            loading={false}
            error={null}
            onClose={vi.fn()}
          />
        );
        expect(screen.getByText(expected)).toBeInTheDocument();
      }
    });

    it('renders concise stripped summary title with collapsed full-prompt toggle that resets across tasks', () => {
      const multilinePrompt = [
        '# Fix `auth` regression',
        '- Verify `session.ts` middleware behavior across edge cases and refresh token rotation',
        '```ts',
        'const ok = validateSession(token);',
        '```',
      ].join('\n');

      const taskOne = buildTask({
        task_id: 'task-long-1',
        task_text: multilinePrompt,
      });
      const taskTwo = buildTask({
        task_id: 'task-long-2',
        task_text: 'Line 1 second task\nLine 2 second task',
      });

      const { container, rerender } = render(
        <TaskDetailPanel task={taskOne} loading={false} error={null} onClose={vi.fn()} />
      );

      const titleHeading = container.querySelector('.decision-summary-title');
      expect(titleHeading).toHaveTextContent(
        'Fix auth regression Verify session.ts middleware behavior across edge cases and refresh token rotation const ok =…'
      );
      expect(container.querySelector('.decision-full-prompt')).toBeNull();

      const toggleBtn = screen.getByRole('button', { name: /Show full prompt/i });
      expect(toggleBtn).toHaveAttribute('aria-expanded', 'false');
      fireEvent.click(toggleBtn);

      expect(toggleBtn).toHaveAttribute('aria-expanded', 'true');
      expect(screen.getByRole('button', { name: /Hide full prompt/i })).toBeInTheDocument();
      const fullPromptPre = container.querySelector('.decision-full-prompt');
      expect(fullPromptPre).toBeInTheDocument();
      expect(fullPromptPre?.textContent).toBe(multilinePrompt);

      // Switching to another task resets showFullPrompt to collapsed
      rerender(
        <TaskDetailPanel task={taskTwo} loading={false} error={null} onClose={vi.fn()} />
      );
      expect(container.querySelector('.decision-full-prompt')).toBeNull();
      expect(screen.getByRole('button', { name: /Show full prompt/i })).toHaveAttribute(
        'aria-expanded',
        'false'
      );

      // Short single-line prompts do not render the toggle
      rerender(
        <TaskDetailPanel
          task={buildTask({ task_id: 'task-short', task_text: 'Fix `foo` bug' })}
          loading={false}
          error={null}
          onClose={vi.fn()}
        />
      );
      expect(container.querySelector('.decision-summary-title')).toHaveTextContent('Fix foo bug');
      expect(screen.queryByRole('button', { name: /Show full prompt/i })).toBeNull();
    });
  });
});
