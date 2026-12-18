# Status

Planning snapshot **2026-12-14**. This records repository capabilities, tracked
work, and dated deployment evidence.

## Current phase

**Phase 4A — Temporal stabilization and measured reliability.**
**M31 — Proactive Operations and Safe Scheduled Work** and **M32-6 — Codex-only
pilot and Hermes confirmed-write integration** are complete and verified live.
M25.6, M26, M28, M28.5, M29, M30, and M32 are complete.

**M32 — Code Agent Bridge** is live for Hermes `local_private` with confirmed
writes (`tasks:read`, `tasks:submit`, `tasks:cancel`), backed by the Codex-only
M32-6 worker stack (`gpt-6-luna` native-agent execution) described in the
[ordered bridge plan](m32_code_agent_bridge.md).

M31 already includes the qualified Temporal compatibility baseline, weekly
read-only dependency reviews and management API, read-only operations dashboard,
opt-in Telegram readiness alerts, task-specific stuck-interaction,
stale-outbox, and terminal-reconciliation alerts, provider-capability alerts,
and opt-in generic webhook delivery.
The remaining work is below.

## Current capabilities

- authenticated API, generic webhook, Telegram, and GitHub-native task intake
- Temporal-owned lifecycle, transactional command outbox, retries, cancellation,
  human waits, recovery, and replay controls
- TaskSpec routing with manual overrides and stage-routed Codex effort (`medium`
  for scout/investigation/review, `high` for coding); native Codex and
  Antigravity workers and opt-in OpenRouter execution in isolated Docker
  workspaces
- sequential task DAGs and opt-in bounded two-node read-only fan-out
- verification, independent review, bounded `medium`-finding review auto-repair,
  offline native `post_run_lint`, REST GitHub CI polling and bounded branch CI
  repair, draft-PR delivery, and review-comment repair with retained evidence
- broker-side GitHub credential resolution supporting optional GitHub App
  installation-token minting alongside task-scoped and environment tokens
- skeptical personal/project memory, compact session state, full-text retrieval,
  versioned ContextEnvelope inspection, and opt-in AgentEvent capture
- dashboard decision summaries with collapsed debug internals, streamlined idea
  inbox, task controls, timelines, artifacts, memory, traces, readiness,
  operational alerts, scheduled-run history, and synchronized PR/CI state
- offline provider reliability advisory and robustness reports; all four
  canonical task-class/mode cells met the sample floor at M29 closeout

## Current Backlog

This is the canonical execution order. GitHub issues hold each slice's detailed
scope and acceptance checklist; the roadmap holds milestone goals and boundaries.
M31 remains the current default implementation queue; M32 is the planned next
milestone and can be selected explicitly by slice ID. Maintenance, approval,
and evidence-gated lanes do not silently replace the active milestone.

Status meanings: **Ready to scope** = next bounded task; **In progress** = work
underway; **Complete** = merged and its completion condition is met;
**Planned** = ordered follow-up requiring its contract/design;
**Evidence-gated** = eligibility must be proved; **Approval-gated** =
external/security changes require operator approval.
M31-1, M31-2, and M31-3 were completed in [PR #459](https://github.com/natanayalo/code-agent/pull/459),
[PR #461](https://github.com/natanayalo/code-agent/pull/461), and
[PR #463](https://github.com/natanayalo/code-agent/pull/463), respectively.

### M31 implementation queue

| Order | Slice | Status | Completion condition |
| --- | --- | --- | --- |
| 3 | [M31-3: Operator acknowledgment](https://github.com/natanayalo/code-agent/issues/452) | Complete | Authenticated acknowledgment distinct from observed recovery; auditable recurrence semantics and tested dashboard/API controls. |
| 4 | [M31-4: Health-summary and evidence schedules](https://github.com/natanayalo/code-agent/issues/453) | Complete | Read-only health summaries and bounded operational evidence schedules with idempotency, cancellation, recovery, and terminal evidence. |
| 6 | [Dashboard schedule management controls](https://github.com/natanayalo/code-agent/issues/469) | Complete | Pause, resume, and trigger controls are implemented with the coverage in the request design ([PR #470](https://github.com/natanayalo/code-agent/pull/470)). |

M31-3 defines acknowledgment as an auditable action for one degraded transition.
It cancels pending degraded retries on Telegram and webhook, preserves recovery
notifications and delivery evidence, and leaves sends already in flight alone.
Recovery ends the incident; each later degraded transition starts unacknowledged.
The API and dashboard use the existing authenticated single-operator identity;
rollback keeps the additive migration applied unless audit evidence is exported.

Health-summary and evidence-collection schedules extend the structured schedule API beyond
`dependency_review`. The health-summary slice shipped in [PR #466](https://github.com/natanayalo/code-agent/pull/466),
and evidence collection in [PR #467](https://github.com/natanayalo/code-agent/pull/467).
Create/pause/resume/trigger APIs exist; the dashboard supports structured,
paused creation and schedule visibility ([PR #468](https://github.com/natanayalo/code-agent/pull/468)).
Dashboard management controls support pause, resume, and manual trigger; natural-language interpretation
is deferred. Scheduled mutation remains disabled.

M31 closes when every supported degraded scenario has actionable degradation and
recovery evidence, notification failure is inspectable without blocking task
reconciliation, and supported read-only schedules are idempotent, inspectable,
cancellable, and leave terminal evidence. Each remaining slice must add its
required tests and operator documentation before being marked complete.

### M32 implementation and deployment

Execute one focused slice/PR at a time using the
[M32 acceptance contracts](m32_code_agent_bridge.md#ordered-execution-slices).
M32-0 established the repository gate for synthetic bridge development and
the live evidence requirements for M32-5. M31 schedules remain managed through
Code Agent.

| Order | Slice | Status | Completion condition |
| --- | --- | --- | --- |
| 0 | M32-0: M2 readiness reconciliation | Repository gate complete | [PR #430](https://github.com/natanayalo/code-agent/pull/430) splits A–H merged via PRs #479–#486. Stage 1 live evidence is recorded under M32-5. Provider refresh and worker/sandbox verification remain M32-6 prerequisites. |
| 1 | M32-1: Scoped client tokens | Complete ([PR #493](https://github.com/natanayalo/code-agent/pull/493)) | Operator-only token lifecycle; expiring, revocable, repository-scoped bearer access. |
| 2 | M32-2: Safe task observation | Complete ([PR #494](https://github.com/natanayalo/code-agent/pull/494)) | Versioned sanitized task views (`GET /bridge/tasks`, `GET /bridge/tasks/{task_id}`) with server-side repository filtering, `Asia/Jerusalem` `"today"` UTC intervals, and untrusted-prose redaction. |
| 3 | M32-3: Attributed task commands | Complete ([PR #496](https://github.com/natanayalo/code-agent/pull/496)) | Atomic, attributed (`created_by_client_id`), idempotent scout/coding submissions (`POST /bridge/tasks`) and own-client cancellation (`POST /bridge/tasks/{task_id}/cancel`). |
| 4 | M32-4: MCP facade | Complete ([PR #497](https://github.com/natanayalo/code-agent/pull/497)) | Four scope-filtered tools (`list_tasks`, `get_task`, `submit_task`, `cancel_task`) over authenticated stateless Streamable HTTP `/mcp` with JSON responses, Host/Origin checks, and pinned-client tests. |
| 5 | M32-5: Hermes read-only integration | Complete and verified live on 2026-12-10 | The internal bridge connects only `hermes-local` and the Code Agent API. The `hermes-assistant` token grants `tasks:read` for `dummy`, and MCP exposes `list_tasks` and `get_task`. [Code Agent PR #498](https://github.com/natanayalo/code-agent/pull/498), [Hermes bridge PR #33](https://github.com/natanayalo/hermes-local/pull/33), [boundary verifier PR #34](https://github.com/natanayalo/hermes-local/pull/34), [image pin PR #35](https://github.com/natanayalo/hermes-local/pull/35). |
| 6 | M32-6: Confirmed write activation | Complete and verified live on 2026-12-14 | Codex-only pilot worker (`docker-compose.codex-only.yml` + `docker-compose.codex-managed.yml`) active with Hermes confirmed writes (`natanayalo/hermes-local#37`, `verify_boundary.py --code-agent-bridge` PASS) and eight merged Phase 5 quality/delivery PRs (`#518`, `#519`, `#520`, `#523`, `#524`, `#525`, `#526`, `#527`). |

M32-5 and M32-6 live verification:

- **2026-12-10 (M32-5 read-only baseline):** API, Postgres, and Temporal passed
  Stage 1 checks with the worker intentionally off (`503` execution readiness).
  The private Telegram chat enforced repo grants and Jerusalem date filters, and
  token rotation + 22-container preservation passed (`artifacts/m2-preservation-post-hermes-2026-12-10.json`).
- **2026-12-14 (M32-6 confirmed writes & Phase 3–6 sprint):**
  - Stage-routed Codex execution (`medium` for scout/investigation/review, `high`
    for coding; verifier mapped to `review` in [PR #518](https://github.com/natanayalo/code-agent/pull/518))
    and M29 watchdog wall-clock cutoff fix ([PR #520](https://github.com/natanayalo/code-agent/pull/520)) merged.
  - Hermes confirmed-write MCP bridge ([Hermes PR #37](https://github.com/natanayalo/hermes-local/pull/37))
    and dashboard decision-summary / idea-inbox streamlining deployed (legacy
    markdown scout fallback removed in Phase 6 after verifying 0 legacy rows in
    PostgreSQL).
  - Global repo-agnostic quality and delivery upgrades merged: bounded `medium`
    review auto-repair ([PR #523](https://github.com/natanayalo/code-agent/pull/523)),
    direct GitHub REST CI polling without `gh` CLI ([PR #524](https://github.com/natanayalo/code-agent/pull/524)),
    native offline `post_run_lint` ([PR #525](https://github.com/natanayalo/code-agent/pull/525)),
    2-attempt capped Draft PR branch CI repair ([PR #526](https://github.com/natanayalo/code-agent/pull/526)),
    and broker-side GitHub App installation-token minting ([PR #519](https://github.com/natanayalo/code-agent/pull/519),
    [PR #527](https://github.com/natanayalo/code-agent/pull/527)).

### Maintenance and approval lane

| Item | Status | Next action |
| --- | --- | --- |
| [Security closeout, PR #430](https://github.com/natanayalo/code-agent/pull/430) | Closed and splits merged | PRs #479–#486 superseded PR #430; M32-6 confirmed write activation and Codex auth/worker checks are live. Host isolation (VM or dedicated box) remains required before real household financial data moves onto the host. |
| [OPS-1: Dependency PR triage](https://github.com/natanayalo/code-agent/issues/455) | Triage complete | [PR #495](https://github.com/natanayalo/code-agent/pull/495) merged. The 2026-12-10 check found zero open runtime advisories and zero open Dependabot PRs. Issue #455 remains open for tracking. Requalify Temporal compatibility before an SDK update. |
| [OPS-2: Required compatibility check](https://github.com/natanayalo/code-agent/issues/457) | Verified 2026-12-18 | The active ruleset requires `pytest`, which runs the real-server compatibility suite. [Ruleset and bypass details](temporal_compatibility.md#required-merge-check). |

The dependency-triage issue contains the inventory and disposition checklist
for future advisory reviews.

### Evidence-gated follow-up

| Item | Status | Entry and completion conditions |
| --- | --- | --- |
| [M29-F1: Longitudinal robustness refresh](https://github.com/natanayalo/code-agent/issues/456) | Insufficient evidence on 2026-12-18 | The historical 45-day window had zero eligible observations. Repeat the advisory check when both windows have enough comparable evidence to compare profiles. |
| [M27: Reliability-based autonomy](roadmap.md#m27--reliability-based-autonomy-policy) | Deferred | Requires sufficient repeated evidence and a separately reviewed, reversible policy proposal. A refreshed report does not automatically authorize autonomy. |

The M29-F1 read-only refresh used reporting revision `726c74e8` and observation
time `2026-12-17T23:43:53Z`. The canonical and robustness reports returned
`insufficient_data`. Of 91 tasks scanned, 22 matched the current execution
cohort, all in the recent 45-day window. The other 69 were excluded for identity
mismatch (55), cancellation (10), unknown identity (2), malformed timeline (1),
or non-Temporal runtime (1). The operational report included 79 tasks and
returned `diagnostic_only`. The current evidence leaves M27 deferred.

Reproduce with `python -m scripts.e2e.run_provider_reliability_report` once per
`--evidence-scope current_execution_cohort` and `--evidence-scope operational`,
then `python -m scripts.e2e.run_provider_reliability_robustness`. Pass
`--database-url-env DATABASE_URL --as-of 2026-12-17T23:43:53Z` to each command
against the same observation data.

## Evidence and limits

- The reviewed M25.6 baseline has 20/20 valid real-worker captures; M28 has
  eight valid provider pairs proving safe memory behavior, not general speedup.
- M29's four advisory cells are qualified at closeout; 45-day longitudinal
  robustness remains partial. Read-only feature acceptance measures completion,
  not independently verified quality. Production routing still uses static
  policy/checked-in metrics and is not refreshed from live outcomes.
- The repository-qualified Temporal baseline is Server 1.24.2 / Python SDK
  1.30.0. Worker Deployment Versioning is disabled; this is not a claim of
  upstream maintenance support.
- The trusted Temporal worker retains Docker authority and production worker
  factories default to `NATIVE_AGENT` (legacy `CodexCliWorker` constructor
  defaults remain only for existing scripted unit/integration test harnesses).
  Native agents use one-shot task containers; a separate sandbox broker remains
  deferred. Before any real financial data moves into co-resident workloads
  (FamilyFin), isolate `code-agent` onto a separate VM or dedicated host.
- Full-text retrieval retains synonym gaps; current evidence does not justify
  a vector dependency. Native-agent audit/adapters remain complexity hotspots.
- Python and dashboard CI coverage targets are 90%. Test results and runtime
  health must be verified on the candidate revision, not inferred from this page.

Detailed historical qualification notes are in the
[Phase 4A evidence archive](archive/phase4a_evidence.md). Merged changes belong in
[CHANGELOG.md](../CHANGELOG.md), not in this backlog.

## Future / conditional

Natural-language schedule requests, durable child workflows, mutable parallel execution, isolated worktree/patch
reconciliation, an operator-visible agent tree, evidence-backed procedural
skills, checkpoint UX, remote sandbox scaling, deep-scout chaining, and semantic
retrieval remain [conditional directions](roadmap.md#future--conditional-execution-architecture).
They have no committed implementation slot. Auto-merge, auto-deploy, and broad
multi-user platform work remain outside the current product scope.

## Keeping planning current

When a slice starts, update its state here and link its issue/PR. When it merges,
remove it from the active queue and reconcile capability/roadmap statements in
the same closeout; generated merged history stays in CHANGELOG.md. Refresh the
snapshot date when priorities or external backlog observations change. Preserve
historical evidence with its evaluated revision and timestamp rather than
presenting old wave gaps or relative ages as current facts.
