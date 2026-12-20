"""Run frozen investigation pairs against a dedicated disposable Code Agent stack."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from db.enums import CanonicalStage, CostUnit, TrafficSource
from db.models import Task
from db.worker_reliability_models import WorkerAttemptUsage
from evaluation.m29_mutation_dispatcher import DisposableDbMemoryIsolationManager
from evaluation.m29_mutation_isolation import compute_memory_context_hash
from evaluation.m29_mutation_reviewer_client import OpenRouterNeutralReviewerClient
from evaluation.provider_reliability_identity import resolve_stage_execution_identities
from evaluation.provider_reliability_models import ExecutionIdentity
from evaluation.read_only_investigation_contract import (
    RUBRIC_SYSTEM_PROMPT,
    BenchmarkPublication,
    Exclusion,
    InvestigationCase,
    InvestigationManifest,
    SanitizedBenchmarkPair,
)
from evaluation.worker_reliability_policy import WorkerReliabilityPolicy
from orchestrator.execution_types import TaskSnapshot
from repositories import WorkerReliabilityRepository


@dataclass(frozen=True)
class ArmResult:
    verified: bool = False
    failure: str | None = None
    latency: float | None = None
    cost: float | None = None
    unit: CostUnit = CostUnit.UNKNOWN
    usage: bool = False
    exclusion: Exclusion | None = None


def _arm_accounting(
    attempts: list[WorkerAttemptUsage], policy: WorkerReliabilityPolicy
) -> tuple[float | None, CostUnit, bool]:
    observed = any(attempt.usage_available for attempt in attempts)
    units = {attempt.cost_unit for attempt in attempts}
    if len(units) != 1 or CostUnit.UNKNOWN in units or any(not a.usage_available for a in attempts):
        return None, CostUnit.UNKNOWN, observed
    unit = units.pop()
    if unit == CostUnit.USD:
        amounts = [attempt.billed_usd for attempt in attempts]
    elif any(
        attempt.pricing_version != policy.pricing_version.get(attempt.worker_type)
        for attempt in attempts
    ):
        return None, CostUnit.UNKNOWN, observed
    else:
        amounts = [attempt.estimated_credits for attempt in attempts]
    if any(amount is None for amount in amounts):
        return None, CostUnit.UNKNOWN, observed
    return sum(amount for amount in amounts if amount is not None), unit, observed


def _fixture_valid(path: Path, manifest: InvestigationManifest, case: InvestigationCase) -> bool:
    for assertion in case.assertions:
        result = subprocess.run(
            ["git", "-C", str(path), "show", f"{manifest.fixture_revision}:{assertion.file}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        if result.returncode or assertion.symbol not in result.stdout:
            return False
    return True


class DisposableInvestigationRunner:
    def __init__(
        self,
        *,
        client: httpx.Client,
        memory: DisposableDbMemoryIsolationManager,
        fixture: Path,
        workspace_root: Path,
        manifest: InvestigationManifest,
        reviewer: OpenRouterNeutralReviewerClient,
    ) -> None:
        self.client = client
        self.memory = memory
        self.fixture = fixture.resolve(strict=True)
        self.workspace_root = workspace_root.resolve(strict=True)
        self.manifest = manifest
        self.policy = manifest.policy()
        self.reviewer = reviewer
        self.sessions: sessionmaker[Session] = memory.session_factory

    def _preflight(self) -> str:
        base_url = urlparse(str(self.client.base_url))
        if base_url.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("The disposable stack API must be bound to loopback.")
        self.client.get("/ready").raise_for_status()
        revision = subprocess.run(
            [
                "git",
                "-C",
                str(self.fixture),
                "rev-parse",
                "--verify",
                f"{self.manifest.fixture_ref}^{{commit}}",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
        if revision != self.manifest.fixture_revision:
            raise ValueError("The fixture ref does not resolve to the frozen revision.")
        with self.sessions() as session:
            tasks = session.scalars(select(Task)).all()
            if any(
                task.constraints.get("traffic_source") != TrafficSource.BENCHMARK
                or task.status in {"pending", "in_progress"}
                for task in tasks
            ):
                raise ValueError("The dedicated database contains live or outstanding tasks.")
        return compute_memory_context_hash(self.memory.load_memory_context())

    def _submit(
        self,
        case: InvestigationCase,
        arm: Literal["baseline", "candidate"],
        provider: str,
        profile: str,
        identity_override: ExecutionIdentity | None = None,
    ) -> TaskSnapshot:
        constraints: dict[str, object] = {
            "read_only": True,
            "delivery_mode": "summary",
            "traffic_source": TrafficSource.BENCHMARK.value,
            "exclude_from_provider_reliability": True,
            "enable_independent_verifier": False,
        }
        if identity_override is not None:
            constraints[f"{provider}_model"] = identity_override.model
            if identity_override.reasoning_effort is not None:
                constraints[f"{provider}_reasoning_effort"] = identity_override.reasoning_effort
        response = self.client.post(
            "/tasks",
            json={
                "task_text": case.prompt,
                "repo_key": self.manifest.repo_key,
                "branch": self.manifest.fixture_ref,
                "worker_override": provider,
                "worker_profile_override": profile,
                "constraints": constraints,
                "budget": {
                    "worker_timeout_seconds": self.manifest.timeout_seconds,
                    "orchestrator_timeout_seconds": self.manifest.timeout_seconds + 60,
                },
                "session": {
                    "channel": "http",
                    "external_user_id": "benchmark:worker-reliability",
                    "external_thread_id": f"{self.policy.comparison_version}:{case.case_id}:"
                    f"{arm}:{provider}",
                },
            },
        )
        response.raise_for_status()
        snapshot = TaskSnapshot.model_validate(response.json())
        with self.sessions() as session:
            task = session.get(Task, snapshot.task_id)
            if task is None or task.constraints.get("traffic_source") != TrafficSource.BENCHMARK:
                raise RuntimeError(
                    "The API task was not found with its benchmark tag in the dedicated database."
                )
        return snapshot

    def _check_workspace(self, workspace_id: str | None) -> bool:
        if not workspace_id:
            return False
        root = (self.workspace_root / ".code-agent-git").resolve()
        git_dir = (root / workspace_id).resolve()
        if git_dir.parent != root or not git_dir.is_dir():
            return False
        revision = subprocess.run(
            ["git", "--git-dir", str(git_dir), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return (
            revision.returncode == 0 and revision.stdout.strip() == self.manifest.fixture_revision
        )

    def _wait_for_terminal(self, snapshot: TaskSnapshot) -> TaskSnapshot:
        deadline = time.monotonic() + self.manifest.timeout_seconds + 90
        while not snapshot.pending_interactions and snapshot.status in {"pending", "in_progress"}:
            if time.monotonic() >= deadline:
                raise TimeoutError("Benchmark task did not reach a terminal state.")
            time.sleep(1)
            response = self.client.get(f"/tasks/{snapshot.task_id}")
            response.raise_for_status()
            snapshot = TaskSnapshot.model_validate(response.json())
        return snapshot

    def _evaluate_answer(
        self, case: InvestigationCase, answer: str
    ) -> tuple[bool, Exclusion | None]:
        if not answer or len(answer) > 24_000:
            return False, None
        lowered_answer = answer.lower()
        for assertion in case.assertions:
            file_ref = assertion.file.lower()
            file_name = Path(assertion.file).name.lower()
            if file_ref not in lowered_answer and file_name not in lowered_answer:
                return False, None
            if assertion.symbol not in answer:
                return False, None
        identities = {self.policy.baseline_worker, self.policy.candidate_worker}
        identities.update(
            identity.model
            for stages in self.policy.stage_configs.values()
            for identity in stages.values()
            if identity.model
        )
        for override in (
            self.policy.baseline_identity_override,
            self.policy.candidate_identity_override,
        ):
            if override is not None and override.model:
                identities.add(override.model)
        for identity in sorted(identities, key=len, reverse=True):
            answer = re.sub(
                rf"(?<![\w-]){re.escape(identity)}(?![\w-])",
                "[worker identity]",
                answer,
                flags=re.IGNORECASE,
            )
        payload = json.dumps(
            {
                "question": case.prompt,
                "assertions": [assertion.model_dump(mode="json") for assertion in case.assertions],
                "anonymous_answer": answer,
            }
        )
        outcome = self.reviewer.review_blinded_answer(
            payload, self.manifest.evaluator, system_prompt=RUBRIC_SYSTEM_PROMPT
        )
        if outcome.fallback_attempted or outcome.evaluator_identity_status != "verified":
            return False, "evaluator_unavailable"
        return outcome.passed, None

    def _run_arm(
        self,
        case: InvestigationCase,
        arm: Literal["baseline", "candidate"],
        provider: str,
        profile: str,
    ) -> ArmResult:
        if not profile.endswith("-read-only"):
            raise ValueError("Benchmark candidates must use dedicated read-only worker profiles.")
        override = (
            self.policy.baseline_identity_override
            if arm == "baseline"
            else self.policy.candidate_identity_override
        )
        start = time.monotonic()
        snapshot = self._wait_for_terminal(self._submit(case, arm, provider, profile, override))
        if snapshot.pending_interactions:
            raise RuntimeError("Benchmark task unexpectedly requested operator interaction.")
        with self.sessions() as session:
            task = session.get(Task, snapshot.task_id)
            if task is None or task.branch != self.manifest.fixture_ref:
                raise RuntimeError(
                    "Persisted benchmark fixture revision does not match the manifest."
                )
            if any(run.files_changed_count for run in task.worker_runs):
                raise RuntimeError("Read-only benchmark produced repository mutations.")
            attempts = WorkerReliabilityRepository(session).list_attempt_usages(
                traffic_source=TrafficSource.BENCHMARK,
                task_ids=[task.id],
            )
            identity = resolve_stage_execution_identities(
                attempts,
                expected_stage_configs=self.policy.expected_stage_configs_for_arm(arm),
            )
            cost, unit, observed = _arm_accounting(attempts, self.policy)
            main = identity.stage_identities.get(CanonicalStage.INVESTIGATION.value)
            answer = snapshot.latest_run.summary if snapshot.latest_run else None
            workspaces = {run.workspace_id for run in task.worker_runs if run.workspace_id}
        elapsed = time.monotonic() - start
        if snapshot.status == "cancelled":
            return ArmResult(exclusion="operator_cancelled")
        if not workspaces or not all(self._check_workspace(workspace) for workspace in workspaces):
            return ArmResult(exclusion="invalid_fixture")
        if identity.status != "verified" or main is None:
            return ArmResult(exclusion="identity_mismatch")
        if snapshot.status != "completed":
            return ArmResult(
                failure="worker_failed", latency=elapsed, cost=cost, unit=unit, usage=observed
            )
        passed, exclusion = self._evaluate_answer(case, answer or "")
        return ArmResult(
            verified=passed,
            failure=None if passed else "usefulness_check_failed",
            latency=elapsed,
            cost=cost,
            unit=unit,
            usage=observed,
            exclusion=exclusion,
        )

    def run(self, *, start: int = 0, stop: int | None = None) -> BenchmarkPublication:
        baseline_hash = self._preflight()
        pairs = []
        for index, case in enumerate(self.manifest.cases[start:stop], start):
            fields: dict[str, object] = {
                "pair_group": f"{index:06d}-{case.case_id}",
                "prompt_sha256": hashlib.sha256(case.prompt.encode()).hexdigest(),
            }
            if not _fixture_valid(self.fixture, self.manifest, case):
                pairs.append(
                    SanitizedBenchmarkPair.model_validate(
                        {**fields, "is_valid_pair": False, "exclusion_reason": "invalid_fixture"}
                    )
                )
                continue
            arms: list[tuple[Literal["baseline", "candidate"], str, str]] = [
                ("baseline", self.policy.baseline_worker, self.manifest.baseline_profile),
                ("candidate", self.policy.candidate_worker, self.manifest.candidate_profile),
            ]
            exclusion: Exclusion | None = None
            for name, provider, profile in arms if index % 2 == 0 else list(reversed(arms)):
                result = self._run_arm(case, name, provider, profile)
                self.memory.discard_case_memory_writes()
                if compute_memory_context_hash(self.memory.load_memory_context()) != baseline_hash:
                    raise RuntimeError("Disposable memory diverged from the frozen baseline.")
                fields.update(
                    {
                        f"{name}_verified_delivery": result.verified,
                        f"{name}_failure_reason": result.failure,
                        f"{name}_latency_seconds": result.latency,
                        f"{name}_cost_value": result.cost,
                        f"{name}_cost_unit": result.unit.value,
                        f"{name}_usage_available": result.usage,
                    }
                )
                exclusion = exclusion or result.exclusion
            pairs.append(
                SanitizedBenchmarkPair.model_validate(
                    {**fields, "is_valid_pair": exclusion is None, "exclusion_reason": exclusion}
                )
            )
        return BenchmarkPublication(
            cohort=self.policy,
            evaluator_provider=self.manifest.evaluator.provider,
            evaluator_model=self.manifest.evaluator.model,
            pairs=tuple(pairs),
        )
