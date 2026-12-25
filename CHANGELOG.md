# Changelog

This file is generated from merged pull requests with
[git-cliff](https://git-cliff.org/). Do not use `docs/status.md` as a
completed-task ledger; keep completed work here instead.
## Merged PR History

### Added

- Feat: add read-only Antigravity and Codex subscription quota snapshots to Metrics ([#553](https://github.com/natanayalo/code-agent/pull/553))

- Feat: default Antigravity to gemini-helium and add quota token burn + same-provider A/B ([#551](https://github.com/natanayalo/code-agent/pull/551))

- Feat: add worker reliability and cost reporting ([#547](https://github.com/natanayalo/code-agent/pull/547))

- Feat: merge and deploy approved SeenemAll PRs from the dashboard ([#542](https://github.com/natanayalo/code-agent/pull/542))

- Feat: default to Codex and consolidate repository settings ([#541](https://github.com/natanayalo/code-agent/pull/541))

- Feat: manage SeenemAll deployments from the dashboard ([#539](https://github.com/natanayalo/code-agent/pull/539))

- Feat: hand off approved SeenemAll releases to the local host ([#538](https://github.com/natanayalo/code-agent/pull/538))

- Feat(bridge): add interactive coding defaults, replay, and proposal MCP tools ([#532](https://github.com/natanayalo/code-agent/pull/532))

- Feat(dashboard): add mobile status tabs to TaskBoard ([#531](https://github.com/natanayalo/code-agent/pull/531))

- Feat(orchestrator): add per-stage Codex routing, budget wait exclusion, and scout prompt tuning ([#516](https://github.com/natanayalo/code-agent/pull/516))

- Feat(bridge): expose draft PR link, changed files, and verdicts in completion summaries ([#515](https://github.com/natanayalo/code-agent/pull/515))

- Feat(orchestrator): configure a separate Codex planner model ([#513](https://github.com/natanayalo/code-agent/pull/513))

- Feat(dashboard): add top-level Decision Summary and collapsible Debug drawer ([#514](https://github.com/natanayalo/code-agent/pull/514))

- Feat(deployment): add an isolated Codex-only worker override ([#501](https://github.com/natanayalo/code-agent/pull/501))

- Feat: add attributed task submission and cancellation commands (M32-3) ([#496](https://github.com/natanayalo/code-agent/pull/496))

- Feat: add safe task observation bridge views (M32-2) ([#494](https://github.com/natanayalo/code-agent/pull/494))

- Feat: add scoped client tokens for bridge auth (M32-1) ([#493](https://github.com/natanayalo/code-agent/pull/493))

- Feat: add dashboard schedule management controls ([#470](https://github.com/natanayalo/code-agent/pull/470))

- Feat: add dashboard schedule creation ([#468](https://github.com/natanayalo/code-agent/pull/468))

- Feat: collect scheduled operational evidence ([#467](https://github.com/natanayalo/code-agent/pull/467))

- Feat: add scheduled service health summaries ([#466](https://github.com/natanayalo/code-agent/pull/466))

- Feat: add operator readiness alert acknowledgment ([#463](https://github.com/natanayalo/code-agent/pull/463))

- Feat: add durable webhook delivery for operational alerts ([#461](https://github.com/natanayalo/code-agent/pull/461))

- Feat: alert on worker provider prerequisites ([#459](https://github.com/natanayalo/code-agent/pull/459))

- Feat: alert on terminal reconciliation divergence ([#448](https://github.com/natanayalo/code-agent/pull/448))

- Feat: alert on task-specific stale outbox commands ([#446](https://github.com/natanayalo/code-agent/pull/446))

- Feat: add task-specific stuck interaction alerts ([#444](https://github.com/natanayalo/code-agent/pull/444))

- Feat(dashboard): add M31 operations visibility ([#442](https://github.com/natanayalo/code-agent/pull/442))

- Feat: add opt-in Telegram readiness alerts ([#441](https://github.com/natanayalo/code-agent/pull/441))

- Feat: add weekly read-only dependency schedules ([#440](https://github.com/natanayalo/code-agent/pull/440))

- Feat: qualify Temporal compatibility baseline ([#438](https://github.com/natanayalo/code-agent/pull/438))

- Feat: implement temporal interaction primitives and github issue replay (m30 closeout) ([#437](https://github.com/natanayalo/code-agent/pull/437))

- Feat: synchronize PR and CI state into dashboard operator inbox (m30 slice 1a) ([#436](https://github.com/natanayalo/code-agent/pull/436))

- Feat: add authenticated github webhook intake and task delivery control ([#434](https://github.com/natanayalo/code-agent/pull/434))

- Feat: publish M29 Wave 5 feature mutation evidence and close out M29 ([#433](https://github.com/natanayalo/code-agent/pull/433))

- Feat: enforce m29 disposable stack readiness and branch alignment ([#428](https://github.com/natanayalo/code-agent/pull/428))

- Feat: add m29 mutation cohort reconciliation and publication cli ([#426](https://github.com/natanayalo/code-agent/pull/426))

- Feat: implement hierarchical budget controls and compliance evaluator ([#425](https://github.com/natanayalo/code-agent/pull/425))

- Feat: add concrete candidate dispatcher, neutral reviewer client, retention watchdog, and operator cli ([#424](https://github.com/natanayalo/code-agent/pull/424))

- Feat: preserve execution identity on pre-dispatch and early failure paths ([#422](https://github.com/natanayalo/code-agent/pull/422))

- Feat: implement taskboard fixture builder, acceptance oracles, and ReadOnlyExternalEvaluator ([#421](https://github.com/natanayalo/code-agent/pull/421))

- Feat: add m29 feature mutation evaluation runner and quality evaluator ([#420](https://github.com/natanayalo/code-agent/pull/420))

- Feat: add M29 mutation memory isolation gate, validators, and extractor smokes ([#419](https://github.com/natanayalo/code-agent/pull/419))

- Feat: implement M29 feature mutation manifest and report reconciliation gates ([#418](https://github.com/natanayalo/code-agent/pull/418))

- Feat: define frozen M29 feature mutation suite and evaluator contract ([#417](https://github.com/natanayalo/code-agent/pull/417))

- Feat: add post-terminal M29 evaluation mode ([#412](https://github.com/natanayalo/code-agent/pull/412))

- Feat: add M29 Wave 4 investigation evidence suite ([#409](https://github.com/natanayalo/code-agent/pull/409))

- Feat: qualify M29 read-only Wave 3 evidence ([#408](https://github.com/natanayalo/code-agent/pull/408))

- Feat: add provider-specific pre-dispatch diagnostics (M29 Item 1b) ([#407](https://github.com/natanayalo/code-agent/pull/407))

- Feat: remove legacy raw-secret ingress and enforce registered secret references (M29 Item 1a) ([#406](https://github.com/natanayalo/code-agent/pull/406))

- Feat: implement model-aware execution cohorts and publish M29 Wave 2 evidence ([#402](https://github.com/natanayalo/code-agent/pull/402))

- Feat: add model and reasoning effort resolution with typed execution provenance ([#403](https://github.com/natanayalo/code-agent/pull/403))

- Feat: add M29 provider reliability robustness analysis ([#401](https://github.com/natanayalo/code-agent/pull/401))

- Feat: add M29 provider reliability advisory report ([#399](https://github.com/natanayalo/code-agent/pull/399))

- Feat: add versioned ContextEnvelope audit contract ([#398](https://github.com/natanayalo/code-agent/pull/398))

- Feat: implement native agent event stream foundation (m28.5c) ([#392](https://github.com/natanayalo/code-agent/pull/392))

- Feat: resolve task repo virtualenv in native agent sandbox shell environment ([#381](https://github.com/natanayalo/code-agent/pull/381))

- Feat: support broker-authenticated git operations for private repository provisioning ([#380](https://github.com/natanayalo/code-agent/pull/380))

- Feat: implement M28.5A.2 native agent docker isolation and ingress secret enforcement ([#378](https://github.com/natanayalo/code-agent/pull/378))

- Feat(sandbox): implement threat model and execution capability contracts (M28.5A) ([#377](https://github.com/natanayalo/code-agent/pull/377))

- Feat(orchestrator): prune node_outcomes from temporal state snapshots (m28.5b wave 3b.2) ([#376](https://github.com/natanayalo/code-agent/pull/376))

- Feat(orchestrator): implement wave 3b.1 relational merge markers and attempt rehydration ([#375](https://github.com/natanayalo/code-agent/pull/375))

- Feat(orchestrator): implement wave 3a plan reconstruction and pruning ([#374](https://github.com/natanayalo/code-agent/pull/374))

- Feat(orchestrator): complete M28.5B wave 2 temporal state reduction closeout ([#373](https://github.com/natanayalo/code-agent/pull/373))

- Feat(temporal): rehydrate timeline_events from db and prune from snapshots (M28.5B Wave 2) ([#372](https://github.com/natanayalo/code-agent/pull/372))

- Feat(temporal): prune progress_updates from intermediate snapshots and ensure terminal cleanup ([#371](https://github.com/natanayalo/code-agent/pull/371))

- Feat: isolate native agents in Docker ([#369](https://github.com/natanayalo/code-agent/pull/369))

- Feat: populate compact session decisions and risks ([#366](https://github.com/natanayalo/code-agent/pull/366))

- Feat: add M28 paired memory effectiveness baseline ([#365](https://github.com/natanayalo/code-agent/pull/365))

- Feat: implement M26 review comment repair polling and thread replies ([#364](https://github.com/natanayalo/code-agent/pull/364))

- Feat: restore python coverage target to 90 percent ([#362](https://github.com/natanayalo/code-agent/pull/362))

- Feat: add temporal reliability evidence foundation ([#348](https://github.com/natanayalo/code-agent/pull/348))

- Feat(dashboard): add execution status and recovery guidance ([#347](https://github.com/natanayalo/code-agent/pull/347))

- Feat: add dependency-aware execution readiness ([#346](https://github.com/natanayalo/code-agent/pull/346))

- Feat: add temporal repair completion loop ([#345](https://github.com/natanayalo/code-agent/pull/345))


### CI

- Ci: parallelize unit tests with xdist ([#391](https://github.com/natanayalo/code-agent/pull/391))


### Changed

- Clear the remaining dashboard dependency alerts ([#546](https://github.com/natanayalo/code-agent/pull/546))

- Add broker-side GitHub App installation token minting ([#527](https://github.com/natanayalo/code-agent/pull/527))

- Run post-run lint in the native Codex sandbox ([#525](https://github.com/natanayalo/code-agent/pull/525))

- Replace CI polling gh calls with GitHub REST requests ([#524](https://github.com/natanayalo/code-agent/pull/524))

- Refactor: unify broker-side GitHub credential resolution ([#519](https://github.com/natanayalo/code-agent/pull/519))

- Record managed Codex token and cache usage ([#512](https://github.com/natanayalo/code-agent/pull/512))

- Make pilot verification reproducible and retain stage evidence ([#517](https://github.com/natanayalo/code-agent/pull/517))

- Keep the documentation pilot on a clean path to Draft PR delivery ([#507](https://github.com/natanayalo/code-agent/pull/507))

- Run managed Codex read-only shell commands in Docker ([#506](https://github.com/natanayalo/code-agent/pull/506))

- Fix final response capture for managed read-only Codex scouts ([#504](https://github.com/natanayalo/code-agent/pull/504))

- Skip automatic dependency setup for read-only scouts ([#503](https://github.com/natanayalo/code-agent/pull/503))

- Connect managed Codex OAuth through renewable task leases ([#502](https://github.com/natanayalo/code-agent/pull/502))

- [M29] Add mutation cohort reconciliation gate ([#416](https://github.com/natanayalo/code-agent/pull/416))

- M29: publish Wave 4 investigation evidence ([#410](https://github.com/natanayalo/code-agent/pull/410))

- Docs: record M29 post-wave reliability decision ([#404](https://github.com/natanayalo/code-agent/pull/404))

- Build(deps-dev): bump undici from 7.28.0 to 7.29.1 in /dashboard ([#389](https://github.com/natanayalo/code-agent/pull/389))

- Build(deps-dev): bump js-yaml from 4.3.0 to 4.3.2 in /dashboard ([#388](https://github.com/natanayalo/code-agent/pull/388))

- Build(deps-dev): bump fast-uri from 3.1.4 to 3.1.7 in /dashboard ([#379](https://github.com/natanayalo/code-agent/pull/379))

- Build(deps-dev): bump browserslist from 4.28.2 to 4.28.9 in /dashboard ([#385](https://github.com/natanayalo/code-agent/pull/385))

- Build(deps): bump fastapi from 0.140.0 to 0.141.1 ([#351](https://github.com/natanayalo/code-agent/pull/351))

- Build(deps-dev): bump baseline-browser-mapping from 2.10.37 to 2.11.22 in /dashboard ([#387](https://github.com/natanayalo/code-agent/pull/387))

- Build(deps-dev): bump vitest from 4.1.5 to 4.1.11 in /dashboard ([#386](https://github.com/natanayalo/code-agent/pull/386))

- WIP: M28 real-worker effectiveness evidence framework ([#368](https://github.com/natanayalo/code-agent/pull/368))

- M25.6: publish pinned real-worker Temporal baseline ([#361](https://github.com/natanayalo/code-agent/pull/361))

- Refactor(db): remove legacy lease schema ([#341](https://github.com/natanayalo/code-agent/pull/341))

- Refactor: retire legacy task execution runtime ([#340](https://github.com/natanayalo/code-agent/pull/340))


### Dependencies

- Chore(deps): update uvicorn and pyyaml ([#544](https://github.com/natanayalo/code-agent/pull/544))

- Chore(deps-dev): bump vite from 8.3.5 to 8.4.4 in /dashboard ([#537](https://github.com/natanayalo/code-agent/pull/537))

- Chore(deps): bump fastapi and arize-phoenix-otel ([#495](https://github.com/natanayalo/code-agent/pull/495))

- Chore(deps-dev): bump cross-spawn from 7.0.6 to 7.1.2 in /dashboard ([#492](https://github.com/natanayalo/code-agent/pull/492))

- Chore(deps-dev): bump pytest from 9.1.1 to 9.2.0 ([#477](https://github.com/natanayalo/code-agent/pull/477))

- Chore(deps-dev): bump pytest-asyncio from 1.4.0 to 1.4.1.post1 ([#476](https://github.com/natanayalo/code-agent/pull/476))

- Chore(deps-dev): bump filelock from 4.2.1 to 4.3.0 ([#489](https://github.com/natanayalo/code-agent/pull/489))

- Chore(deps-dev): bump terser from 5.46.2 to 5.51.4 in /dashboard ([#491](https://github.com/natanayalo/code-agent/pull/491))

- Chore(deps): bump react-router and react-router-dom in /dashboard ([#488](https://github.com/natanayalo/code-agent/pull/488))

- Chore(deps): bump cryptography from 48.0.1 to 50.0.0 ([#355](https://github.com/natanayalo/code-agent/pull/355))

- Chore(deps-dev): bump brace-expansion in /dashboard ([#475](https://github.com/natanayalo/code-agent/pull/475))

- Chore(deps-dev): bump fast-uri from 3.1.7 to 3.1.9 in /dashboard ([#473](https://github.com/natanayalo/code-agent/pull/473))

- Chore(deps): bump serialize-javascript from 7.0.5 to 7.1.4 in /dashboard ([#472](https://github.com/natanayalo/code-agent/pull/472))

- Chore(deps): bump mako from 1.3.12 to 1.4.2 ([#474](https://github.com/natanayalo/code-agent/pull/474))

- Chore(deps): bump psycopg from 3.3.4 to 3.3.6 ([#397](https://github.com/natanayalo/code-agent/pull/397))

- Chore(deps-dev): bump filelock from 3.28.0 to 4.2.1 ([#439](https://github.com/natanayalo/code-agent/pull/439))

- Chore(deps): bump alembic from 1.18.5 to 1.20.1 ([#393](https://github.com/natanayalo/code-agent/pull/393))

- Chore(deps): bump sqlalchemy from 2.0.51 to 2.1.6 ([#396](https://github.com/natanayalo/code-agent/pull/396))

- Chore(deps): bump uvicorn from 0.51.0 to 0.54.0 ([#395](https://github.com/natanayalo/code-agent/pull/395))

- Chore(deps): bump urllib3 from 2.7.0 to 2.8.0 ([#415](https://github.com/natanayalo/code-agent/pull/415))

- Chore(deps): bump anyio from 4.13.0 to 4.14.2 ([#405](https://github.com/natanayalo/code-agent/pull/405))

- Chore(deps): bump pyjwt from 2.13.0 to 2.15.0 ([#413](https://github.com/natanayalo/code-agent/pull/413))

- Chore(deps): bump certifi from 2026.2.25 to 2026.10.18 ([#435](https://github.com/natanayalo/code-agent/pull/435))

- Chore(deps-dev): bump vite from 8.0.16 to 8.3.5 in /dashboard ([#427](https://github.com/natanayalo/code-agent/pull/427))

- Chore(deps-dev): bump virtualenv from 21.2.4 to 21.14.13 ([#431](https://github.com/natanayalo/code-agent/pull/431))

- Chore(deps-dev): bump undici from 7.29.1 to 7.30.1 in /dashboard ([#460](https://github.com/natanayalo/code-agent/pull/460))


### Documentation

- Docs: record Temporal gate and reliability evidence ([#543](https://github.com/natanayalo/code-agent/pull/543))

- Docs(bridge): record M32-5 live verification ([#500](https://github.com/natanayalo/code-agent/pull/500))

- Docs: sync M32-0 repository gate status after PR 430 splits ([#490](https://github.com/natanayalo/code-agent/pull/490))

- Docs: reconcile PR 430 ownership and preserved evidence (PR #430 split H) ([#486](https://github.com/natanayalo/code-agent/pull/486))

- Docs: plan m32 code agent bridge execution slices ([#471](https://github.com/natanayalo/code-agent/pull/471))

- Docs: mark M31-3 complete ([#464](https://github.com/natanayalo/code-agent/pull/464))

- Docs: reconcile M31 webhook delivery status ([#462](https://github.com/natanayalo/code-agent/pull/462))

- Docs: consolidate planning history and agent instructions ([#458](https://github.com/natanayalo/code-agent/pull/458))

- Docs: refresh M31 alert priorities ([#447](https://github.com/natanayalo/code-agent/pull/447))

- Docs: prioritize stale outbox alerts ([#445](https://github.com/natanayalo/code-agent/pull/445))

- Docs: reconcile M31 dashboard progress ([#443](https://github.com/natanayalo/code-agent/pull/443))

- Docs: define M29 feature mutation evaluation contract ([#411](https://github.com/natanayalo/code-agent/pull/411))

- Docs: publish M29 provider reliability threshold baseline ([#400](https://github.com/natanayalo/code-agent/pull/400))

- Docs: consolidate active project documentation ([#390](https://github.com/natanayalo/code-agent/pull/390))

- Docs(architecture): add M28.5B field-level state ownership contract and reduction plan ([#370](https://github.com/natanayalo/code-agent/pull/370))

- Docs: define execution architecture foundation ([#367](https://github.com/natanayalo/code-agent/pull/367))

- Docs: prioritize post-baseline milestones ([#349](https://github.com/natanayalo/code-agent/pull/349))

- Docs: reset roadmap for Temporal stabilization ([#344](https://github.com/natanayalo/code-agent/pull/344))


### Fixed

- Fix: align core docker-compose restart policies to unless-stopped ([#555](https://github.com/natanayalo/code-agent/pull/555))

- Fix: resolve 7 latent security, redaction, concurrency, and UI bugs ([#554](https://github.com/natanayalo/code-agent/pull/554))

- Fix: capture nested agy usage tokens, isolate policy overrides, and support local evaluator endpoints ([#552](https://github.com/natanayalo/code-agent/pull/552))

- Fix: harden worker reliability cost math, review handoff, and UI ([#548](https://github.com/natanayalo/code-agent/pull/548))

- Fix(deps): patch dashboard development dependencies ([#545](https://github.com/natanayalo/code-agent/pull/545))

- Fix: provision pip requirements for opted-in repositories ([#540](https://github.com/natanayalo/code-agent/pull/540))

- Fix: require GitHub App credentials for selected repositories ([#536](https://github.com/natanayalo/code-agent/pull/536))

- Fix(temporal): dead-letter missing terminal workflow commands and cap retries ([#535](https://github.com/natanayalo/code-agent/pull/535))

- Fix(orchestrator): improve verification gate, repair budget, worker timeouts, and dashboard DNS ([#534](https://github.com/natanayalo/code-agent/pull/534))

- Fix(dashboard): mobile-first UX polish and stale approval/PR state handling ([#530](https://github.com/natanayalo/code-agent/pull/530))

- Fix: update the default OpenRouter model to Claude Sonnet 4 ([#528](https://github.com/natanayalo/code-agent/pull/528))

- Fix: reuse draft PR branches and cap CI repairs per run ([#526](https://github.com/natanayalo/code-agent/pull/526))

- Fix: enable bounded review repair for actionable medium findings ([#523](https://github.com/natanayalo/code-agent/pull/523))

- Fix: account for elapsed runtime in the M29 watchdog publication test ([#520](https://github.com/natanayalo/code-agent/pull/520))

- Fix: use Codex review settings for verification ([#518](https://github.com/natanayalo/code-agent/pull/518))

- Fix(codex): relay authenticated Responses streams without a media header ([#505](https://github.com/natanayalo/code-agent/pull/505))

- Fix(scripts): support PowerShell 5.1 hex digest in m2_preservation.ps1 ([#499](https://github.com/natanayalo/code-agent/pull/499))

- Fix: terminate exhausted readiness leases before recovery (PR #430 split G) ([#485](https://github.com/natanayalo/code-agent/pull/485))

- Fix: reconcile GitHub redeliveries after worker metadata persists (PR #430 split F) ([#484](https://github.com/natanayalo/code-agent/pull/484))

- Fix: prevent delayed GitHub checks from regressing PR state (PR #430 split E) ([#483](https://github.com/natanayalo/code-agent/pull/483))

- Fix: bound signed GitHub ingress and pass deployment configuration ([#482](https://github.com/natanayalo/code-agent/pull/482))

- Fix: restrict Telegram ingress to approved private operators (PR #430 split C) ([#481](https://github.com/natanayalo/code-agent/pull/481))

- Fix: harden task credentials and legacy execution boundaries (PR #430 split B) ([#480](https://github.com/natanayalo/code-agent/pull/480))

- Fix: preserve deterministic M29 evaluation evidence ([#479](https://github.com/natanayalo/code-agent/pull/479))

- Fix: clean up namespaced sandbox containers ([#465](https://github.com/natanayalo/code-agent/pull/465))

- Fix(eval): run extractor stage smokes in isolated disposable db ([#429](https://github.com/natanayalo/code-agent/pull/429))

- Fix(orchestrator): ignore negated refactor instructions in task classification ([#382](https://github.com/natanayalo/code-agent/pull/382))

- Fix: require verification and broker delivery before completing tasks ([#383](https://github.com/natanayalo/code-agent/pull/383))

- Fix: restore AGY authentication in native task sandboxes ([#384](https://github.com/natanayalo/code-agent/pull/384))

- Fix(dashboard): update react-router-dom and lockfile for Dependabot security advisories ([#343](https://github.com/natanayalo/code-agent/pull/343))

- Fix: harden Temporal interaction and worker shutdown ([#342](https://github.com/natanayalo/code-agent/pull/342))

- Fix: heartbeat Temporal verification activity ([#339](https://github.com/natanayalo/code-agent/pull/339))


### Maintenance

- Chore(worker): bump Antigravity CLI to 1.5.30 ([#533](https://github.com/natanayalo/code-agent/pull/533))

- Chore: update default M29 neutral evaluator to local Ollama qwen2.5-coder ([#432](https://github.com/natanayalo/code-agent/pull/432))


### Testing

- Test: isolate stub workers from provider readiness ([#449](https://github.com/natanayalo/code-agent/pull/449))

## m25.3-temporal-cutover-20260726T213001Z - 2026-07-26

### Added

- Feat: cut over task submissions to Temporal ([#323](https://github.com/natanayalo/code-agent/pull/323))

- Feat: add orchestration runtime observability ([#322](https://github.com/natanayalo/code-agent/pull/322))

- Feat: add bounded Temporal DAG fan-out ([#320](https://github.com/natanayalo/code-agent/pull/320))

- Feat: add Temporal one-node-wave orchestration ([#319](https://github.com/natanayalo/code-agent/pull/319))

- Feat: add durable node activity persistence ([#318](https://github.com/natanayalo/code-agent/pull/318))

- Feat: add M25 DAG fan-out metadata contracts ([#317](https://github.com/natanayalo/code-agent/pull/317))

- Feat: consolidate temporal task execution runtime ([#316](https://github.com/natanayalo/code-agent/pull/316))

- Feat: add durable DAG reliability gate ([#312](https://github.com/natanayalo/code-agent/pull/312))

- Feat: add sequential decomposed task DAG execution ([#311](https://github.com/natanayalo/code-agent/pull/311))

- Feat: add behavior reliability evaluation and approval cleanup ([#310](https://github.com/natanayalo/code-agent/pull/310))

- Feat: add advisory repository memory profile ([#308](https://github.com/natanayalo/code-agent/pull/308))

- Feat: implement read-side memory gate to score and filter loaded memory entries ([#307](https://github.com/natanayalo/code-agent/pull/307))

- Feat: implement deterministic memory extraction evaluation harness and harden extraction rules ([#306](https://github.com/natanayalo/code-agent/pull/306))

- Feat: M23 Episodic Memory - Deterministic Verification Gating ([#304](https://github.com/natanayalo/code-agent/pull/304))

- Feat: M23 Episodic Memory - Deterministic Verification Gating ([#303](https://github.com/natanayalo/code-agent/pull/303))

- Feat: expose memory observation admission visibility ([#299](https://github.com/natanayalo/code-agent/pull/299))

- Feat: add memory admission spike ([#297](https://github.com/natanayalo/code-agent/pull/297))

- Feat: add reviewable memory retrieval corpus ([#296](https://github.com/natanayalo/code-agent/pull/296))

- Feat: add memory retrieval evaluation ([#295](https://github.com/natanayalo/code-agent/pull/295))

- Feat: add memory full-text search visibility ([#294](https://github.com/natanayalo/code-agent/pull/294))

- Feat: wire memory load and persistence ([#293](https://github.com/natanayalo/code-agent/pull/293))

- Feat: implement Milestone 22 dynamic performance-based worker routing ([#292](https://github.com/natanayalo/code-agent/pull/292))

- Feat: integrate WorkerFacade to centralize worker routing ([#290](https://github.com/natanayalo/code-agent/pull/290))

- Feat: rollout M20.7 frozen evaluation suite ([#289](https://github.com/natanayalo/code-agent/pull/289))

- Feat: implement M20.5 repo validation profiles and repo url lockdown ([#287](https://github.com/natanayalo/code-agent/pull/287))

- Feat: add human interactions pending API and inbox UI data ([#279](https://github.com/natanayalo/code-agent/pull/279))

- Feat: implement execution plan spine for M20.2 ([#277](https://github.com/natanayalo/code-agent/pull/277))

- Feat: retain runtime manifest in worker_runs ([#276](https://github.com/natanayalo/code-agent/pull/276))

- Feat(evaluation): introduce M20.0 reliability metrics and reporting ([#275](https://github.com/natanayalo/code-agent/pull/275))

- Feat: implement deep scout chaining architecture ([#266](https://github.com/natanayalo/code-agent/pull/266))

- Feat: implement Repo and Research Scout mode metadata (T-203) ([#265](https://github.com/natanayalo/code-agent/pull/265))

- Feat: add structured Scout trigger parameters and repo allowlist (T-201) ([#263](https://github.com/natanayalo/code-agent/pull/263))

- Feat: skip change-oriented reviews for read-only tasks (T-200) ([#262](https://github.com/natanayalo/code-agent/pull/262))

- Feat: remove Gemini CLI defaults and migrate to Antigravity (T-211) ([#260](https://github.com/natanayalo/code-agent/pull/260))

- Feat: coerce legacy gemini worker types to antigravity ([#259](https://github.com/natanayalo/code-agent/pull/259))

- Feat(ui): format worker labels for antigravity migration [T-210] ([#258](https://github.com/natanayalo/code-agent/pull/258))

- Feat: add Docker Antigravity support using official install mechanisms ([#254](https://github.com/natanayalo/code-agent/pull/254))

- Feat: add Antigravity native CLI adapter ([#253](https://github.com/natanayalo/code-agent/pull/253))

- Feat: rename worker identity to antigravity ([#252](https://github.com/natanayalo/code-agent/pull/252))

- Feat: add dashboard trigger actions ([#250](https://github.com/natanayalo/code-agent/pull/250))

- Feat: add reflection improvement review queue ([#249](https://github.com/natanayalo/code-agent/pull/249))

- Feat: add llm improvement proposal scoring ([#248](https://github.com/natanayalo/code-agent/pull/248))

- Feat: generate scored improvement proposals ([#247](https://github.com/natanayalo/code-agent/pull/247))

- Feat: capture execution friction from worker runtime (T-194) ([#237](https://github.com/natanayalo/code-agent/pull/237))

- Feat: implement scout vs reflection proposal distinction (T-193) ([#236](https://github.com/natanayalo/code-agent/pull/236))

- Feat: define reflection and improvement schemas (T-192) ([#235](https://github.com/natanayalo/code-agent/pull/235))

- Feat: implement schedule and idle time trigger sources for scout mode ([#234](https://github.com/natanayalo/code-agent/pull/234))

- Feat(proposals): complete T-190 Idea Inbox Page ([#227](https://github.com/natanayalo/code-agent/pull/227))

- Feat: Route Scout output to Review Inbox Proposals ([#226](https://github.com/natanayalo/code-agent/pull/226))

- Feat: implement idea inbox / proposal store (T-188) ([#224](https://github.com/natanayalo/code-agent/pull/224))

- Feat: implement read-mostly sandbox policy (T-187) ([#223](https://github.com/natanayalo/code-agent/pull/223))

- Feat: implement scout mode task lane and bounds (T-186) ([#222](https://github.com/natanayalo/code-agent/pull/222))

- Feat: orchestrator delivery node refactor & strict git enforcement ([#220](https://github.com/natanayalo/code-agent/pull/220))

- Feat: optimize discovery latency and brain-router fallback (T-177) ([#216](https://github.com/natanayalo/code-agent/pull/216))

- Feat: standardise tracing spans and fix e2e QA ([#214](https://github.com/natanayalo/code-agent/pull/214))

- Feat: implement snapshot retries for orchestrator workspace runs ([#213](https://github.com/natanayalo/code-agent/pull/213))

- Feat: add goal-prompt-creator skill and regression tests ([#202](https://github.com/natanayalo/code-agent/pull/202))

- Feat(db): add environment, workspace and task spec migrations ([#197](https://github.com/natanayalo/code-agent/pull/197))

- Feat(sandbox): enhance container and workspace lifecycle execution ([#198](https://github.com/natanayalo/code-agent/pull/198))

- Feat(workers): update cli workers and native agent runner execution ([#199](https://github.com/natanayalo/code-agent/pull/199))

- Feat(orchestrator): refactor graph, brain and provisioning execution ([#200](https://github.com/natanayalo/code-agent/pull/200))

- Feat(api): wire up orchestrator, endpoints and observability ([#201](https://github.com/natanayalo/code-agent/pull/201))

- Feat: refactor orchestrator graph into modular nodes and implement ve… ([#188](https://github.com/natanayalo/code-agent/pull/188))

- Feat: propagate task and session metadata throughout worker execution… ([#185](https://github.com/natanayalo/code-agent/pull/185))

- Feat: add infra-failure detection to NativeAgentRunner (T-175) ([#182](https://github.com/natanayalo/code-agent/pull/182))

- Feat: stabilize deterministic verification pipeline and harden shell worker ([#180](https://github.com/natanayalo/code-agent/pull/180))

- Feat: simplify native-agent prompts and enforce delivery_mode (T-173) ([#179](https://github.com/natanayalo/code-agent/pull/179))

- Feat: implement tracing guardrails for native agent runs (T-170) ([#176](https://github.com/natanayalo/code-agent/pull/176))

- Feat: stabilize dashboard interaction and cancel controls in task detail ([#175](https://github.com/natanayalo/code-agent/pull/175))

- Feat: harden task cancellation semantics (T-165) ([#173](https://github.com/natanayalo/code-agent/pull/173))

- Feat: T-164 native runner contract repair and normalization ([#172](https://github.com/natanayalo/code-agent/pull/172))

- Feat: add brain-guided retry and verifier acceptance clamps (T-163) ([#170](https://github.com/natanayalo/code-agent/pull/170))

- Feat: hard-deprecate codex/gemini tool-loop defaults and add explicit legacy opt-in ([#169](https://github.com/natanayalo/code-agent/pull/169))

- Feat: surface native run observability in task detail ([#168](https://github.com/natanayalo/code-agent/pull/168))

- Feat: implement async model-backed orchestrator brain for task enrichment ([#167](https://github.com/natanayalo/code-agent/pull/167))

- Feat: add clamp-governed native planner route recommendations ([#166](https://github.com/natanayalo/code-agent/pull/166))

- Feat: add feature-flagged orchestrator brain task-spec enrichment ([#165](https://github.com/natanayalo/code-agent/pull/165))

- Feat: add bounded verifier repair handoff after failed verification ([#164](https://github.com/natanayalo/code-agent/pull/164))

- Feat: add baseline independent verifier execution stage (T-158) ([#163](https://github.com/natanayalo/code-agent/pull/163))

- Feat: gate clarification-required tasks before dispatch (T-157) ([#162](https://github.com/natanayalo/code-agent/pull/162))

- Feat: add Gemini native-agent execution mode ([#161](https://github.com/natanayalo/code-agent/pull/161))

- Feat: add Codex native runtime-mode execution path (T-155) ([#160](https://github.com/natanayalo/code-agent/pull/160))

- Feat: add native agent runner abstraction (T-154) ([#159](https://github.com/natanayalo/code-agent/pull/159))

- Feat: expose worker profile/runtime metadata for profiled tasks ([#158](https://github.com/natanayalo/code-agent/pull/158))

- Feat: add worker profile and runtime metadata persistence ([#156](https://github.com/natanayalo/code-agent/pull/156))

- Feat: add profile-aware worker routing selection ([#155](https://github.com/natanayalo/code-agent/pull/155))

- Feat: add worker runtime profile contract models ([#154](https://github.com/natanayalo/code-agent/pull/154))

- Feat: connect persisted trace metadata to dashboard UI (T-152) ([#153](https://github.com/natanayalo/code-agent/pull/153))

- Feat: Enhanced Observability with Manual Spans (T-151) ([#152](https://github.com/natanayalo/code-agent/pull/152))

- Feat: migrate observability bootstrap to phoenix.otel.register() ([#147](https://github.com/natanayalo/code-agent/pull/147))

- Feat: add phoenix OSS + OpenInference tracing bootstrap (T-150) ([#145](https://github.com/natanayalo/code-agent/pull/145))

- Feat: add trace observability to task detail UI (T-153) ([#143](https://github.com/natanayalo/code-agent/pull/143))

- Feat(api,dashboard): implement API & UI for Tool Inventory and Sandbox status ([#142](https://github.com/natanayalo/code-agent/pull/142))

- Feat: add knowledge base API and dashboard manager (T-144) ([#141](https://github.com/natanayalo/code-agent/pull/141))

- Feat: expose session working context in API and dashboard ([#140](https://github.com/natanayalo/code-agent/pull/140))

- Feat: robust task approval persistence and operator UI ([#139](https://github.com/natanayalo/code-agent/pull/139))

- Feat: add replay with overrides modal to dashboard ([#138](https://github.com/natanayalo/code-agent/pull/138))

- Feat: add task detail timeline/logs/artifacts view (T-138) ([#137](https://github.com/natanayalo/code-agent/pull/137))

- Feat: show TaskSpec and pending interactions in dashboard task detail/inbox ([#136](https://github.com/natanayalo/code-agent/pull/136))

- Feat: map TaskSpec clarification/permission into HumanInteraction records ([#135](https://github.com/natanayalo/code-agent/pull/135))

- Feat: add HumanInteraction model (T-147) ([#134](https://github.com/natanayalo/code-agent/pull/134))

- Feat: add TaskSpec foundation ([#133](https://github.com/natanayalo/code-agent/pull/133))

- Feat: implement dashboard routing and pages for Sessions/Metrics (T-137) ([#132](https://github.com/natanayalo/code-agent/pull/132))

- Feat(auth): secure HttpOnly cookie authentication for dashboard ([#123](https://github.com/natanayalo/code-agent/pull/123))

- Feat: implement task replay control (unchanged) ([#122](https://github.com/natanayalo/code-agent/pull/122))

- Feat: implement approval/rejection UI components in dashboard (T-134) ([#121](https://github.com/natanayalo/code-agent/pull/121))

- Feat(dashboard): add CI and comprehensive tests ([#120](https://github.com/natanayalo/code-agent/pull/120))

- Feat: implement core dashboard layout and task status board (T-132) ([#119](https://github.com/natanayalo/code-agent/pull/119))

- Feat: implement API endpoints for task/session listing and detailed view ([#118](https://github.com/natanayalo/code-agent/pull/118))

- Feat(dashboard): design PWA architecture and initialize project ([#114](https://github.com/natanayalo/code-agent/pull/114))

- Feat: add flagged role-native messaging slice for OpenRouter adapter (T-128) ([#110](https://github.com/natanayalo/code-agent/pull/110))

- Feat: centralize runtime adapter tool guidance ([#109](https://github.com/natanayalo/code-agent/pull/109))

- Feat: T-123 shared adapter prompt override for review-mode ([#104](https://github.com/natanayalo/code-agent/pull/104))

- Feat: extend frozen eval harness for reviewer quality ([#103](https://github.com/natanayalo/code-agent/pull/103))

- Feat: add bounded independent-review repair handoff loop ([#102](https://github.com/natanayalo/code-agent/pull/102))

- Feat: add independent reviewer finding suppression and gating ([#101](https://github.com/natanayalo/code-agent/pull/101))

- Feat: implement independent reviewer stage and persistence ([#100](https://github.com/natanayalo/code-agent/pull/100))

- Feat: add review-specific prompt assembly for self-review ([#99](https://github.com/natanayalo/code-agent/pull/99))

- Feat: add targeted reviewer context packet for self-review (T-115) ([#98](https://github.com/natanayalo/code-agent/pull/98))

- Feat: add context-window preflight guard to cli runtime ([#96](https://github.com/natanayalo/code-agent/pull/96))

- Feat: add bounded worker self-review backstop ([#95](https://github.com/natanayalo/code-agent/pull/95))

- Feat: add shared review result schema and persistence ([#94](https://github.com/natanayalo/code-agent/pull/94))

- Feat: add structured failure taxonomy for routing and recovery ([#93](https://github.com/natanayalo/code-agent/pull/93))

- Feat: add deterministic context condenser to CLI runtime ([#92](https://github.com/natanayalo/code-agent/pull/92))

- Feat: parallelize frozen-suite evaluation execution ([#90](https://github.com/natanayalo/code-agent/pull/90))

- Feat: migrate frozen suite payload validation to pydantic ([#89](https://github.com/natanayalo/code-agent/pull/89))

- Feat: add frozen evaluation harness with orchestrator runner ([#82](https://github.com/natanayalo/code-agent/pull/82))

- Feat(workers): add shared post-run lint/format step ([#81](https://github.com/natanayalo/code-agent/pull/81))

- Feat(retention): add run expiry and align workspace root handling ([#80](https://github.com/natanayalo/code-agent/pull/80))

- Feat: add runtime quotas and unattended budget defaults ([#78](https://github.com/natanayalo/code-agent/pull/78))

- Feat: implement secret scoping for sandbox hardening (T-100) ([#75](https://github.com/natanayalo/code-agent/pull/75))

- Feat: implement operational metrics (T-092) ([#74](https://github.com/natanayalo/code-agent/pull/74))

- Feat: implement task replay mechanism (T-091) ([#73](https://github.com/natanayalo/code-agent/pull/73))

- Feat: add task timeline tracking and persistence (T-090) ([#72](https://github.com/natanayalo/code-agent/pull/72))

- Feat: add paused-task approval decision endpoint ([#71](https://github.com/natanayalo/code-agent/pull/71))

- Feat(runtime): production-like split api/worker runtime and approval persistence hardening ([#70](https://github.com/natanayalo/code-agent/pull/70))

- Feat(prompt): inject bounded build and CI repo context ([#64](https://github.com/natanayalo/code-agent/pull/64))

- Feat(tools): add structured file editing and search tools ([#63](https://github.com/natanayalo/code-agent/pull/63))

- Feat: inject .agents workspace guidance into worker prompts ([#62](https://github.com/natanayalo/code-agent/pull/62))

- Feat(tools): add browser search wrapper ([#61](https://github.com/natanayalo/code-agent/pull/61))

- Feat(tools): add structured GitHub wrapper ([#60](https://github.com/natanayalo/code-agent/pull/60))

- Feat: add execute_git utility wrapper ([#57](https://github.com/natanayalo/code-agent/pull/57))

- Feat: add shared outbound notifier clients ([#51](https://github.com/natanayalo/code-agent/pull/51))

- Feat: add milestone 10 progress replies and dedupe ([#50](https://github.com/natanayalo/code-agent/pull/50))

- Feat(telegram): T-051 add Telegram webhook adapter mapping Updates to… ([#49](https://github.com/natanayalo/code-agent/pull/49))

- Feat(webhook): T-050 add generic webhook adapter translating JSON pay… ([#48](https://github.com/natanayalo/code-agent/pull/48))

- Feat(orchestrator): T-071 routing heuristics + T-072 manual override ([#47](https://github.com/natanayalo/code-agent/pull/47))

- Feat: add GeminiCliWorker and GeminiCliRuntimeAdapter as second worke… ([#46](https://github.com/natanayalo/code-agent/pull/46))

- Feat: add structured worker run observability ([#45](https://github.com/natanayalo/code-agent/pull/45))

- Feat: implement skeptical memory schema and session state ([#42](https://github.com/natanayalo/code-agent/pull/42))

- Feat(sandbox): harden execution boundary and auditability (T-054) ([#40](https://github.com/natanayalo/code-agent/pull/40))

- Feat: T-055 add constrained verifier stage to orchestrator ([#39](https://github.com/natanayalo/code-agent/pull/39))

- Feat: implement richer worker timeout diagnostics for T-042 ([#38](https://github.com/natanayalo/code-agent/pull/38))

- Feat(orchestrator): add permission escalation pause/resume edge ([#37](https://github.com/natanayalo/code-agent/pull/37))

- Feat: implement codex exec cli adapter and task service wiring ([#36](https://github.com/natanayalo/code-agent/pull/36))

- Feat: implement T-044 task submission and status API ([#35](https://github.com/natanayalo/code-agent/pull/35))

- Feat: add orchestrator worker timeout envelope ([#34](https://github.com/natanayalo/code-agent/pull/34))

- Feat: add cli runtime permission and budget guards ([#33](https://github.com/natanayalo/code-agent/pull/33))

- Feat: add explicit tool registry for cli runtime ([#32](https://github.com/natanayalo/code-agent/pull/32))

- Feat: add shared cli runtime scaffold ([#31](https://github.com/natanayalo/code-agent/pull/31))

- Feat: add structured worker prompt builder ([#28](https://github.com/natanayalo/code-agent/pull/28))

- Feat: add persistent sandbox shell sessions ([#26](https://github.com/natanayalo/code-agent/pull/26))

- Feat: add initial codex worker adapter ([#23](https://github.com/natanayalo/code-agent/pull/23))

- Feat: define shared worker interface ([#22](https://github.com/natanayalo/code-agent/pull/22))

- Feat: add sandbox artifact capture ([#20](https://github.com/natanayalo/code-agent/pull/20))

- Feat(sandbox): implement T-030 per-task workspace manager and lifecyc… ([#17](https://github.com/natanayalo/code-agent/pull/17))

- Feat: add orchestrator checkpoint persistence ([#15](https://github.com/natanayalo/code-agent/pull/15))

- Feat: normalize persistence enums and constrained fields ([#14](https://github.com/natanayalo/code-agent/pull/14))

- Feat: add langgraph workflow skeleton ([#13](https://github.com/natanayalo/code-agent/pull/13))

- Feat: add orchestrator state schema ([#12](https://github.com/natanayalo/code-agent/pull/12))

- Feat: add sqlalchemy repository layer ([#11](https://github.com/natanayalo/code-agent/pull/11))

- Feat: add local docker infrastructure ([#5](https://github.com/natanayalo/code-agent/pull/5))


### CI

- Ci: skip changelog-only validation runs ([#245](https://github.com/natanayalo/code-agent/pull/245))

- Ci: use deploy key for changelog push ([#244](https://github.com/natanayalo/code-agent/pull/244))

- Ci: commit generated changelog updates ([#243](https://github.com/natanayalo/code-agent/pull/243))

- Ci: split unit coverage and tighten pre-commit imports ([#157](https://github.com/natanayalo/code-agent/pull/157))


### Changed

- Build(deps-dev): bump js-yaml from 4.2.0 to 4.3.0 in /dashboard ([#338](https://github.com/natanayalo/code-agent/pull/338))

- Build(deps-dev): bump postcss from 8.5.15 to 8.5.23 in /dashboard ([#337](https://github.com/natanayalo/code-agent/pull/337))

- Build(deps): bump openai from 2.45.0 to 2.48.0 ([#336](https://github.com/natanayalo/code-agent/pull/336))

- Build(deps): bump langchain-core from 1.4.9 to 1.5.1 ([#335](https://github.com/natanayalo/code-agent/pull/335))

- Build(deps): bump fastapi from 0.139.0 to 0.140.0 ([#334](https://github.com/natanayalo/code-agent/pull/334))

- Build(deps-dev): bump pre-commit from 4.6.0 to 4.6.1 ([#333](https://github.com/natanayalo/code-agent/pull/333))

- Build(deps): bump actions/setup-python from 6 to 7 ([#332](https://github.com/natanayalo/code-agent/pull/332))

- Build(deps-dev): bump fast-uri from 3.1.2 to 3.1.4 in /dashboard ([#331](https://github.com/natanayalo/code-agent/pull/331))

- Build(deps): bump actions/setup-node from 6 to 7 ([#324](https://github.com/natanayalo/code-agent/pull/324))

- Build(deps): bump langchain-core from 1.4.8 to 1.4.9 ([#314](https://github.com/natanayalo/code-agent/pull/314))

- Build(deps): bump openai from 2.44.0 to 2.45.0 ([#315](https://github.com/natanayalo/code-agent/pull/315))

- Build(deps): bump langgraph from 1.2.8 to 1.2.9 ([#313](https://github.com/natanayalo/code-agent/pull/313))

- Build(deps): bump fastapi from 0.138.2 to 0.139.0 ([#302](https://github.com/natanayalo/code-agent/pull/302))

- Build(deps): bump langgraph from 1.2.6 to 1.2.8 ([#301](https://github.com/natanayalo/code-agent/pull/301))

- Build(deps): bump uvicorn from 0.49.0 to 0.51.0 ([#300](https://github.com/natanayalo/code-agent/pull/300))

- [codex] Add memory observations ([#298](https://github.com/natanayalo/code-agent/pull/298))

- Refactor: extract RuntimeExecutor and SandboxSessionAdapter to clean up CLI workers ([#291](https://github.com/natanayalo/code-agent/pull/291))

- [codex] add GitHub CI repair loop ([#288](https://github.com/natanayalo/code-agent/pull/288))

- [codex] add worker registry backpressure ([#280](https://github.com/natanayalo/code-agent/pull/280))

- Docs/m20.2 completed ([#278](https://github.com/natanayalo/code-agent/pull/278))

- [codex] Add runtime operating contract ([#274](https://github.com/natanayalo/code-agent/pull/274))

- Feat: add task-type prompt overlays for Scout modes (T-202) ([#264](https://github.com/natanayalo/code-agent/pull/264))

- [codex] Add dashboard QA skill and polish edge states ([#251](https://github.com/natanayalo/code-agent/pull/251))

- Feat/trigger sources t 191 ([#233](https://github.com/natanayalo/code-agent/pull/233))

- Refactor: reduce python size-check waivers for workers and orchestrator ([#212](https://github.com/natanayalo/code-agent/pull/212))

- Refactor: reduce python size-check waivers for workers and orchestrator ([#212](https://github.com/natanayalo/code-agent/pull/212))

- Refactor: systematically extract methods to satisfy file and function size limits ([#206](https://github.com/natanayalo/code-agent/pull/206))

- Refactor: reduce python size-check waivers ([#205](https://github.com/natanayalo/code-agent/pull/205))

- Refactor: enforce python code size limits by splitting large files ([#204](https://github.com/natanayalo/code-agent/pull/204))

- Task/t 172 codex sandbox alignment ([#177](https://github.com/natanayalo/code-agent/pull/177))

- Fix dashboard security vulnerabilities ([#117](https://github.com/natanayalo/code-agent/pull/117))

- Implement worker routing policy and stall-aware runtime stop reasons ([#112](https://github.com/natanayalo/code-agent/pull/112))

- Harden CLI runtime adapter behavior and tune execution budgets ([#111](https://github.com/natanayalo/code-agent/pull/111))

- T-126: Decompose CLI worker _run_sync into focused phases ([#108](https://github.com/natanayalo/code-agent/pull/108))

- Refactor: extract shared self-review + fix-loop coordinator ([#107](https://github.com/natanayalo/code-agent/pull/107))

- T-124: extract shared changed-files + post-run lint helper ([#105](https://github.com/natanayalo/code-agent/pull/105))

- T-073: add OpenRouter API client adapter ([#97](https://github.com/natanayalo/code-agent/pull/97))

- [codex] Add complex-task planning step before worker dispatch ([#91](https://github.com/natanayalo/code-agent/pull/91))

- T-120: convert frozen eval harness to async runner protocol ([#88](https://github.com/natanayalo/code-agent/pull/88))

- Resolve security alerts and migrate to Poetry 2.0 ([#83](https://github.com/natanayalo/code-agent/pull/83))

- Refine reviewer backlog sequencing ([#79](https://github.com/natanayalo/code-agent/pull/79))

- T-101 slice 1: enforce canonical permission escalation classes ([#77](https://github.com/natanayalo/code-agent/pull/77))

- [codex] add MCP-ready tool client abstraction ([#56](https://github.com/natanayalo/code-agent/pull/56))

- [codex] add API authentication for inbound routes ([#55](https://github.com/natanayalo/code-agent/pull/55))

- [codex] harden callback SSRF validation ([#53](https://github.com/natanayalo/code-agent/pull/53))

- [codex] isolate parallel progress notifier delivery ([#52](https://github.com/natanayalo/code-agent/pull/52))

- Codex/t 022 approval interrupt node ([#16](https://github.com/natanayalo/code-agent/pull/16))

- Codex/t 010 db models ([#6](https://github.com/natanayalo/code-agent/pull/6))

- Add health and readiness endpoints ([#3](https://github.com/natanayalo/code-agent/pull/3))

- Add initial coding-agent docs and repo guidance ([#1](https://github.com/natanayalo/code-agent/pull/1))


### Dependencies

- Chore(deps): bump openai from 2.43.0 to 2.44.0 ([#285](https://github.com/natanayalo/code-agent/pull/285))

- Chore(deps): bump alembic from 1.18.4 to 1.18.5 ([#284](https://github.com/natanayalo/code-agent/pull/284))

- Chore(deps): bump fastapi from 0.138.0 to 0.138.2 ([#283](https://github.com/natanayalo/code-agent/pull/283))

- Chore(deps-dev): bump pytest from 9.1.0 to 9.1.1 ([#282](https://github.com/natanayalo/code-agent/pull/282))

- Chore(deps): bump actions/cache from 5 to 6 ([#281](https://github.com/natanayalo/code-agent/pull/281))

- Chore(deps): bump openai from 2.41.1 to 2.43.0 ([#273](https://github.com/natanayalo/code-agent/pull/273))

- Chore(deps): bump fastapi from 0.137.0 to 0.138.0 ([#272](https://github.com/natanayalo/code-agent/pull/272))

- Chore(deps): bump langchain-core from 1.4.7 to 1.4.8 ([#271](https://github.com/natanayalo/code-agent/pull/271))

- Chore(deps): bump sqlalchemy from 2.0.50 to 2.0.51 ([#270](https://github.com/natanayalo/code-agent/pull/270))

- Chore(deps): bump langgraph from 1.2.4 to 1.2.6 ([#269](https://github.com/natanayalo/code-agent/pull/269))

- Chore(deps): bump actions/checkout from 6 to 7 ([#268](https://github.com/natanayalo/code-agent/pull/268))

- Chore(deps): bump langsmith from 0.8.4 to 0.8.18 ([#257](https://github.com/natanayalo/code-agent/pull/257))

- Chore(deps-dev): bump undici from 7.25.0 to 7.28.0 in /dashboard ([#255](https://github.com/natanayalo/code-agent/pull/255))

- Chore(deps): bump cryptography from 46.0.7 to 48.0.1 ([#241](https://github.com/natanayalo/code-agent/pull/241))

- Chore(deps): bump starlette from 1.2.1 to 1.3.1 ([#240](https://github.com/natanayalo/code-agent/pull/240))

- Chore(deps-dev): bump js-yaml from 4.1.1 to 4.2.0 in /dashboard ([#239](https://github.com/natanayalo/code-agent/pull/239))

- Chore(deps): bump langgraph-checkpoint from 4.1.0 to 4.1.1 ([#232](https://github.com/natanayalo/code-agent/pull/232))

- Chore(deps): bump langchain-core from 1.4.1 to 1.4.7 ([#231](https://github.com/natanayalo/code-agent/pull/231))

- Chore(deps): bump fastapi from 0.136.1 to 0.137.0 ([#229](https://github.com/natanayalo/code-agent/pull/229))

- Chore(deps-dev): bump pytest from 9.0.3 to 9.1.0 ([#230](https://github.com/natanayalo/code-agent/pull/230))

- Chore(deps): bump openai from 2.41.0 to 2.41.1 ([#228](https://github.com/natanayalo/code-agent/pull/228))

- Chore(deps): bump esbuild, @vitejs/plugin-react, vite and vite-plugin-pwa in /dashboard ([#219](https://github.com/natanayalo/code-agent/pull/219))

- Chore(deps): bump langgraph from 1.1.10 to 1.2.4 ([#211](https://github.com/natanayalo/code-agent/pull/211))

- Chore(deps): bump langgraph-checkpoint-sqlite from 3.0.3 to 3.1.0 ([#210](https://github.com/natanayalo/code-agent/pull/210))

- Chore(deps): bump sqlalchemy from 2.0.49 to 2.0.50 ([#209](https://github.com/natanayalo/code-agent/pull/209))

- Chore(deps-dev): bump pytest-asyncio from 1.3.0 to 1.4.0 ([#208](https://github.com/natanayalo/code-agent/pull/208))

- Chore(deps): bump pyjwt from 2.12.1 to 2.13.0 ([#207](https://github.com/natanayalo/code-agent/pull/207))

- Chore(deps): bump starlette from 1.0.0 to 1.0.1 ([#196](https://github.com/natanayalo/code-agent/pull/196))

- Chore(deps): bump react-router and react-router-dom in /dashboard ([#195](https://github.com/natanayalo/code-agent/pull/195))

- Chore(deps): bump idna from 3.11 to 3.15 ([#194](https://github.com/natanayalo/code-agent/pull/194))

- Chore(deps): bump uvicorn from 0.46.0 to 0.49.0 ([#193](https://github.com/natanayalo/code-agent/pull/193))

- Chore(deps): bump openai from 2.36.0 to 2.41.0 ([#192](https://github.com/natanayalo/code-agent/pull/192))

- Chore(deps): bump langchain-core from 1.3.3 to 1.4.1 ([#191](https://github.com/natanayalo/code-agent/pull/191))

- Chore(deps): bump langgraph-checkpoint from 4.0.3 to 4.1.0 ([#190](https://github.com/natanayalo/code-agent/pull/190))

- Chore(deps): bump langsmith from 0.7.32 to 0.8.0 ([#189](https://github.com/natanayalo/code-agent/pull/189))

- Chore(deps): bump urllib3 from 2.6.3 to 2.7.0 ([#187](https://github.com/natanayalo/code-agent/pull/187))

- Chore(deps): bump openai from 2.33.0 to 2.36.0 ([#186](https://github.com/natanayalo/code-agent/pull/186))

- Chore(deps): bump langchain-core from 1.3.2 to 1.3.3 ([#184](https://github.com/natanayalo/code-agent/pull/184))

- Chore(deps-dev): bump @babel/plugin-transform-modules-systemjs from 7.29.0 to 7.29.4 in /dashboard ([#183](https://github.com/natanayalo/code-agent/pull/183))

- Chore(deps-dev): bump fast-uri from 3.1.0 to 3.1.2 in /dashboard ([#181](https://github.com/natanayalo/code-agent/pull/181))

- Chore(deps): bump mako from 1.3.11 to 1.3.12 ([#178](https://github.com/natanayalo/code-agent/pull/178))

- Chore(deps): bump openai from 2.32.0 to 2.33.0 ([#151](https://github.com/natanayalo/code-agent/pull/151))

- Chore(deps): bump langgraph from 1.1.9 to 1.1.10 ([#150](https://github.com/natanayalo/code-agent/pull/150))

- Chore(deps): bump langgraph-checkpoint from 4.0.2 to 4.0.3 ([#149](https://github.com/natanayalo/code-agent/pull/149))

- Chore(deps): bump psycopg from 3.3.3 to 3.3.4 ([#148](https://github.com/natanayalo/code-agent/pull/148))

- Chore(deps-dev): bump pre-commit from 4.5.1 to 4.6.0 ([#130](https://github.com/natanayalo/code-agent/pull/130))

- Chore(deps): bump langgraph from 1.1.8 to 1.1.9 ([#129](https://github.com/natanayalo/code-agent/pull/129))

- Chore(deps): bump langchain-core from 1.3.0 to 1.3.2 ([#128](https://github.com/natanayalo/code-agent/pull/128))

- Chore(deps): bump fastapi from 0.136.0 to 0.136.1 ([#127](https://github.com/natanayalo/code-agent/pull/127))

- Chore(deps): bump uvicorn from 0.44.0 to 0.46.0 ([#126](https://github.com/natanayalo/code-agent/pull/126))

- Chore(deps): bump actions/setup-node from 4 to 6 ([#125](https://github.com/natanayalo/code-agent/pull/125))

- Chore(deps): bump actions/checkout from 4 to 6 ([#124](https://github.com/natanayalo/code-agent/pull/124))

- Chore(deps): bump esbuild, vite and vite-plugin-pwa in /dashboard ([#115](https://github.com/natanayalo/code-agent/pull/115))

- Chore(deps): remediate open Dependabot alerts ([#87](https://github.com/natanayalo/code-agent/pull/87))

- Chore(deps): bump actions/cache from 4 to 5 ([#86](https://github.com/natanayalo/code-agent/pull/86))

- Chore(deps): bump langgraph-checkpoint from 3.0.1 to 4.0.0 ([#85](https://github.com/natanayalo/code-agent/pull/85))

- Chore(deps): bump langchain-core from 0.3.76 to 1.2.28 ([#84](https://github.com/natanayalo/code-agent/pull/84))

- Chore(deps-dev): update pytest requirement from <10.0,>=8.4 to >=9.0.3,<10.0 ([#69](https://github.com/natanayalo/code-agent/pull/69))

- Chore(deps-dev): update pyyaml requirement from <7.0,>=6.0 to >=6.0.3,<7.0 ([#68](https://github.com/natanayalo/code-agent/pull/68))

- Chore(deps-dev): update alembic requirement from <2.0,>=1.16 to >=1.18.4,<2.0 ([#67](https://github.com/natanayalo/code-agent/pull/67))

- Chore(deps-dev): update psycopg requirement from <4.0,>=3.2 to >=3.3.3,<4.0 ([#66](https://github.com/natanayalo/code-agent/pull/66))

- Chore(deps): update langgraph-checkpoint-sqlite requirement from <4.0,>=3.0 to >=3.0.3,<4.0 ([#65](https://github.com/natanayalo/code-agent/pull/65))

- Chore(deps): bump actions/upload-artifact from 4 to 7 ([#44](https://github.com/natanayalo/code-agent/pull/44))

- Chore(deps-dev): update pytest requirement from <9.0,>=8.4 to >=8.4,<10.0 ([#9](https://github.com/natanayalo/code-agent/pull/9))

- Chore(deps): bump actions/checkout from 4 to 6 ([#8](https://github.com/natanayalo/code-agent/pull/8))

- Chore(deps): bump actions/setup-python from 5 to 6 ([#7](https://github.com/natanayalo/code-agent/pull/7))


### Documentation

- Docs: add Temporal observation evidence ledger ([#327](https://github.com/natanayalo/code-agent/pull/327))

- Docs: add M25.3 Temporal-only cutover and legacy retirement milestone ([#321](https://github.com/natanayalo/code-agent/pull/321))

- Docs: reframe m23 next slices ([#305](https://github.com/natanayalo/code-agent/pull/305))

- Docs: mark M20.4 Worker Supervisor v1 as completed ([#286](https://github.com/natanayalo/code-agent/pull/286))

- Docs: remove completed milestones from roadmap ([#261](https://github.com/natanayalo/code-agent/pull/261))

- Docs: update e2e QA and operator docs for Antigravity migration ([#256](https://github.com/natanayalo/code-agent/pull/256))

- Docs: add generated changelog workflow ([#238](https://github.com/natanayalo/code-agent/pull/238))

- Docs: mark T-188 as done ([#225](https://github.com/natanayalo/code-agent/pull/225))

- Docs: prepare bounded-scout lane planning for Milestone 18 ([#221](https://github.com/natanayalo/code-agent/pull/221))

- Docs: explicitly mark Phase 1 milestones as completed in roadmap ([#218](https://github.com/natanayalo/code-agent/pull/218))

- Docs: add Milestone 17.5 e2e stabilization plan ([#171](https://github.com/natanayalo/code-agent/pull/171))

- Docs: synchronize milestone numbering and update folder ownership ([#131](https://github.com/natanayalo/code-agent/pull/131))

- Docs: milestone A docs refresh and roadmap realignment ([#113](https://github.com/natanayalo/code-agent/pull/113))

- Docs: plan review fixes, priority reorder, and new tasks ([#54](https://github.com/natanayalo/code-agent/pull/54))

- Docs: refresh status, readme, and agents policy for Milestone 8 ([#41](https://github.com/natanayalo/code-agent/pull/41))

- Docs: update CLI-first implementation roadmap ([#30](https://github.com/natanayalo/code-agent/pull/30))

- Docs: update planning and status docs ([#27](https://github.com/natanayalo/code-agent/pull/27))

- Docs: update backlog and status with reference analysis findings ([#24](https://github.com/natanayalo/code-agent/pull/24))

- Docs: refine implementation plan critical path ([#21](https://github.com/natanayalo/code-agent/pull/21))

- Docs: add agent development workflows and skills ([#10](https://github.com/natanayalo/code-agent/pull/10))


### Fixed

- Fix(e2e): avoid fan-out clarification gate ([#330](https://github.com/natanayalo/code-agent/pull/330))

- Fix(dashboard): show clarification prompts ([#329](https://github.com/natanayalo/code-agent/pull/329))

- Fix: short-circuit verify_result and review_result nodes for scout tasks ([#267](https://github.com/natanayalo/code-agent/pull/267))

- Fix: E2E Forensic Investigation & Runtime Hardening (T-178) + Phase 2 Docs Refresh ([#217](https://github.com/natanayalo/code-agent/pull/217))

- Fix: rename repo_trusted to repo_approved to resolve CodeQL alert 6 ([#203](https://github.com/natanayalo/code-agent/pull/203))

- Fix: harden interaction response state machine semantics ([#174](https://github.com/natanayalo/code-agent/pull/174))

- Fix: stabilize gemini cli adapter and independent review persistence ([#106](https://github.com/natanayalo/code-agent/pull/106))

- Fix(ci): add explicit permissions to pip-audit workflow ([#59](https://github.com/natanayalo/code-agent/pull/59))

- Fix(api): revalidate callback URL on progress delivery ([#58](https://github.com/natanayalo/code-agent/pull/58))

- Fix: tighten worker prompt safety guidance ([#29](https://github.com/natanayalo/code-agent/pull/29))

- Fix: align orchestrator route and dispatch state ([#25](https://github.com/natanayalo/code-agent/pull/25))

- Fix(sandbox): map docker user to host and handle execution errors ([#18](https://github.com/natanayalo/code-agent/pull/18))

- Fix: docs ([#2](https://github.com/natanayalo/code-agent/pull/2))


### Maintenance

- Chore: harden CLI env secret scoping and align backlog docs ([#76](https://github.com/natanayalo/code-agent/pull/76))

- Chore: harden ci validation gates ([#19](https://github.com/natanayalo/code-agent/pull/19))

- Chore: add repo quality hooks and CI ([#4](https://github.com/natanayalo/code-agent/pull/4))
