# Runbook

## Deploy an approved SeenemAll release to Windows Docker Desktop

This opt-in handoff targets the `seenemall-local-release` Compose project
served at `http://127.0.0.1:13000`. The site must already be running with
digest-pinned API and frontend images, their Compose health checks, and the
SeenemAll database schema installed.

1. On the Windows host, create a dedicated inbox outside the site and the
   repository checkouts. Bind only that inbox into the trusted Code Agent API
   container. Set `CODE_AGENT_SEENEMALL_RELEASE_QUEUE` to the mounted path on
   the API. Task executors and bridge tokens have no deployment route access.
2. Set up Windows Python 3.12, Docker Desktop's `desktop-linux` context, and a
   logged-in `gh.exe` with access to download SeenemAll Actions artifacts. Run
   `scripts/run_seenemall_release_queue.py` from a trusted host checkout or an
   installed copy. Use a scheduled task under the Docker Desktop user's account
   if continuous polling is desired. Pass absolute paths to the native tools
   when scheduling. Set `--minimum-run` to the Actions run that deployed the
   site's initial images.
3. Open **Deployments** on the Code Agent dashboard. **Start release in GitHub**
   opens the SeenemAll Release workflow. Run it on `master`, then review the
   candidate commit and both digests and approve `seenemall-production` in
   GitHub. Start a new dispatch if the workflow needs another attempt.
4. Return to **Deployments**. Refresh releases if needed, then choose **Deploy
   locally** when your release is ready. The dashboard tracks the host runner's
   result. It uses the configured SeenemAll GitHub App to read release status.

### Merge & Deploy from the Operator Inbox

Install the dashboard release workflow on SeenemAll `master`, update the
Windows runner, and deploy the matching Code Agent API and dashboard. The
runner advertises support through `.dashboard-deploy-v1` in its existing
inbox. The App installation needs Contents write and Pull requests and Actions
read on SeenemAll.

Approve the current SeenemAll PR revision in GitHub. When its checks are green,
choose **Merge & Deploy** on the PR card in the Operator Inbox. The dashboard
records the reviewed head and requests the merge through the GitHub App. The
release workflow waits for CI and E2E at the merged commit. The Windows runner
matches the build to the dashboard request, then applies the pinned images and
checks the site. Follow the result in **Deployments**. The manual release link
still uses GitHub environment approval.

For scripting, submit the run ID to the operator API using the normal API
shared secret from the operator's environment.

```powershell
$headers = @{ 'X-Webhook-Token' = $env:CODE_AGENT_API_SHARED_SECRET }
$endpoint = 'http://127.0.0.1:8000/system/deployments/seenemall'
$body = @{ run_id = $runId } | ConvertTo-Json
Invoke-RestMethod $endpoint -Method Post -Headers $headers -ContentType 'application/json' -Body $body
Invoke-RestMethod "$endpoint/$runId" -Headers $headers
```

For a manual host poll, use the same inbox path and initial run ID as the
scheduled task. The site directory contains the existing `compose.yml` and
`.env` used by the operator.

```powershell
python scripts/run_seenemall_release_queue.py --site-dir $siteDir --queue-dir $inboxDir --minimum-run $initialRunId
```

The host verifies GitHub approval and the commit-bound release artifact. It
updates only `api` and `frontend`, checks both image digests, then checks the
homepage and the recommendation proxy. Releases requiring a database migration
need a separate operator rollout first. The current pins live in
`release-images.json`. Include it after the base Compose file during manual
restarts or updates so they use the deployed pins.

`already_current` means the site was healthy at the approved digests and no
recreation was needed. A failed or interrupted rollout restores the active
digest pins. If rollback fails, the next poll retries recovery before any other
request. See `release-runner.log` in the site directory. Repeated submissions of
the same run return its recorded status. For a transient pre-rollout failure,
the host operator can requeue it by removing its `<run_id>.failed` file from the
inbox after resolving the failure.

## Task completion and delivery acceptance

A worker's `success` is execution evidence, not task acceptance. A task requesting
a branch or draft PR completes only after required verification passes and the
broker records matching delivery metadata and a current-attempt
`delivery_completed` event. A worker-supplied PR URL alone is insufficient.
Missing delivery produces `incomplete_delivery` and preserves files, commands,
and artifacts for inspection. Required verifier unavailability produces
`infra_verifier_unavailable`; unrelated advisory warnings remain non-blocking.
Read-only tasks still have to pass their explicitly required verification commands.

Read-only native execution compares source contents and entry metadata immediately
before and after each invocation. Inherited coding-worker edits remain visible in
task diff artifacts but are not attributed to the verifier. Real invocation changes
and unavailable snapshots block verification. Existing runtime exclusions apply;
read-only filesystem mounts and broker Git isolation remain in force.

Environment setup failures retain the identity of an already provisioned workspace
for diagnosis, but block worker dispatch. In particular, a missing required lockfile
does not authorize a non-reproducible installation. Use an explicitly approved
setup command or the existing non-reproducible-install policy when appropriate,
then replay the task. No host-side repository execution is introduced.

Read-only scouts skip automatic dependency setup. An explicit setup command
from a repository profile follows the existing setup policy.

For a GitHub repository that uses pip requirements files in CI, add its
`owner/repo` to `CODE_AGENT_PIP_REQUIREMENTS_REPOS` in the trusted API and worker
configuration. Automatic setup uses `requirements-dev.txt` when present or
`requirements.txt` otherwise, in the task workspace's `.venv`. Pip uses
temporary storage under `.venv` for large wheels. Existing lockfiles and
explicit repository setup commands take precedence. The opt-in
accepts pip's resolution of transitive dependencies for the named repositories.
With the option unset, the default lockfile requirement applies.

Managed Codex scouts write their final response to a dedicated file in the run's
artifact directory. The checkout stays mounted read-only, and the task can
write that response file without write access to the artifact directory.

## Managed Codex workflow planner

The managed Compose profile uses `gpt-6.2-sol` at `medium` effort to prepare the
task brief, recommend a route, and decide whether the work should run as one
task, be split, or wait for clarification. Set `CODE_AGENT_CODEX_PLANNER_MODEL`
and `CODE_AGENT_CODEX_PLANNER_REASONING_EFFORT` to override those settings. Task
execution, verification, and review resolve models from their own settings.

Code Agent uses a single-run fallback when the task can proceed without a valid
execution plan. Explicit worker and profile overrides use deterministic routing.

## Managed Codex token usage

The managed Codex worker records a `codex_usage` JSON log entry for each CLI
process result, including scouts, verification, review, and internal retries.
Search the worker logs for `codex_usage` and the task ID. The execution worker's
attempts also appear in the task run's `budget_usage.native_agent.usage_attempts`.
Verification and review attempts use the same task ID in the worker logs.

The record includes input, cached input, output, and the cached share of input
when Codex reports those counters. If a failed, interrupted, or older CLI run
provides no usage event, the entry marks usage as unavailable. The Standard
credit estimate uses the published reference rates for Luna 6, Terra 6.1, Sol
6.1, and Sol 6.2. It is an estimate at Standard speed and does not represent the
subscription allowance or the amount actually charged. See the [Codex credit
rates](https://learn.chatgpt.com/docs/pricing#token-rates).

This works with `CODE_AGENT_NATIVE_EVENT_CAPTURE_ENABLED=0`. Enabling that flag
is only needed when investigating the full native event stream.

## Provider pre-dispatch diagnostics

Before a worker is launched, the orchestrator evaluates the selected concrete
worker's credential contract and runtime prerequisites. Container-backed
workers must have a responsive Docker daemon and an available executor image;
an unready prerequisite blocks launch and persists a diagnostic artifact with
the task attempt. OpenRouter uses its configured HTTP API client and does not
require a provider CLI binary.

The CLI-binary check is intentionally scoped to what the host can verify. For
container execution it records the configured executable as **unverified**
inside the image and remains non-blocking; it does not guarantee that a binary
will be present in the image. Host-native execution checks the executable on
the host `PATH`. The diagnostics CLI loads the configured worker adapters and
container settings directly from environment variables, so it can report a
genuinely ready provider without booting the database-backed task service. Use
it for an operator-visible snapshot:

```bash
.venv/bin/python scripts/check_provider_diagnostics.py \
  --providers codex,antigravity,openrouter \
  --required codex,openrouter
```

The API snapshot remains a limited host-level probe when the API process does
not have access to the configured task-service workers; in that case it fails
required-provider checks closed rather than declaring readiness.

If a task is rejected before dispatch, inspect its persisted
`pre-dispatch-diagnostics.json` artifact and apply the reported remediation
before replaying the task.

Temporal histories use the `task-delivery-acceptance-v1` patch marker to adopt the
delivery activity's terminal outcome. Older histories retain their recorded
workflow-return behavior for replay compatibility; persisted task acceptance uses
the corrected boundary. Roll back by redeploying the preceding reviewed revision;
no database migration is required. Do not remove the patch marker while retained
histories still require it.

## Purpose

This runbook describes how to boot, operate, debug, and recover the current `code-agent` runtime.

## 1) Worker CLI Auth Bootstrap

Worker containers rely on login-based host auth directories that are mounted into the worker runtime. Note that Antigravity (`agy`) auth uses operating-system secure keyrings (Keychain, DBus Secret Service, etc.), so the auth directory mount (`CODE_AGENT_ANTIGRAVITY_AUTH_DIR`) does not simply copy a plain text token file.

Expected mounts:

- `${CODE_AGENT_CODEX_AUTH_DIR}` -> `/root/.codex` (required)
- `${CODE_AGENT_ANTIGRAVITY_AUTH_DIR}` -> `/root/.gemini` (optional unless Antigravity worker is used)

Preflight and native execution share the same auth-directory resolution. Codex
checks `CODE_AGENT_CODEX_AUTH_DIR`, then `CODEX_HOME`, then the user and
container home defaults; OAuth uses the first directory containing `auth.json`.
Antigravity checks `CODE_AGENT_ANTIGRAVITY_AUTH_DIR`, `GEMINI_HOME`,
`CODE_AGENT_GEMINI_AUTH_DIR`, then the user and container home defaults; it
uses the first directory containing the Antigravity OAuth token. If an earlier
directory is configured but lacks the required credential, a later valid
fallback is used by both preflight and execution.

Bootstrap on host (ensure CLIs are installed and in PATH):

```bash
codex login
GEMINI_HOME="$CODE_AGENT_ANTIGRAVITY_AUTH_DIR" agy
```

Antigravity authentication must be enrolled through the trusted, operator-run
container rather than the worker or a task executor. It has a private network
with the HTTPS proxy as its only egress path, mounts no workspace or Docker
socket, and grants write access only to the configured provider-auth directory:

```bash
CODE_AGENT_ANTIGRAVITY_AUTH_DIR="/absolute/provider-auth-path" \
  scripts/bootstrap_antigravity_auth.sh

# Runs a fixed prompt in the same trusted enrollment container. It does not
# mount a task workspace or Docker socket.
CODE_AGENT_ANTIGRAVITY_AUTH_DIR="/absolute/provider-auth-path" \
  scripts/bootstrap_antigravity_auth.sh --check

```

Complete the browser or printed-URL OAuth flow and exit the CLI. The worker
mount remains read-only; every task executor receives a staged copy which is
deleted after artifact collection.

Fallback bootstrap via container is supported for Codex only:

```bash
docker compose run --rm --no-deps worker codex login
```

## 2) Process Model

The system runs as split runtimes:

- API process (`CODE_AGENT_RUN_API=1`, `CODE_AGENT_RUN_WORKER=0`)
- Worker process (`CODE_AGENT_RUN_API=0`, `CODE_AGENT_RUN_WORKER=1`)

Both can share the same DB/task service configuration while performing different responsibilities.

Typical local production-like startup:

```bash
cp .env.example .env
scripts/up.sh
```

## 2.1) Codex and Antigravity Runtime Mode Deprecation

Codex and Antigravity native execution workers are now native-only.

### Native-agent isolation boundary

Native provider commands are never executed as subprocesses in the long-lived
Temporal worker. Each run uses a one-shot Docker container with a read-only
root filesystem, dropped capabilities, `no-new-privileges`, PID/CPU/memory
limits, private IPC, bounded tmpfs, and only task workspace/artifact/provider
scratch mounts. Provider auth is staged into task scratch and deleted after
artifact collection. The executor has no Docker socket, database, Temporal,
API, or ambient provider credentials. Egress is HTTPS CONNECT through a
task-private proxy; private, loopback, metadata, control-plane, and
DNS-rebinding destinations are rejected. On timeout or cancellation the worker
removes the executor, proxy, and private network while retaining partial
artifacts and the redacted isolation manifest. Roll back by reverting and
redeploying this change; never re-enable host CLI execution. M28 live evidence
remains paused while this prerequisite is under verification.

- `CODE_AGENT_CODEX_RUNTIME_MODE`, `CODE_AGENT_GEMINI_RUNTIME_MODE`, and legacy tool-loop configurations (e.g., `CODE_AGENT_CODEX_TOOL_LOOP_LEGACY_ENABLED`, `CODE_AGENT_GEMINI_TOOL_LOOP_LEGACY_ENABLED`) are deprecated, ignored by the factory, and no longer create operation-selector profiles like `codex-tool-loop-executor` or `gemini-tool-loop-executor`.
- `/metrics` still exposes `runtime_mode_usage` and `legacy_tool_loop_usage` for historical migration tracking.

## 2.2) Reflection Proposal Scoring Controls

- Configured planner workers revise reflection improvement proposal scoring fields and attach model rationale.
- Deterministic scoring remains the fallback when model scoring is unavailable, invalid,
  or timed out. Proposal metadata records the scoring mode, provider, rationale, and fallback reason.

## 3) Temporal Execution Behavior

Temporal is the only task execution runtime. Every submission persists
`orchestration_runtime=temporal` and a transactional start command. The worker
process starts Temporal workflows and activities; it cannot select or fall back
to Postgres task polling.

Set `TEMPORAL_ONLY_CUTOVER_AT` to the accepted cutover timestamp. Historical
legacy/unknown rows remain visible in runtime-drain metrics. If Temporal is
unavailable, new submissions return HTTP 503 while inspection and interaction
endpoints remain available.

Execution lifecycle:

1. API persists a pending task and durable Temporal start command atomically.
2. The worker-owned dispatcher idempotently starts `TaskExecutionWorkflow`.
3. Temporal coordinates approvals, clarification, permission escalation,
   retries, cancellation, and activity recovery.
4. Activities persist worker runs, task projections, timelines, and artifacts.
5. Terminal delivery reconciles the Temporal result with Postgres product state.

Current lifecycle boundaries:

- The TaskSpec and routing planner also chooses a single run, a dependency plan,
  or a clarification question. A timeout or invalid plan sends a scoped task
  through one run and preserves any required clarification or approval. Check
  `execution_planning` in the `task_spec_and_route_generated` timeline event
  for the decision and fallback reason. An explicit worker or profile override
  uses the deterministic path.
- sequential decomposed tasks are supported
- bounded two-node read-only fan-out is disabled by default and requires
  `CODE_AGENT_DECOMPOSED_FANOUT_ENABLED=true`
- Put required check commands in `verification_commands`. The verifier receives
  the recorded command list and shell exit status. The worker image includes
  Ruff. An explicit `npm --prefix dashboard run test:run` check prepares the
  locked dashboard dependencies during setup. For paired Codex trials,
  `independent_verifier_codex_model`, `independent_verifier_codex_reasoning_effort`, and
  `independent_review_codex_reasoning_effort` hold the verifier model and quality-stage
  efforts steady.
  The independent review artifact records its effective model and elapsed time.
- verifier and independent-review repair requests run through a bounded
  retained-workspace completion loop using the selected worker and normal
  permission-escalation path
- repair acceptance repeats verification and independent review; unavailable,
  rejected, ineligible, or exhausted repair ends as `incomplete_delivery` with
  `next_action_hint=await_manual_follow_up`
- deep-scout repo-to-research phase chaining is deferred

Completion-loop rollback boundary:

- workflow histories created before M25.4 replay through the patch-false
  single-pass sequence
- histories that record `m25-4-temporal-completion-loop` require the patch-aware
  workflow code until they close
- a raw code revert is safe only before any patched history exists; afterward,
  deploy a replay-compatible rollback that retains both patch branches

`CODE_AGENT_QUEUE_MAX_ATTEMPTS` remains temporarily as the product-level
logical-attempt policy name. Poll interval, task lease, worker ID/capacity, and
checkpoint settings have been removed.

## 3.1) Tracing and Observability (Phoenix OSS)

`code-agent` can emit OpenTelemetry/OpenInference traces for Temporal activities
and orchestration domain callables.

Manual operations:

- [Tracing skill](../.agents/skills/tracing/SKILL.md)

Enable tracing env vars:

- `CODE_AGENT_ENABLE_TRACING=1`
- `CODE_AGENT_TRACING_PROJECT=<project-name>`
- `CODE_AGENT_TRACING_OTLP_ENDPOINT=http://phoenix:6006/v1/traces`

Run local/self-hosted Phoenix:

```bash
docker compose --profile observability up -d phoenix
```

Note:

- `scripts/up.sh` starts `phoenix` automatically when `CODE_AGENT_ENABLE_TRACING=1`.
- Use the command above when the stack is already up and you only need to add observability.

Phoenix UI and OTLP endpoints:

- UI: `http://localhost:6006`
- OTLP HTTP collector: `http://localhost:6006/v1/traces`
- OTLP gRPC collector: `localhost:4317`

## 4) Approval Flow

Manual approval checkpoints are persisted in task constraints and surfaced through:

- `POST /tasks/{task_id}/approval` with `{ "approved": true|false }`

Behavior:

- `approved=true`: the decision is persisted and a Temporal resume signal is queued
- `approved=false`: task becomes terminal `failed`

## 5) Operator Endpoints

Current Operator UI:

- **Dashboard**: `http://localhost:3000` (started automatically with `scripts/up.sh`)

Core API endpoints:

- `POST /tasks` submit work
- `GET /tasks/{task_id}` inspect status and latest run
- `POST /tasks/{task_id}/approval` apply manual approval decision
- `POST /tasks/{task_id}/cancel` cancel a running or pending task
- `POST /tasks/{task_id}/interactions/{interaction_id}/response` resume after clarifying/fixing interaction
- `POST /tasks/{task_id}/replay` replay terminal task with optional overrides
- `GET /health`, `GET /ready`, `GET /metrics`

`/health` is process liveness and remains HTTP 200 while the API can answer.
`/ready` is public execution readiness and returns HTTP 503 when Postgres,
Temporal, the worker-owned dispatcher, fresh worker capacity, or deliverable
outbox progress is unavailable. Its response contains stable reason codes and
safe timestamps, not raw connection errors. Postgres and Temporal probes each
use a two-second operation budget. New submissions retain their own
Temporal availability check and return 503 when Temporal is unavailable;
durable reads and interaction responses remain available.

### Worker Reliability and Cost

The Metrics page displays 30-day and 90-day live results, separate billed USD and
estimated-credit totals, and matched-pair benchmark decisions. A failed refresh
records its own status and leaves the latest successful snapshot available.
Reliability proposals in the Review Queue pin the evidence reviewed by the worker.
Accepting one records an operator decision in that proposal.

Migration `20261218_0058` adds the four reliability tables. The Temporal worker
installs `worker-reliability:daily-refresh` paused, with a daily run at 06:00
Asia/Jerusalem. Use **Refresh reliability** for a single run while the schedule
is paused. For recurring runs, unpause the schedule in Temporal. Existing pause
state is retained across worker restarts.

For benchmark execution, prepare a dedicated loopback stack, database, and
fixture repository using the isolation conventions in the
[M29 mutation evaluation contract](../evaluation/m29_feature_mutation_contract.md).
Use an allowlisted repo key for the fixture, disable independent in-workflow
verification, and configure each arm to use its native read-only execution
profile. The frozen JSON manifest uses the
[`InvestigationManifest` schema](../evaluation/read_only_investigation_contract.py).
It pins a cloneable fixture tag or branch and its commit, prompts, cited files and symbols, root-cause assertions,
worker profiles, evaluator identity, and the SHA-256 of `RUBRIC_SYSTEM_PROMPT`.
Prepare the entire case order before running the pilot so later batches can
reuse the same cohort. The runner sends anonymous answers and the frozen
assertions to the pinned neutral evaluator.

Set `WORKER_RELIABILITY_DISPOSABLE_DB_URL`,
`WORKER_RELIABILITY_DISPOSABLE_API_TOKEN`, and `OPENROUTER_API_KEY` for the
disposable run. The example below runs the first 20 pairs from the frozen manifest.

```bash
.venv/bin/python -m scripts.e2e.run_worker_reliability_benchmark run \
  --manifest investigation-suite.json --fixture /path/to/disposable/fixture \
  --workspace-root /path/to/disposable/workspaces \
  --api-url http://127.0.0.1:18000 --ack-disposable-stack \
  --start 0 --stop 20 --output pilot-publication.json
```

Inspect the sanitized publication and verify its displayed SHA-256. Set
`WORKER_RELIABILITY_PUBLISH_DB_URL` explicitly for the import destination.
Import the pilot and subsequent contiguous ranges in order.

```bash
.venv/bin/python -m scripts.e2e.run_worker_reliability_benchmark import \
  --publication pilot-publication.json --sha256 "$PUBLICATION_SHA256"
```

Set `CODE_AGENT_WORKER_RELIABILITY_PROMPT_DIGEST` and
`CODE_AGENT_WORKER_RELIABILITY_ACCEPTANCE_DIGEST` on the refresh worker to the
digests emitted by the runner. Model settings must also match the benchmark
cohort. A change to the frozen prompt set, rubric, model settings, or thresholds
produces a new comparison version. The snapshot API can still retrieve the prior cohort.

Review handoff defaults to disabled. To enable it after verification, set
`CODE_AGENT_WORKER_RELIABILITY_REVIEW_ENABLED=true`,
`CODE_AGENT_WORKER_RELIABILITY_REVIEW_PROFILE` to a configured read-only profile,
and `CODE_AGENT_WORKER_RELIABILITY_REVIEW_REPO_KEY` to its allowlisted repository.
Pause the schedule and disable handoff to stop new scheduled reviews.

### Execution health metrics

Authenticated `/metrics` includes an `execution_health` object with command
outbox counts and age, worker/dispatcher freshness, stuck interaction waits,
and Temporal/Postgres terminal reconciliation. Dead letters, stuck waits, and
per-task divergence are degraded operator signals but do not make the entire
API non-ready.

### Telegram readiness alerts

Alerts are opt-in on the API service. Configure both the existing
`CODE_AGENT_TELEGRAM_BOT_TOKEN` and numeric
`CODE_AGENT_READINESS_ALERT_TELEGRAM_CHAT_ID`; unset the chat ID and restart the
API to disable new alert monitoring. The monitor samples `/ready` policy every
30 seconds in the API process. It persists only stable readiness reason codes
and transition metadata, and sends a fixed safe action without task text, secret
values, or artifact paths.

Workers independently sample configured default provider prerequisites at startup
and every 30 seconds. A provider needs both a concrete adapter and an enabled
execution-capable profile; planning-only and review-only profiles do not qualify.
The monitor creates per-worker, provider and capability
incidents from observations at most 90 seconds old. Only a newer conclusive
healthy observation can recover an incident; missing, unknown, stale or
disabled observations leave it open. The worker UUID distinguishes incidents
without exposing its host name. Credential checks establish local presence or
structure, not remote validity; container binaries are not verified. Only the
latest observations are retained, so an incident that begins and resolves
between API polls may be missed. On activation, current degradations are
reported without replaying resolved observations. Previously queued deliveries
continue under the normal retry rules.

For binary rollback, unset the alert chat ID and restart the API before
reverting, so older readiness code cannot interpret provider incident keys.

The monitor also evaluates the complete set of tasks with pending interactions
older than the existing 24-hour threshold. It sends one `interaction_wait_stuck`
degraded transition per task and sends recovery only after a successful
complete-set observation confirms that no pending interaction for that task
remains past the threshold. Multiple pending interactions on one task produce
one transition. Task alerts share the existing chat destination, bounded retry
policy, delivery ordering, and 20-message cycle limit. Messages contain the
stable reason, task ID, transition, and fixed safe action; they omit task text
and private paths. A failed observation leaves the last persisted task state
unchanged.

The same monitor observes the complete set of tasks with at least one
undelivered, non-dead-lettered, non-superseded command that is eligible for
delivery and more than 60 seconds old. It sends one `outbox_command_stale`
transition per task, regardless of the number of qualifying commands. A newer
successful complete-set observation with no qualifying command records
recovery. Failed observations and observations older than the stored watermark
leave task state unchanged. The alert instructs the operator to inspect the
Temporal command outbox and worker dispatcher.

The monitor also sends task-specific `terminal_reconciliation_divergent`
alerts after the existing 60-second grace period. It compares complete
PostgreSQL projections with Temporal workflow status, including running workflows
without a matching projection. Before alerting, it refreshes PostgreSQL to avoid
races with completion or start acknowledgement; recent unconfirmed starts and
active dispatch claims are deferred. A newer successful observation of both
stores must confirm recovery. Failed observations leave alert state unchanged.
Inspect the task and its Temporal workflow before using existing operator
controls; the monitor does not alter task or workflow state.

Inspect authenticated `GET /alerts/readiness` for the current stored reason
states and `GET /alerts/readiness/deliveries` for delivery attempts. A
`pending` record retries up to eight attempts with a five-second initial delay
that doubles to a 15-minute cap; `failed` means automatic retries are exhausted.
Use `last_failure_code` and `last_http_status` to diagnose the delivery boundary.
Later transitions for the same reason wait for earlier deliveries to succeed or
exhaust retries. An exhausted earlier delivery remains marked `failed` and does
not block newer transitions. The monitor claims one message immediately before
sending and processes at most 20 messages per cycle.
History is currently retained indefinitely. Telegram delivery is at least once,
so a crash after Telegram accepts a message and before Postgres records success
can create a duplicate. While Postgres is down, alert state cannot be stored or
delivered; an independent external monitor is required for immediate
Postgres-outage notification. The API buffers at most 100 distinct readiness
snapshots in memory until Postgres returns; an API restart during the outage
loses those observations. Alert delivery errors are isolated from task
reconciliation and task-state persistence. Buffered samples replay in
observation order in one transaction; failed replay batches remain buffered for
retry. If a newer healthy baseline arrives first, unreported stale degradations
are retained as ordered degraded/recovered pairs, including multiple distinct
outages; duplicate stale observations are ignored.
Task alert state and delivery records appear in these same authenticated
endpoints with `reason: interaction_wait_stuck`,
`reason: outbox_command_stale`, or
`reason: terminal_reconciliation_divergent` and a task-specific `task_id`.
To roll back this alert slice, unset the existing alert chat ID and restart the
API; readiness alerts also stop and task scheduling and execution continue.

### Acknowledging an active readiness incident

The dashboard's readiness alert panel offers **Acknowledge** for each active
degraded incident. The authenticated `POST /alerts/readiness/acknowledgments`
endpoint accepts `reason` and the displayed `transition_number`. Acknowledgment
records the operator and time; it does not change observed health or recover the
incident. The current single-operator authentication model records the actor as
`operator`.

Acknowledgment is idempotent for that degraded transition; repeating an
acknowledgment returns its original audit record. A first request for a recovered
incident or a different transition returns HTTP 409. Recovery remains an observed
transition, and a later degradation has its own transition number and starts
unacknowledged. Pending degraded retries for that incident are marked
`suppressed` on Telegram and webhook delivery records. Recovery notifications
and the delivery history remain available. A send claimed before the
acknowledgment may finish; acknowledgment cannot retract a request already in
flight.

To roll back the application, deploy the previous API and dashboard versions;
they ignore the additive acknowledgment table and suppressed delivery status,
while existing alert monitoring continues. Keep the additive migration applied
for a binary rollback. If a schema downgrade is required, first export the
`readiness_alert_acknowledgments` audit records; downgrading removes that table.

Useful commands:

```bash
curl -i http://127.0.0.1:8000/ready
curl -H "X-Webhook-Token: $CODE_AGENT_API_SHARED_SECRET" \
  http://127.0.0.1:8000/metrics
```

Safe recovery guidance:

| Reason or signal | Safe first action |
| --- | --- |
| `task_service_unconfigured` | Verify API task-service configuration, including `CODE_AGENT_ENABLE_TASK_SERVICE`, then restart the API after correcting its startup settings. |
| `postgres_unavailable` | Restore Postgres connectivity, then wait for `/ready` to recover without restarting the API. |
| `temporal_unavailable` | Restore Temporal and verify its cluster health; submissions remain disabled until the next successful probe. |
| `worker_unavailable` or `dispatcher_unavailable` | Inspect and restart the worker process; do not start worker execution directly on the host. |
| `dispatcher_backlog_stale` | Inspect worker logs and outbox error metrics, then restart the worker if dispatch is not progressing; do not delete outbox rows. |
| `command_retries_present` | Inspect retrying commands and worker logs; allow bounded retries to continue unless progress has stopped. |
| `command_dead_letters_present` | Inspect the affected task and command error, correct the non-retryable cause, and use supported replay/operator controls instead of editing rows. |
| `interaction_wait_stuck` | Answer, reject, or cancel the affected interaction through the dashboard or API. |
| `outbox_command_stale` | Inspect the Temporal command outbox and worker dispatcher; do not edit or delete outbox rows directly. |
| `terminal_state_divergence` | Compare the task timeline with Temporal workflow state, restore the worker if needed, and avoid direct terminal-state updates. |
| `terminal_reconciliation_unknown` | Restore Temporal visibility before treating the divergence count as zero. |

Ingress protection:

- `/tasks` and `/webhook` require shared-secret auth (`CODE_AGENT_API_SHARED_SECRET`)
- webhook operation workflow: [Webhooks skill](../.agents/skills/webhooks/SKILL.md)

## 6) Common Failure Debugging

## API will not start

Checks:

- verify `CODE_AGENT_RUN_API=1`
- verify DB env vars are present and reachable
- if task service is enabled, verify `CODE_AGENT_API_SHARED_SECRET` is set

Useful command:

```bash
curl http://127.0.0.1:8000/health
curl -i http://127.0.0.1:8000/ready
```

## Worker idle with queued tasks

Checks:

- verify worker process is running with `CODE_AGENT_RUN_WORKER=1`
- verify `CODE_AGENT_ENABLE_TASK_SERVICE=1`
- verify worker and API share the same database
- inspect the Temporal workflow and worker-container status
- inspect pending Temporal command outbox rows if the workflow never started
- inspect `/ready` and authenticated `/metrics` before opening raw logs

Useful command:

```bash
docker compose logs -f worker
```

## Sandbox/container execution failures

Checks:

- verify Docker socket mount exists in worker container
- verify `CODE_AGENT_SANDBOX_IMAGE` is available locally
- verify workspace root mount is valid (`CODE_AGENT_WORKSPACE_ROOT`)

Useful commands:

```bash
docker compose ps
docker images "${CODE_AGENT_SANDBOX_IMAGE:-code-agent-worker}"
```

## CLI auth failures inside worker

Checks:

- ensure auth dirs are mounted and non-empty
- repeat login commands and restart worker process

### Antigravity (`agy`) specific issues

**Default model**
Native Antigravity tasks default to `gemini-3.8-flash` with medium effort. The
currently available model slugs are documented in `.env.example`; model slugs
with an effort suffix can also be passed directly. To override the default,
first run `agy models` through the trusted enrollment container and set
`CODE_AGENT_ANTIGRAVITY_MODEL` to one of the returned IDs. Do not use
legacy `auto-*` values such as `auto-gemini-2.5`: they are routing aliases, not
valid explicit `agy --model` IDs, and are rejected during model resolution.

**`agy: command not found`**
Ensure that the Antigravity CLI is installed and its binary is available in the `PATH` environment variable of the context executing the command (host or Docker worker).

**Locked Keyrings or DBus Errors**
Antigravity stores auth tokens in OS keyrings. In a headless environment (like Linux Docker containers), you might see DBus errors or locked keyrings. Ensure a compatible Secret Service is running or fallback auth mechanisms are configured correctly per official Antigravity documentation.

**Permission-prompt timeouts**
Native print-mode runs use Antigravity's noninteractive permission flag because
its persisted `toolPermission` setting alone can soft-deny repository reads.
This flag is safe only within the Docker-native executor: the task workspace
mount and post-run read-only validation remain the enforcement points.

## Callback delivery rejections

Checks:

- callback URL must be public `http(s)`
- loopback/private/reserved/link-local targets are intentionally blocked by SSRF policy

## 7) Restart + Recovery Patterns

## Normal restart (non-destructive)

```bash
docker compose restart api worker
```

## Full local stack reset (without deleting Postgres volume)

```bash
docker compose down
docker compose up -d
```

## Worker or workflow recovery

- Normal container and pod termination sends `SIGTERM`; the worker cancels and
  awaits its Temporal loops, then closes outbound HTTP clients before exiting.
- restart the worker process first; Temporal resumes or retries recorded work
- inspect Temporal UI plus the task timeline and worker-run artifacts
- inspect pending Temporal command outbox rows if a workflow never started
- avoid direct DB mutation unless absolutely necessary

## Schema rollback after M25.3 Slice 4B

An Alembic downgrade recreates the retired lease columns but cannot reconstruct
their dropped values. Use the pre-4B database snapshot for a legacy-image
rollback:

1. stop API and worker services so the application database is quiescent
2. restore the pre-4B snapshot and verify Alembic revision `20260720_0046`
3. deploy `m25.3-legacy-lkg-20260727` API, worker, migrate, and dashboard images
   with their matching configuration
4. start services, verify readiness, and reconcile task/run row counts before
   accepting submissions

The exact image digests, snapshot checksum, rehearsal results, and full restore
procedure are recorded in the
[Temporal cutover archive](archive/temporal_cutover.md).

## Re-run work safely

Automatic Poetry setup creates the project's `.venv` and uses a temporary
Poetry configuration directory. For changes limited to Markdown under `docs/`,
independent review starts with the patch, changed paths, and recorded checks.
For Draft PR tasks, workers leave a tested patch for the delivery stage.
The delivery stage commits and pushes the patch and opens the Draft PR after
verification and independent review pass.

Set `CODE_AGENT_GITHUB_APP_REQUIRED_REPOS` in the API and worker to a
comma-separated list of `owner/repo` names to require a broker-issued GitHub App
token for those repositories. If minting fails, branch and draft PR delivery
stop with an App credential error, and CI polling and PR reconciliation skip
the request. Configure the matching App installation in both services first.

Use replay endpoint instead of manually cloning task rows:

- `POST /tasks/{task_id}/replay`

## 8) Safety Boundaries (Do Not Bypass)

- do not run task execution directly on host without sandbox boundaries
- do not disable task-ingress auth for shared environments
- do not bypass approval flow for destructive tasks
- do not relax callback SSRF guardrails for convenience
- do not alter secrets/auth/billing/sandbox policy without explicit approval

## 9) Local E2E Verification

For full pipeline testing (API -> Orchestrator -> Sandbox Worker -> DB), use the automated QA runbook. Ensure your `.env` has test credentials and the stack is running.

```bash
.venv/bin/python .agents/skills/e2e-qa/scripts/run_e2e_qa.py
```

To verify the delivery integration variant, use:

```bash
.venv/bin/python .agents/skills/e2e-qa/scripts/run_e2e_qa_delivery.py
```

### M25.6 Temporal reliability evidence collection

The M25.6 collector is incremental and does not submit tasks, invoke providers,
change routing, or write to Postgres. Submit and poll later real-worker cases
through the existing authenticated E2E API workflow above, then capture each
terminal task immediately so Temporal retention cannot remove its history.

Before deploying the API and workers, start from a clean worktree and set
`BUILD_SHA` to the exact commit being evaluated. Set `CODE_AGENT_ENV` to the
environment label that will be pinned in the bundle. Compose passes both values
to the API and worker runtime manifests. Use the same values when initializing
the bundle; do not use the current checkout SHA unless it is the deployed
build.

```bash
export BUILD_SHA="0123456789abcdef0123456789abcdef01234567"
export CODE_AGENT_ENV="m25-6-local"
export DATABASE_URL="postgresql+psycopg://..."

scripts/up.sh

.venv/bin/python scripts/e2e/run_temporal_reliability_eval.py init \
  --bundle-dir artifacts/m25-6/baseline-01 \
  --environment "$CODE_AGENT_ENV" \
  --operator "operator-name" \
  --database-url-env DATABASE_URL \
  --temporal-address temporal:7233 \
  --temporal-namespace default
```

`init` freezes the checked-in 20-case suite and pins the build SHA,
environment, operator, database environment-variable name, and Temporal
endpoint. A bundle must contain tasks from one deployment and environment only.

After a case reaches its expected terminal state, record the operator-only
annotations and capture it before moving to the next deployment:

```bash
.venv/bin/python scripts/e2e/run_temporal_reliability_eval.py capture \
  --bundle-dir artifacts/m25-6/baseline-01 \
  --case-id mutation-codex-01 \
  --task-id "task-id" \
  --manual-log-inspection no \
  --ci-rejection-count 0 \
  --review-rejection-count 0
```

Use `--next-action` for failed tasks; failures without a typed, non-`unknown`
failure kind and actionable next step fail the evidence gate. A capture is
immutable, and the CLI refuses duplicate case IDs and task IDs. Failed gates
are retained for diagnosis and return a nonzero exit code.

For a bounded repair fixture that must be introduced only after the coding
worker finishes, put ordinary acceptance checks in `verification_commands` and
the fixture setup command in the authenticated operator-only constraint
`operator_post_worker_verification_commands`. The latter is appended only by
deterministic verification and is intentionally omitted from worker prompts.
Do not put secrets in either field: task constraints and private evidence are
still persisted for operator inspection.

To exercise the Antigravity permission-escalation loop without changing the
task's mutation mode, submit the initial task with
`granted_permission=read_only`. The native worker starts the mutation under
an enforced adapter boundary, reports a `workspace_write` request without
invoking the provider, and the approved Temporal retry runs the real provider
inside the granted workspace-write boundary. Native read-only tasks continue
to use `strict` tool permission.

Generate the aggregate only after captures are current:

```bash
.venv/bin/python scripts/e2e/run_temporal_reliability_eval.py report \
  --bundle-dir artifacts/m25-6/baseline-01 \
  --json-output artifacts/m25-6/baseline-01/report.json \
  --markdown-output artifacts/m25-6/baseline-01/report.md
```

The `artifacts/` tree is gitignored and contains private task evidence and raw
Temporal histories. The generated JSON and Markdown pass through a public-field
allowlist that excludes task text, repository URLs, summaries, responses, logs,
secrets, notes, artifact URIs, and task IDs. Commit a reviewed redacted report
only after all 20 captures pass and the operator confirms it is safe. A
`ready_for_operator_review` result is a technical evidence gate only; it never
resumes M26/M27 or changes production routing automatically.

### M28 paired memory-effectiveness baseline

The M28.1 evaluator is deterministic and runs the existing database-backed
memory load path. It never submits a task, invokes a provider, or changes
production memory policy. It writes a local report containing reloaded fixture
metadata and worker-visible context, so use only the checked-in synthetic suite
or a disposable evaluation database.

```bash
.venv/bin/python scripts/e2e/run_memory_effectiveness_eval.py \
  --output artifacts/evaluations/m28-memory-effectiveness-report.json
```

To compare the PostgreSQL full-text path, set a disposable database URL in an
environment variable. The runner applies migrations and writes fixtures, so do
not point it at an operator or production database.

```bash
export CODE_AGENT_M28_EVAL_DATABASE_URL="postgresql+psycopg://..."
.venv/bin/python scripts/e2e/run_memory_effectiveness_eval.py \
  --postgres-url-env CODE_AGENT_M28_EVAL_DATABASE_URL \
  --output artifacts/evaluations/m28-memory-effectiveness-postgres-report.json
```

An exit status of `0` means all four paired assertions passed; `1` means the
report captured a context, gate, or session-continuity regression. This is a
context-delivery baseline only—it does not establish worker outcome improvement
or justify semantic/vector retrieval.

The report's `retrieval_mode` records the search backend actually exercised:
the default SQLite run reports `sqlite_substring_fallback`, while a PostgreSQL
run reports `postgres_full_text`. `timeline_retrieval_mode` preserves the
existing load-memory timeline diagnostic separately.

### M28 real-worker effectiveness collection

The real-worker collector compares a cold task with an assisted repeat for all
four memory scenarios on both native read-only profiles. It submits real tasks
and writes evaluator-owned fixtures, so run it only on a disposable
Postgres/Temporal/sandbox stack and disposable repository.

```bash
.venv/bin/python scripts/e2e/run_m28_real_worker_eval.py init \
  --bundle-dir artifacts/m28-real-worker/baseline-01 \
  --build-sha "$BUILD_SHA" --environment m28-local \
  --repository-revision "$(git rev-parse HEAD)" --operator "operator-name" \
  --ack-disposable-stack

.venv/bin/python scripts/e2e/run_m28_real_worker_eval.py run-batch \
  --bundle-dir artifacts/m28-real-worker/baseline-01 \
  --repo-url <disposable-repository-url>

.venv/bin/python scripts/e2e/run_m28_real_worker_eval.py report \
  --bundle-dir artifacts/m28-real-worker/baseline-01 \
  --json-output artifacts/m28-real-worker/report.json \
  --markdown-output artifacts/m28-real-worker/report.md
```

Keep the private bundle under ignored `artifacts/`: it contains task IDs and
authenticated timeline data. The public report is allowlisted and excludes task
text, repository URLs, memory values, logs, artifacts, secrets, and notes.
An `effective` report after manual private-bundle review was the evidence gate
used to close M28. When reproducing that evaluation, use
`cleanup --repo-url <disposable-repo-url>` to remove only evaluator-owned
fixtures.

### M29 provider reliability advisory report

The M29 provider reliability report is an offline, read-only analysis tool that
evaluates persisted real-task outcomes from PostgreSQL without modifying live
routing, creating database migrations, or updating `evaluation/routing_metrics.json`.

Generate the report using the operator CLI:

```bash
export DATABASE_URL="postgresql+psycopg://..."

# Canonical Current-Cohort Advisory Report (default: current_execution_cohort)
.venv/bin/python scripts/e2e/run_provider_reliability_report.py \
  --database-url-env DATABASE_URL \
  --evidence-scope current_execution_cohort \
  --lookback-days 90 \
  --min-samples 10 \
  --json-output evaluation/m29_provider_reliability_report.json \
  --markdown-output evaluation/m29_provider_reliability_report.md

# Operational Diagnostic Report (all historical tasks & model vintages)
.venv/bin/python scripts/e2e/run_provider_reliability_report.py \
  --database-url-env DATABASE_URL \
  --evidence-scope operational \
  --lookback-days 90 \
  --min-samples 10 \
  --json-output evaluation/m29_provider_reliability_operational_report.json \
  --markdown-output evaluation/m29_provider_reliability_operational_report.md
```

#### CLI options and policy parameters

- `--database-url-env`: Name of the environment variable storing the database
  connection URL. In PostgreSQL environments, the transaction is executed with
  `SET TRANSACTION READ ONLY`.
- `--evidence-scope`: Evidence filtering scope:
  - `current_execution_cohort` (default): Strictly filters tasks to those whose worker runs
    persisted authoritative `model_execution` budget metadata matching the current expected
    cohorts (`codex: gpt-6-luna/high`, `antigravity: gemini-3.8-flash/medium`). Zero heuristic
    inference.
  - `operational`: Admits all terminal tasks regardless of model vintage for complete 90-day
    system accounting, diagnostic failure decomposition, and historical tracking.
- `--as-of`: Optional ISO 8601 reference timestamp (defaults to current UTC).
- `--lookback-days`: Evidence observation window in days (default: 90). Tasks with
  terminal timestamps outside `[as_of - lookback_days, as_of]` are reported under
  exclusions as `outside_window`.
- `--min-samples`: Minimum completed/failed task count required per
  `(task_class, profile, mutation_mode)` cell (default: 10). Cells with fewer samples
  are marked ineligible with stable reason `insufficient_sample_size`.
- `--json-output` / `--markdown-output`: Optional file paths to write deterministic
  sanitized outputs. If neither is specified, the Markdown report is printed to stdout.

#### Data handling and interpretation

- **Task-level aggregation**: Each task is counted exactly once regardless of
  retry attempts or number of worker runs, preventing retry loops from inflating sample sizes.
- **Inclusion criteria**: Requires terminal (`completed` or `failed`) Temporal tasks
  running in `native_agent` mode with a valid `TaskSpec`, pinned profile, and
  consistent terminal timeline events. Cancelled, in-progress, malformed, smoke, or
  inconsistent tasks are categorized under exclusions.
- **Stage applicability**: Unconfigured verification, independent review, and
  delivery stages are treated as not applicable (`None`) rather than failures.
- **Manual overrides**: Tasks executed with manual worker overrides are included as
  valid empirical evidence but tracked and reported separately.
- **Candidate ranking**: Eligible candidates are ranked by:
  1. Accepted task rate Wilson 95% confidence interval lower bound (descending).
  2. Median successful-task latency in seconds (ascending; failed-task latency is
     reported separately and is not used as the reliability tie-breaker).
  3. Profile name (ascending) for deterministic tie-breaking.
- **Latency interpretation**: The report retains median terminal latency as an
  end-to-end operational metric and separately reports successful-task and
  failure-task latency. Acceptance is terminal task completion; verification
  pass rate is a strict independent stage metric, so a completed task may carry
  a verification warning and still count as accepted.
- **Actionable recommendation fallbacks**: A recommendation is emitted only when
  at least two eligible compatible profiles exist for a given `(task_class, mutation_mode)`.
  If fewer than two eligible candidates exist, `recommended_profile` remains `None`
  and an actionable fallback reason is recorded.
- **Public data boundary**: Generated outputs pass through an explicit allowlist
  validator that forbids task IDs, task text, repository URLs, branch names, summaries,
  logs, artifact URIs, and secrets.

### M29 provider reliability robustness analysis

The M29 provider reliability robustness analysis evaluates the stability and sensitivity of candidate rankings under observation perturbations without changing live routing or introducing automated pass/fail policy thresholds. It analyzes one bounded 90-day PostgreSQL observation snapshot across window variations, temporal half-splits, and deterministic bootstrap resampling.

Generate the robustness report using the operator CLI:

```bash
export DATABASE_URL="postgresql+psycopg://..."

.venv/bin/python scripts/e2e/run_provider_reliability_robustness.py \
  --database-url-env DATABASE_URL \
  --min-samples 10 \
  --bootstrap-iterations 10000 \
  --bootstrap-seed 29 \
  --json-output evaluation/m29_provider_reliability_robustness_report.json \
  --markdown-output evaluation/m29_provider_reliability_robustness_report.md
```

#### CLI options and parameters

- `--database-url-env`: Name of the environment variable storing the database connection URL. In PostgreSQL environments, the transaction is executed with `SET TRANSACTION READ ONLY`.
- `--as-of`: Optional ISO 8601 reference timestamp (defaults to current UTC).
- `--lookback-days`: Observation snapshot lookback window in days (fixed at 90).
- `--min-samples`: Minimum completed/failed task count required per candidate profile cell (default: 10).
- `--bootstrap-iterations`: Number of bootstrap resampling iterations (default: 10,000).
- `--bootstrap-seed`: Deterministic base random seed for bootstrap resampling (default: 29).
- `--json-output` / `--markdown-output`: Optional file paths to write deterministic sanitized outputs. If neither is specified, the Markdown report is printed to stdout.

#### Data handling and interpretation

- **Window variation**: Evaluates candidate recommendations across 30, 60, and 90-day lookback windows (`[as_of-30d, as_of]`, `[as_of-60d, as_of]`, `[as_of-90d, as_of]`) to detect sample-sparsity fallbacks and ranking changes over time.
- **Temporal split-half cohorts**: Partitions tasks into non-overlapping historical `[as_of-90d, as_of-45d)` and recent `[as_of-45d, as_of]` cohorts to test for temporal drift in provider capability with zero overlap at the 45-day boundary. If the historical cohort has zero tasks, the report status is marked `partial`.
- **Deterministic bootstrap resampling**: Runs 10,000 bootstrap iterations with seed 29. Whole task observations are resampled independently within each eligible candidate profile cell; successful-task latency is the ranking tie-break and failed-task latency is not used to reward fast failures. The committed Wave 3 paired supplement additionally resamples complete topic pairs.
- **Stable per-group seeding**: The base seed is combined with `(task_class, mutation_mode)` via SHA-256 digest to ensure deterministic reproducibility per candidate pool regardless of execution order.
- **Ranking parity**: Candidate ranking uses the advisory contract: Wilson 95% confidence interval lower bound (descending), median successful-task latency in seconds (ascending, missing latency treated as infinite), and profile name (ascending). Median terminal latency remains an operational metric.
- **Eligibility gating & descriptive reporting**: Bootstrap is executed only when at least two profiles meet the sample floor; otherwise an explicit `insufficient_data` result with fallback reason is emitted. Winner counts, probabilities, and rank distributions are reported descriptively without automated "safe to route" thresholds.
- **Exclusion accounting**: Root exclusions describe the full 90-day observation snapshot scanned from the database.
- **Public data boundary**: Generated JSON and Markdown artifacts are validated by `assert_sanitized_robustness_report()` to ensure zero leak of task IDs, user prompt text, repositories, branch names, logs, artifacts, or secrets.

### M29 `feature/mutation` evaluation contract

The [`feature/mutation` contract](../evaluation/m29_feature_mutation_contract.md)
has operator approval. The execution service has an opt-in
`CODE_AGENT_ENABLE_POST_TERMINAL_QUALITY_EVALUATION_MODE` switch for the
isolated evaluation stack. It accepts only explicit mode submissions, requires
the in-task verifier to be disabled and independent review skipped, validates
the persisted post-profile TaskSpec before provider dispatch, and bypasses the
in-task verification/review/repair loop so worker-reported test failures remain
quality evidence. The default remains off; do not enable it on an ordinary
service stack.

This is an execution-preparation slice, not a ready-to-run suite. Before any
live cases, implement and verify the frozen fixture/run manifest, complete
worker-visible memory isolation, terminal snapshot and external evaluator
runner, pass/fail/unavailable extractor-stage smokes for both profiles, exact
baseline-plus-suite reconciliation after the `as_of` cutoff, and guaranteed
WorkspaceManager cleanup within 72 hours. Production routing stays static.

### M29 live evidence wave harness

The M29 live evidence wave harness (`scripts/e2e/run_m29_evidence_wave.py`) manages reproducible, resumable execution of frozen evidence suites against real provider runtimes:

```bash
# 0. Preflight smoke check (validates live container model resolution without evaluation contamination)
#    Run this before initializing a bundle so a failed provider check does not freeze a build.
.venv/bin/python scripts/e2e/run_m29_evidence_wave.py smoke \
  --repo-key code-agent \
  --branch master

# 1. Initialize a new evidence bundle (Wave 2: 20 docs cases, 10 pairs)
.venv/bin/python scripts/e2e/run_m29_evidence_wave.py init \
  --bundle-dir artifacts/m29_evidence_bundle_wave2 \
  --suite-path evaluation/m29_live_provider_suite_wave2.json \
  --build-sha "$(git rev-parse HEAD)" \
  --target-repository-revision "$(git rev-parse origin/master)" \
  --ack-live-read-only-evidence

# 2. Check execution status and cell progress
.venv/bin/python scripts/e2e/run_m29_evidence_wave.py status \
  --bundle-dir artifacts/m29_evidence_bundle_wave2 \
  --suite-path evaluation/m29_live_provider_suite_wave2.json

# 3. Execute the suite sequentially (with optional --preflight-smoke)
.venv/bin/python scripts/e2e/run_m29_evidence_wave.py run-batch \
  --bundle-dir artifacts/m29_evidence_bundle_wave2 \
  --suite-path evaluation/m29_live_provider_suite_wave2.json \
  --repo-key code-agent \
  --branch master \
  --timeout-seconds 900 \
  --preflight-smoke

# Wave 3: 40 read-only cases (20 investigation + 20 feature, 10 per provider/cell)
.venv/bin/python scripts/e2e/run_m29_evidence_wave.py init \
  --bundle-dir artifacts/m29_evidence_bundle_wave3 \
  --suite-path evaluation/m29_live_provider_suite_wave3.json \
  --build-sha "$(git rev-parse HEAD)" \
  --target-repository-revision "$(git rev-parse origin/master)" \
  --ack-live-read-only-evidence

.venv/bin/python scripts/e2e/run_m29_evidence_wave.py status \
  --bundle-dir artifacts/m29_evidence_bundle_wave3 \
  --suite-path evaluation/m29_live_provider_suite_wave3.json

.venv/bin/python scripts/e2e/run_m29_evidence_wave.py run-batch \
  --bundle-dir artifacts/m29_evidence_bundle_wave3 \
  --suite-path evaluation/m29_live_provider_suite_wave3.json \
  --repo-key code-agent \
  --branch master \
  --timeout-seconds 900
```

Before refreshing the Wave 4 reports, preserve the prior cumulative canonical report as a
reconciliation baseline. Archive this sanitized file with the private bundle; its SHA-256 is
bound into the published manifest. The builder also reruns the canonical extractor against the
same PostgreSQL snapshot and verifies that eligible Wave 4 task IDs and cumulative cell counts
are present, so unrelated tasks may enter the window without invalidating the evidence:

```bash
cp evaluation/m29_provider_reliability_report.json \
  artifacts/m29_provider_reliability_wave3_baseline_report.json
```

After the final case reaches a terminal state, use the bundle's latest
`terminal_at` value as one frozen `--as-of` timestamp for all three report
commands. The repository `.env` may point `DATABASE_URL` at the local SQLite
test database; report generation must instead use the live Compose PostgreSQL
URL (with the values from `.env`):

```bash
# Load the Compose values explicitly; the repository .env may point DATABASE_URL at SQLite.
set -a
. ./.env
set +a
LIVE_DATABASE_URL="$(
  .venv/bin/python -c 'import os; from urllib.parse import quote; print("postgresql+psycopg://" + quote(os.environ["POSTGRES_USER"], safe="") + ":" + quote(os.environ["POSTGRES_PASSWORD"], safe="") + "@127.0.0.1:5432/" + quote(os.environ["POSTGRES_DB"], safe=""))'
)"
# Validate the resolved URL before generating any report.
DATABASE_URL="$LIVE_DATABASE_URL" .venv/bin/python -c 'import os; from sqlalchemy import create_engine, text; engine=create_engine(os.environ["DATABASE_URL"]); connection=engine.connect(); assert connection.execute(text("SELECT 1")).scalar_one() == 1; connection.close(); engine.dispose()'
AS_OF="<last terminal_at from bundle.json>"

DATABASE_URL="$LIVE_DATABASE_URL" .venv/bin/python scripts/e2e/run_provider_reliability_report.py \
  --database-url-env DATABASE_URL --evidence-scope current_execution_cohort \
  --lookback-days 90 --min-samples 10 --as-of "$AS_OF" \
  --json-output evaluation/m29_provider_reliability_report.json \
  --markdown-output evaluation/m29_provider_reliability_report.md

DATABASE_URL="$LIVE_DATABASE_URL" .venv/bin/python scripts/e2e/run_provider_reliability_report.py \
  --database-url-env DATABASE_URL --evidence-scope operational \
  --lookback-days 90 --min-samples 10 --as-of "$AS_OF" \
  --json-output evaluation/m29_provider_reliability_operational_report.json \
  --markdown-output evaluation/m29_provider_reliability_operational_report.md

DATABASE_URL="$LIVE_DATABASE_URL" .venv/bin/python scripts/e2e/run_provider_reliability_robustness.py \
  --database-url-env DATABASE_URL \
  --lookback-days 90 --min-samples 10 --as-of "$AS_OF" \
  --bootstrap-iterations 10000 --bootstrap-seed 29 \
  --json-output evaluation/m29_provider_reliability_robustness_report.json \
  --markdown-output evaluation/m29_provider_reliability_robustness_report.md

DATABASE_URL="$LIVE_DATABASE_URL" \
  .venv/bin/python scripts/e2e/build_m29_wave3_manifest.py \
  --bundle-dir artifacts/m29_evidence_bundle_wave3 \
  --suite evaluation/m29_live_provider_suite_wave3.json \
  --database-url-env DATABASE_URL \
  --advisory-report evaluation/m29_provider_reliability_report.json \
  --operational-report evaluation/m29_provider_reliability_operational_report.json \
  --robustness-report evaluation/m29_provider_reliability_robustness_report.json \
  --as-of "$AS_OF" \
  --output evaluation/m29_provider_reliability_wave3_manifest.json

.venv/bin/python scripts/e2e/run_m29_wave3_paired_analysis.py \
  --manifest evaluation/m29_provider_reliability_wave3_manifest.json \
  --iterations 10000 --seed 29 \
  --json-output evaluation/m29_provider_reliability_wave3_paired_analysis.json \
  --markdown-output evaluation/m29_provider_reliability_wave3_paired_analysis.md
```

Wave 4 adds 20 balanced investigation/read-only cases (10 paired topics). The
completed run below resumed from its first quota-limited case in a separate
private bundle; its earlier terminal prefix and the original Wave 4 bundle were
preserved. Before creating any evidence bundle, run both smoke tasks and verify
their persisted identities are exactly `gpt-5.6-luna/high` for Codex and
`gemini-3.8-flash/medium` for Antigravity. If either provider is not ready or
the verifier is quota-limited, stop before bundle initialization.

The completed batch used a 600-second native worker budget. The M29 evidence
harness now assigns future cases a 900-second (15-minute) native worker budget,
the existing global cap. `run-batch --timeout-seconds` is only the outer poll
deadline. Terminal outcomes from the completed bundle remain immutable and are
not rerun under the new timeout.

```bash
# Validate provider readiness before freezing the Wave 4 build and target revision.
.venv/bin/python scripts/e2e/run_m29_evidence_wave.py smoke \
  --repo-key code-agent \
  --branch master

# Only after both providers pass the smoke check, initialize a new private bundle.
# Never rerun init against an existing bundle or replace a terminal outcome.
.venv/bin/python scripts/e2e/run_m29_evidence_wave.py init \
  --bundle-dir artifacts/m29_evidence_bundle_wave4_from_first_quota \
  --suite-path evaluation/m29_live_provider_suite_wave4.json \
  --build-sha "$(git rev-parse HEAD)" \
  --target-repository-revision "$(git rev-parse origin/master)" \
  --ack-live-read-only-evidence

.venv/bin/python scripts/e2e/run_m29_evidence_wave.py status \
  --bundle-dir artifacts/m29_evidence_bundle_wave4_from_first_quota \
  --suite-path evaluation/m29_live_provider_suite_wave4.json

.venv/bin/python scripts/e2e/run_m29_evidence_wave.py run-batch \
  --bundle-dir artifacts/m29_evidence_bundle_wave4_from_first_quota \
  --suite-path evaluation/m29_live_provider_suite_wave4.json \
  --repo-key code-agent --branch master --timeout-seconds 1800

# Freeze AS_OF at the last terminal timestamp; use this same value for all reports.
AS_OF="$(jq -r '[.cases[] | .terminal_at] | sort | last' \
  artifacts/m29_evidence_bundle_wave4_from_first_quota/bundle.json)"

# The repository .env may point DATABASE_URL at local SQLite. Resolve the live
# Compose PostgreSQL URL from the same .env values, then validate read access.
set -a
. ./.env
set +a
LIVE_DATABASE_URL="$(.venv/bin/python -c 'import os; from urllib.parse import quote; print("postgresql+psycopg://" + quote(os.environ["POSTGRES_USER"], safe="") + ":" + quote(os.environ["POSTGRES_PASSWORD"], safe="") + "@127.0.0.1:5432/" + quote(os.environ["POSTGRES_DB"], safe=""))')"
DATABASE_URL="$LIVE_DATABASE_URL" .venv/bin/python -c 'import os; from sqlalchemy import create_engine, text; engine=create_engine(os.environ["DATABASE_URL"]); connection=engine.connect(); assert connection.execute(text("SELECT 1")).scalar_one() == 1; connection.close(); engine.dispose()'

DATABASE_URL="$LIVE_DATABASE_URL" .venv/bin/python scripts/e2e/run_provider_reliability_report.py \
  --database-url-env DATABASE_URL --evidence-scope current_execution_cohort \
  --lookback-days 90 --min-samples 10 --as-of "$AS_OF" \
  --json-output evaluation/m29_provider_reliability_report.json \
  --markdown-output evaluation/m29_provider_reliability_report.md

DATABASE_URL="$LIVE_DATABASE_URL" .venv/bin/python scripts/e2e/run_provider_reliability_report.py \
  --database-url-env DATABASE_URL --evidence-scope operational \
  --lookback-days 90 --min-samples 10 --as-of "$AS_OF" \
  --json-output evaluation/m29_provider_reliability_operational_report.json \
  --markdown-output evaluation/m29_provider_reliability_operational_report.md

DATABASE_URL="$LIVE_DATABASE_URL" .venv/bin/python scripts/e2e/run_provider_reliability_robustness.py \
  --database-url-env DATABASE_URL --lookback-days 90 --min-samples 10 \
  --as-of "$AS_OF" --bootstrap-iterations 10000 --bootstrap-seed 29 \
  --json-output evaluation/m29_provider_reliability_robustness_report.json \
  --markdown-output evaluation/m29_provider_reliability_robustness_report.md

DATABASE_URL="$LIVE_DATABASE_URL" .venv/bin/python scripts/e2e/build_m29_wave4_manifest.py \
  --bundle-dir artifacts/m29_evidence_bundle_wave4_from_first_quota \
  --prior-bundle-dir artifacts/m29_evidence_bundle_wave4 \
  --suite evaluation/m29_live_provider_suite_wave4.json \
  --database-url-env DATABASE_URL \
  --baseline-report artifacts/m29_provider_reliability_wave3_baseline_report.json \
  --baseline-manifest evaluation/m29_provider_reliability_wave3_manifest.json \
  --baseline-bundle-dir artifacts/m29_evidence_bundle_wave3 \
  --advisory-report evaluation/m29_provider_reliability_report.json \
  --operational-report evaluation/m29_provider_reliability_operational_report.json \
  --robustness-report evaluation/m29_provider_reliability_robustness_report.json \
  --as-of "$AS_OF" \
  --output evaluation/m29_provider_reliability_wave4_manifest.json

.venv/bin/python scripts/e2e/run_m29_wave4_paired_analysis.py \
  --manifest evaluation/m29_provider_reliability_wave4_manifest.json \
  --iterations 10000 --seed 29 \
  --json-output evaluation/m29_provider_reliability_wave4_paired_analysis.json \
  --markdown-output evaluation/m29_provider_reliability_wave4_paired_analysis.md
```

The completed Wave 4 bundle has 20 terminal outcomes (16 completed, 4 failed),
zero changed files, interactions, and gate failures. Exact persisted identity
matches 10/10 Antigravity cases and 7/10 Codex cases; the other 3 Codex cases
remain excluded as `unknown_execution_identity`. The refreshed cumulative
canonical investigation cell is Antigravity N=16/15 accepted versus Codex
N=17/9 accepted. The Wave 3 baseline plus eligible final-bundle observations
accounts for 6+10=16 Antigravity and 9+7=16 Codex observations; one earlier,
identity-verified Codex `infra_verifier_unavailable` attempt is explicitly
recorded as supplemental cumulative evidence, yielding Codex N=17. Exact
reconciliation rejects any unexplained task in either current provider cell.
Antigravity is recommended on its higher Wilson lower bound (0.7167 versus
0.3096); successful-task latency is supporting evidence, not a tie-break.
Across all 10 final-bundle pairs, 6 had both complete and 4 Antigravity-only;
among the 7 identity-complete pairs, 6 had both complete and 1 Antigravity-only.
Robustness remains `partial`
because the historical 45-day cohort has no included tasks; no routing or
`evaluation/routing_metrics.json` changes follow from this advisory.

#### Bundles and Diagnostic Baselines
- **Wave 1 Diagnostic Baseline**: `evaluation/m29_live_provider_suite.json` (28 tasks across investigation, feature, and docs), preserved immutably at `artifacts/m29_evidence_bundle_wave1_diagnostic/bundle.json`. Captures the historical `gpt-5.4-mini` retirement event.
- **Wave 2 Live Evidence**: `evaluation/m29_live_provider_suite_wave2.json` (20 docs tasks across 10 balanced pairs), tracked at `artifacts/m29_evidence_bundle_wave2/bundle.json`. Powered to meet the canonical sample floor ($N=10$ vs $10$).
- **Wave 3 Live Evidence**: `evaluation/m29_live_provider_suite_wave3.json` (40 read-only tasks across 20 balanced investigation/feature pairs), tracked privately at `artifacts/m29_evidence_bundle_wave3/bundle.json`. The ignored bundle pins the harness build and target repository revision, and preserves terminal outcomes without reruns.
- **Wave 3 observed result**: all 40 cases reached immutable terminal outcomes (18 completed, 22 failed), with zero changed files and no interaction or runtime gate failures. The canonical report qualifies `feature/read_only` at 10 samples per provider using successful-task latency for ties; `investigation/read_only` remains below the sample floor after fail-closed authoritative identity filtering. The committed sanitized manifest and paired supplement bind case outcomes to the frozen suite, build, and report hashes without publishing task IDs or raw outputs.
- **Wave 4 investigation evidence**: `evaluation/m29_live_provider_suite_wave4.json` is the frozen 20-case follow-up. The completed private retry bundle records 16 completed and 4 failed terminal outcomes; 10/10 Antigravity identities and 7/10 Codex identities are verified, with 3 fail-closed Codex exclusions. The sanitized manifest binds the exact cumulative cohort to the Wave 3 baseline, eligible final Wave 4 cases, and one earlier verified Codex failure (included cumulatively, excluded from paired analysis); any other current-cell task fails reconciliation. The cumulative investigation/read-only report recommends Antigravity at N=16 (15 accepted) versus Codex N=17 (9 accepted) because its Wilson lower bound is higher (0.7167 vs 0.3096); latency is supporting evidence. Across all 10 final-bundle pairs, 6 had both complete and 4 Antigravity-only; among the 7 identity-complete pairs, 6 had both complete and 1 Antigravity-only. Robustness remains partial because the historical 45-day cohort contains no included tasks.

#### Invariants & failure semantics
- **Strict Read-Only Delivery**: All evidence cases enforce `delivery_mode=summary`, low risk, read-only mode, and zero changed files.
- **Early Smoke Exclusion**: Smoke tasks specify `exclude_from_provider_reliability: True` in task constraints and are rejected early by the extractor as `evaluation_smoke`.
- **Fail-Closed Gate Checks**: Any cancellation, pending interaction, or malformed timeline is flagged immediately as a gate failure.
- **Resumable Execution**: In-flight task IDs are tracked in `bundle.json`. If interrupted, re-running `run-batch` resumes polling the active task without creating duplicates.
- **Terminal Truth**: Once a case reaches a terminal status (`completed` or `failed`), it is recorded permanently in `bundle.json` and is never rerun or replaced.


## 10) Antigravity Migration Guide

When migrating existing workspaces and settings to Antigravity:
- **Context Behavior**: Antigravity parses `AGENTS.md` automatically from the workspace. Ensure context instructions are moved there.
- **Legacy Plugin Import**: Any legacy plugins used via Gemini need to be translated or imported into Antigravity's plugin architecture.
- **Skills Path Migration**: Custom skills should be moved into the `.agents/skills/` directory within your workspace.
- **MCP Config Relocation**: Move any MCP configurations into `.agents/` as Antigravity reads configurations from the local workspace settings.

## 11) Minimal Operational Checklist

Before running tasks:

1. DB reachable and migrations current
2. API and worker runtimes configured correctly
3. CLI auth mounted and valid
4. sandbox image available
5. shared-secret auth configured

After incidents:

1. capture task/run IDs
2. collect worker logs and artifacts
3. classify failure (ingress, outbox/Temporal, worker runtime, sandbox, approval)
4. replay only after root-cause hypothesis is documented

### Webhook readiness alert delivery

Set `CODE_AGENT_READINESS_ALERT_WEBHOOK_URL` to one public HTTPS endpoint to
opt in; optionally set `CODE_AGENT_READINESS_ALERT_WEBHOOK_TOKEN` for a bearer
token. The URL must use port 443 and must not contain user information, a query,
or a fragment. Each attempt resolves the host and requires all resolved
addresses to be public; the connection is pinned to a validated address with
TLS 1.2 or newer, hostname verification, and SNI. Redirects and environment
proxies are not used. URL and token values are not included in delivery inspection or logs.

Each POST contains JSON `version: 1`, `event_id`, `observed_at`,
`transition_number`, `transition`, `reason`, `next_action`, and applicable
`task_id`, `worker_node_id`, `provider`, and `capability` fields. Delivery is
at least once; receivers must deduplicate by `event_id`. Payload and event ID
remain stable across retries. Only newly observed transitions are enqueued.

A destination has up to 20 attempts per 30-second cycle and a five-second
request timeout. Transport errors, 408, 429 and 5xx retry with exponential
backoff up to eight attempts; other non-2xx responses fail immediately. Each
incident's transitions are ordered; a permanent failure releases the next
transition. Telegram and other incidents remain independent. Inspect the
bounded authenticated `/alerts/readiness/deliveries` history, optionally using
`?channel=webhook` or `?channel=telegram`. The webhook `destination_id` is an
opaque fingerprint and failure evidence does not include response bodies.
An unresponsive DNS resolver occupies at most one background resolver slot;
subsequent attempts fail fast until that lookup finishes.

Token rotation retains pending deliveries. Changing the URL creates a new
destination identity and never sends old pending records to the new endpoint.
To roll back, remove the webhook URL configuration and restart the API; evidence
is retained and attempts resume if the same URL is configured again. Downgrading
the database migration explicitly deletes webhook delivery evidence, so retain
it before downgrade if needed.

### Scoped bridge client tokens (M32-1)

Manage revocable, expiring, repository-scoped bridge bearer tokens through the
operator CLI (`python -m apps.api.client_token_cli`). Only SHA-256 digests are
stored in `scoped_client_tokens`; raw bearer tokens are revealed once at minting
or rotation, and default expiry is 30 days.

Supported scopes are strictly `tasks:read`, `tasks:submit`, and `tasks:cancel`.
Empty repository grants, unconfigured repository keys absent from
`CODE_AGENT_ALLOWED_REPOS`, `schedules:read`, `approvals:decide`, `schedules:write`,
and unknown scopes are rejected fail-closed.

```bash
# Mint a read-only token for one configured repository key
.venv/bin/python -m apps.api.client_token_cli mint \
  --client-id hermes-assistant \
  --scope tasks:read \
  --repo dummy

# Inspect token metadata without revealing token secrets or digests
.venv/bin/python -m apps.api.client_token_cli inspect --client-id hermes-assistant

# Rotate an unrevoked token (retains stable client_id and old audit row)
.venv/bin/python -m apps.api.client_token_cli rotate --token-id <token-uuid>

# Immediately revoke a token while retaining audit history
.venv/bin/python -m apps.api.client_token_cli revoke --token-id <token-uuid> --reason operator_revoked
```

Bearer tokens are confined to the bridge dependency (`require_scoped_client_token`);
existing operator routes reject `Authorization: Bearer ...` headers even when
operator headers or session cookies are also supplied. To roll back, revoke the
active client token(s) via the CLI and keep the additive `scoped_client_tokens`
table intact to preserve audit history unless explicitly exported before an
Alembic downgrade.

### Safe bridge task observation (M32-2)

Read-only bridge task inspection is exposed via `GET /bridge/tasks` and
`GET /bridge/tasks/{task_id}` (requiring `tasks:read` on a scoped client bearer
token). Both endpoints emit versioned `v1` allowlisted projections
(`SafeTaskSummary` / `SafeTaskDetail` / `SafeTaskListResponse`) and exclude raw
logs, diffs, credentials, interaction payloads, trace destinations, and internal
artifact paths. Returned prose (`result_summary`, `failure.error_summary`,
`approval.reason`) is scrubbed for `<private>...</private>` blocks and embedded
credentials, bounded in length, and tagged `prose_trust="untrusted_external"`.

Repository grants are filtered server-side before total counts and pagination;
unknown, repo-less, or out-of-grant tasks return an identical `404`
(`task_not_found`) on `GET /bridge/tasks/{task_id}`. `GET /bridge/tasks` supports
`repo_key`, repeated `status`, `time_window=today` (resolved in `Asia/Jerusalem`
and converted to UTC `[start, end)` bounds on `created_at` or `updated_at` via
`time_field`), explicit timezone-aware `created_after` / `created_before` /
`updated_after` / `updated_before`, and bounded pagination (`limit` 1..100,
`offset` >= 0).

### Attributed bridge task commands (M32-3)

Attributed bridge mutations are exposed via `POST /bridge/tasks`
(`tasks:submit`) and `POST /bridge/tasks/{task_id}/cancel` (`tasks:cancel`).
Submissions accept only `repo_key`, optional `branch`, `task_text`,
`mode` (`coding` or `scout`), optional `conversation_key`, and required
`idempotency_key`; arbitrary URLs, worker overrides, secret references,
callbacks, and custom budgets/constraints are rejected (`422`). Repositories
are resolved server-side, conversations are isolated under
`channel="bridge"` keyed by `client_id`, `created_by_client_id` is persisted
on `tasks`, and `inbound_deliveries` deduplicates `(channel, client_id:key)`
with a SHA-256 `payload_digest` (`409 idempotency_conflict` on changed
payloads). Cancellation enforces both current repository grants and matching
`created_by_client_id` (surviving token rotation for the same `client_id`)
before invoking `TaskExecutionService.cancel_task`.

### Authenticated MCP bridge facade (M32-4)

The `/mcp` endpoint is mounted on the FastAPI app using the official `mcp`
Python SDK (`StreamableHTTPSessionManager` in `stateless=True`,
`json_response=True` mode). It exposes strictly four bridge tools backed by the
M32-2 observation and M32-3 command services, with resources, prompts,
logging, completions, sampling, and the internal `tools/registry.py` catalog
disabled:

- `list_tasks` (`tasks:read`, `readOnlyHint=true`)
- `get_task` (`tasks:read`, `readOnlyHint=true`)
- `submit_task` (`tasks:submit`, `readOnlyHint=false`)
- `cancel_task` (`tasks:cancel`, `readOnlyHint=false`, `destructiveHint=true`)

Every HTTP request to `/mcp` enforces DNS-rebinding `Host`/`Origin` checks for
approved private/local endpoints (`127.0.0.1`, `localhost`, `[::1]`, `api`,
`code-agent-api`, or explicit non-wildcard entries in
`CODE_AGENT_MCP_ALLOWED_HOSTS` / `CODE_AGENT_MCP_ALLOWED_ORIGINS`), validates
persisted bearer token state (`401 invalid_token` when missing, expired, or
revoked; `403 insufficient_scope` when authenticated with no valid bridge
scopes), filters `tools/list` by the token's scopes, and reauthorizes every
`tools/call` against live DB state. Semantic domain/validation/scope/outage
errors are surfaced in protocol-compatible `CallToolResult(isError=True)`
responses without raw exceptions or partial state.

To roll back `/mcp` access immediately, revoke the active client token(s) via
`python -m apps.api.client_token_cli revoke` without dropping additive bridge
tables.

### Opt-in Hermes bridge Compose integration (M32-5)

Repo-side preparation is provided via the opt-in Compose override
`docker-compose.bridge.yml`. Live activation remains gated on M2 activation
readiness and explicit operator approval (see [M2 operations](security/m2-operations.md)
and [M32 bridge plan](m32_code_agent_bridge.md#m32-5--hermes-read-only-integration)).

`docker-compose.bridge.yml` attaches **only** the `api` service to the dedicated
`internal: true` Docker network `code_agent_hermes_bridge` (explicit network name
`code_agent_hermes_bridge`) with network alias `code-agent-api`, exposing
`http://code-agent-api:8000/mcp` internally without publishing new host ports or
adding any public `/mcp` route on `telegram-ingress` or `ngrok`. Existing M2
loopback bindings and `nginx` ingress isolation remain unchanged.
`DEFAULT_MCP_ALLOWED_HOSTS` in `apps/api/mcp_security.py` already includes
`code-agent-api` and `code-agent-api:*` (and `docker-compose.bridge.yml` forwards
optional `CODE_AGENT_MCP_ALLOWED_HOSTS` / `CODE_AGENT_MCP_ALLOWED_ORIGINS`
overrides).

1. **Validate merged Compose configuration (without printing secrets):**

   ```bash
   docker compose --env-file /protected/code-agent.env \
     -f docker-compose.yml -f docker-compose.bridge.yml config --quiet
   ```

2. **Mint a read-only `hermes-assistant` token for a dummy repository:**

   Ensure `dummy` is explicitly configured in `CODE_AGENT_ALLOWED_REPOS` (never
   infer access for all repositories), then mint a read-only token:

   ```bash
   .venv/bin/python -m apps.api.client_token_cli mint \
     --client-id hermes-assistant \
     --scope tasks:read \
     --repo dummy
   ```

   Store the revealed raw token only in the protected Hermes `local_private`
   environment file as `CODE_AGENT_HERMES_SCOPED_TOKEN` (never in git, never in
   `codex_daily` or `interactive_codex`, and never pass
   `CODE_AGENT_API_SHARED_SECRET`). In Hermes `local_private`, configure the MCP
   entry for `http://code-agent-api:8000/mcp` with
   `Authorization: Bearer ${CODE_AGENT_HERMES_SCOPED_TOKEN}`,
   `trust: untrusted`, `tools.include: [get_task, list_tasks]`, `prompts: false`,
   `resources: false`, and `sampling.enabled: false`, joining the external
   `code_agent_hermes_bridge` network.

3. **Opt-in startup (only after M2 activation approval):**

   ```bash
   docker compose --project-name code-agent --env-file /protected/code-agent.env \
     -f docker-compose.yml -f docker-compose.bridge.yml \
     up -d postgres temporal temporal-ui migrate api worker dashboard
   ```

   Include `-f /protected/code-agent-host-ports.yml` when applying the M2
   Temporal UI port override.

4. **Verification steps:**

   - Inspect `docker network inspect code_agent_hermes_bridge` to confirm
     `Internal: true` and that only `api` (from Code Agent) and Hermes
     `local_private` are attached.
   - Confirm no new host ports were published (`docker compose ... ps`) and that
     public `telegram-ingress` / `ngrok` still return `404` for `/mcp`.
   - From the `local_private` Telegram chat, verify authorized `dummy` queries
     (`list_tasks`, `get_task`, and `"What tasks failed today and why?"`),
     out-of-grant repository denial, absence of write/approval tools, and
     immediate failure (`401 invalid_token`) after token revocation.

5. **Rollback:**

   - Revoke the active `hermes-assistant` token without dropping audit tables:

     ```bash
     .venv/bin/python -m apps.api.client_token_cli revoke \
       --token-id <token-uuid> \
       --reason operator_revoked
     ```

   - Remove or disable the Code Agent MCP server entry and
     `CODE_AGENT_HERMES_SCOPED_TOKEN` from the Hermes `local_private` config/env.
   - Recreate the `api` container without `-f docker-compose.bridge.yml`
     (`docker compose --project-name code-agent --env-file /protected/code-agent.env -f docker-compose.yml up -d api`)
     and remove `code_agent_hermes_bridge` once Hermes is detached, keeping M2
     ingress hardening and database records intact.
