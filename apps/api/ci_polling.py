"""Background scheduler for CI polling and repair tasks."""

import asyncio
import logging
import os
from concurrent.futures import TimeoutError as FuturesTimeoutError
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import flag_modified

from apps.api.ci_polling_github import (
    fetch_failed_job_logs_rest,
    fetch_pr_checks_rest,
    fetch_pr_state_rest,
)
from apps.api.config import SystemConfig
from db.enums import WorkerRunStatus
from db.models import WorkerRun
from orchestrator.execution import TaskExecutionService
from orchestrator.execution_types import DeliveryKey, SubmissionSession, TaskSubmission
from orchestrator.github_credentials import resolve_repository_github_token
from orchestrator.github_repo import github_repo_spec_from_url
from orchestrator.github_reviews import (
    fetch_repo_owner,
    poll_review_comments,
    process_review_comment_replies,
)
from repositories import session_scope
from sandbox import ephemeral_store_postgres, secrets
from workers.base import WorkerRequest

logger = logging.getLogger(__name__)
DEFAULT_MAX_CI_REPAIR_ATTEMPTS = 2


class CIPollingScheduler:
    """Polls CI checks and PR review comments for delivered tasks and spawns repair tasks."""

    def __init__(self, task_service: TaskExecutionService, config: SystemConfig) -> None:
        self.task_service = task_service
        self.config = config
        self.session_factory: Any | None = getattr(task_service, "session_factory", None)
        self._running = False
        self._task: asyncio.Task[None] | None = None
        self._loop_ref: asyncio.AbstractEventLoop | None = None

    def start(self) -> None:
        """Start the background scheduler loop."""
        if self._running:
            return
        if not self.config.ci_polling_enabled:
            logger.info("CIPollingScheduler is disabled via config.")
            return
        if not (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")):
            logger.warning("CIPollingScheduler enabled but GH_TOKEN/GITHUB_TOKEN is not set.")
        if self.session_factory is None:
            logger.warning("CIPollingScheduler enabled but task service has no session factory.")
            return

        try:
            self._loop_ref = asyncio.get_running_loop()
        except RuntimeError:
            logger.warning("CIPollingScheduler enabled but no running event loop was found.")
            return

        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info("CIPollingScheduler started.")

    async def stop(self) -> None:
        """Stop the background scheduler loop."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
            logger.info("CIPollingScheduler stopped.")

    async def _loop(self) -> None:
        while self._running:
            try:
                await asyncio.to_thread(self.tick)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"Error in CIPollingScheduler tick: {e}", exc_info=True)

            try:
                interval = max(60, self.config.ci_polling_interval_minutes * 60)
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                break

    def tick(self) -> None:
        """Evaluate pending CI checks and review comments synchronously."""
        if not self.config.ci_polling_enabled:
            return

        pending_ci_runs = self._get_pending_runs()
        for run in pending_ci_runs:
            if not self._running:
                break
            self._poll_ci_run(run)

        review_runs = self._get_review_comment_runs()
        owner_cache: dict[str, str | None] = {}
        for run in review_runs:
            if not self._running:
                break
            self._poll_review_comments_for_run(run, owner_cache=owner_cache)

    def _load_draft_pr_runs(self, *, exclude_terminal_ci: bool) -> list[dict[str, Any]]:
        session_factory = self.session_factory
        if session_factory is None:
            return []
        cutoff = datetime.now(UTC) - timedelta(days=7)
        results = []
        with session_scope(session_factory) as session:
            stmt = (
                select(WorkerRun)
                .options(selectinload(WorkerRun.task))
                .where(
                    WorkerRun.status == WorkerRunStatus.SUCCESS,
                    WorkerRun.started_at >= cutoff,
                )
            )
            for run in session.scalars(stmt):
                meta = run.delivery_metadata
                if not meta or meta.get("delivery_mode") != "draft_pr":
                    continue
                if meta.get("pr_state") in ("merged", "closed"):
                    continue
                if exclude_terminal_ci and meta.get("ci_status") in (
                    "passed",
                    "success",
                    "failed",
                    "not_found",
                ):
                    continue
                results.append(
                    {
                        "run_id": run.id,
                        "task_id": run.task_id,
                        "repo_url": run.task.repo_url if run.task else None,
                        "secrets": run.task.secrets if run.task else None,
                        "secret_refs": run.task.secret_refs if run.task else None,
                        "delivery_metadata": meta,
                    }
                )
        return results

    def _get_pending_runs(self) -> list[dict[str, Any]]:
        # Fetch runs from last 7 days with pending CI status that have draft PR delivery
        return self._load_draft_pr_runs(exclude_terminal_ci=True)

    def _get_review_comment_runs(self) -> list[dict[str, Any]]:
        # Fetch runs from last 7 days with draft PR delivery regardless of CI status
        return self._load_draft_pr_runs(exclude_terminal_ci=False)

    def _get_pr_checks(
        self,
        branch_name: str,
        repo_spec: str,
        run_id: str,
        env: dict[str, str],
        *,
        pr_number: int | None = None,
    ) -> list[Any] | None:
        token = env.get("GH_TOKEN") or env.get("GITHUB_TOKEN")
        if not token:
            return None
        checks, not_found = fetch_pr_checks_rest(repo_spec, branch_name, token)
        if not_found:
            pr_info, _ = fetch_pr_state_rest(
                repo_spec, token, pr_number=pr_number, branch_name=branch_name
            )
            pr_state = pr_info.get("pr_state") if pr_info else None
            if pr_info is not None and pr_state in ("merged", "closed", "open"):
                self._update_run_pr_state(
                    run_id,
                    pr_state=pr_state,
                    pr_draft=pr_info.get("pr_draft"),
                    pr_number=pr_info.get("pr_number"),
                )
                return None
            self._update_run_ci_metadata(run_id, "not_found", [])
        return checks

    def _poll_ci_run(self, run_info: dict[str, Any]) -> None:
        metadata = run_info["delivery_metadata"]
        branch_name = metadata.get("branch_name")
        repo_url = run_info.get("repo_url")
        head_sha = metadata.get("head_sha")

        if not branch_name or not repo_url or not head_sha:
            return
        repo_spec = github_repo_spec_from_url(repo_url)
        if repo_spec is None:
            logger.warning(
                "CIPollingScheduler: unable to derive GitHub repo spec",
                extra={"task_id": run_info["task_id"], "repo_url": repo_url},
            )
            return

        gh_token = self._github_token(run_info)
        if not gh_token:
            logger.warning("CIPollingScheduler: GH_TOKEN missing")
            return

        env = os.environ.copy()
        env["GH_TOKEN"] = gh_token

        if "_get_pr_checks" in self.__dict__:
            checks = self._get_pr_checks(branch_name, repo_spec, run_info["run_id"], env)
        else:
            checks = self._get_pr_checks(
                branch_name,
                repo_spec,
                run_info["run_id"],
                env,
                pr_number=metadata.get("pr_number"),
            )
        if checks is not None:
            all_passed = True
            failed_checks = []
            for check in checks:
                if not isinstance(check, dict):
                    continue
                state = (check.get("state") or "").upper()
                if state in ("FAILURE", "STARTUP_FAILURE", "ERROR"):
                    failed_checks.append(check)
                    all_passed = False
                elif state in ("PENDING", "IN_PROGRESS", "QUEUED"):
                    all_passed = False

            new_status = (
                "failed" if failed_checks else "passed" if (all_passed and checks) else "pending"
            )
            self._update_run_ci_metadata(run_info["run_id"], new_status, failed_checks)

            if failed_checks:
                max_attempts = getattr(
                    self.config,
                    "ci_polling_max_repair_attempts",
                    DEFAULT_MAX_CI_REPAIR_ATTEMPTS,
                )
                submit_repair_task = self._submit_repair_task
                repair_args = (
                    run_info["task_id"],
                    repo_url,
                    repo_spec,
                    branch_name,
                    head_sha,
                    failed_checks[0],
                    env,
                )
                if "_submit_repair_task" in self.__dict__:
                    submit_repair_task(*repair_args)
                else:
                    submit_repair_task(
                        *repair_args,
                        run_id=run_info["run_id"],
                        repair_attempts=int(metadata.get("ci_repair_attempts") or 0),
                        max_attempts=max_attempts,
                    )

    def _poll_run(self, run_info: dict[str, Any]) -> None:
        """Backwards compatibility wrapper for polling single run."""
        self._poll_ci_run(run_info)
        self._poll_review_comments_for_run(run_info, owner_cache={})

    def _poll_review_comments_for_run(
        self,
        run_info: dict[str, Any],
        owner_cache: dict[str, str | None],
    ) -> None:
        metadata = run_info.get("delivery_metadata") or {}
        repo_url = run_info.get("repo_url")
        if not repo_url or not metadata.get("pr_number"):
            return
        repo_spec = github_repo_spec_from_url(repo_url)
        if not repo_spec:
            return

        gh_token = self._github_token(run_info)
        if not gh_token:
            return

        pr_state, _ = self._sync_pr_state(run_info, repo_spec, gh_token)
        if pr_state in ("merged", "closed"):
            return

        if repo_spec not in owner_cache:
            owner_cache[repo_spec] = fetch_repo_owner(repo_spec, gh_token)
        owner_login = owner_cache[repo_spec]

        poll_review_comments(
            self.session_factory,
            self.task_service,
            self.config,
            run_info,
            repo_spec,
            gh_token,
            owner_login=owner_login,
        )
        process_review_comment_replies(
            self.session_factory,
            run_info,
            repo_spec,
            gh_token,
        )

    def _github_token(self, run_info: dict[str, Any]) -> str | None:
        store = (
            ephemeral_store_postgres.SessionFactoryEphemeralSecretStore(self.session_factory)
            if self.session_factory is not None
            else None
        )
        raw_registry = getattr(self.task_service, "secret_registry", None)
        secret_registry = raw_registry if isinstance(raw_registry, secrets.SecretRegistry) else None
        return resolve_repository_github_token(
            task_id=str(run_info.get("task_id") or ""),
            task_secrets=run_info.get("secrets"),
            secret_refs=run_info.get("secret_refs"),
            secret_store=store,
            secret_registry=secret_registry,
            repo_spec=github_repo_spec_from_url(run_info.get("repo_url"))
            if run_info.get("repo_url")
            else None,
        )

    def _update_run_pr_state(
        self,
        run_id: str,
        *,
        pr_state: str | None,
        pr_draft: bool | None,
        pr_number: int | None = None,
    ) -> None:
        session_factory = self.session_factory
        if session_factory is None:
            return
        with session_scope(session_factory) as session:
            db_run = session.get(WorkerRun, run_id)
            if not db_run or not isinstance(db_run.delivery_metadata, dict):
                return
            if pr_state is not None:
                db_run.delivery_metadata["pr_state"] = pr_state
            if pr_draft is not None:
                db_run.delivery_metadata["pr_draft"] = pr_draft
            if pr_number is not None:
                db_run.delivery_metadata["pr_number"] = pr_number
            db_run.delivery_metadata["ci_last_checked_at"] = datetime.now(UTC).isoformat()
            flag_modified(db_run, "delivery_metadata")

    def _sync_pr_state(
        self, run_info: dict[str, Any], repo_spec: str, token: str
    ) -> tuple[str | None, bool]:
        metadata = run_info.get("delivery_metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        pr_info, not_found = fetch_pr_state_rest(
            repo_spec,
            token,
            pr_number=metadata.get("pr_number"),
            branch_name=metadata.get("branch_name"),
        )
        if pr_info is None:
            return (None, True) if not_found else (None, False)
        pr_state = pr_info.get("pr_state")
        pr_draft = pr_info.get("pr_draft")
        pr_number = pr_info.get("pr_number")
        self._update_run_pr_state(
            run_info["run_id"],
            pr_state=pr_state,
            pr_draft=pr_draft,
            pr_number=pr_number,
        )
        if pr_state is not None:
            metadata["pr_state"] = pr_state
        if pr_draft is not None:
            metadata["pr_draft"] = pr_draft
        if pr_number is not None:
            metadata["pr_number"] = pr_number
        return pr_state, False

    def _update_run_ci_metadata(
        self,
        run_id: str,
        new_status: str,
        failed_checks: list[dict[str, Any]],
    ) -> None:
        session_factory = self.session_factory
        if session_factory is None:
            return
        with session_scope(session_factory) as session:
            db_run = session.get(WorkerRun, run_id)
            if not db_run or not db_run.delivery_metadata:
                return
            db_run.delivery_metadata["ci_status"] = new_status
            db_run.delivery_metadata["ci_last_checked_at"] = datetime.now(UTC).isoformat()
            if new_status == "failed":
                db_run.delivery_metadata["ci_failed_jobs"] = [
                    name for c in failed_checks if isinstance((name := c.get("name")), str)
                ]
            flag_modified(db_run, "delivery_metadata")

    def _submit_repair_task(
        self,
        task_id: str,
        repo_url: str,
        repo_spec: str,
        branch_name: str,
        head_sha: str,
        check: dict[str, Any],
        env: dict[str, str],
        run_id: str | None = None,
        repair_attempts: int = 0,
        max_attempts: int = DEFAULT_MAX_CI_REPAIR_ATTEMPTS,
    ) -> None:
        if repair_attempts >= max_attempts:
            logger.warning(
                "Skipping CI repair task for %s after %s attempts (maximum %s)",
                task_id,
                repair_attempts,
                max_attempts,
            )
            return
        check_name = str(check.get("name") or "unknown-check")[:100]
        delivery_key = DeliveryKey(
            channel="ci_polling",
            delivery_id=f"ci_repair:{task_id}:{head_sha}:{check_name}",
        )

        logs = self._fetch_logs(repo_spec, head_sha, check, env)
        if logs:
            try:
                if self._loop_ref and self._loop_ref.is_running():
                    future = asyncio.run_coroutine_threadsafe(
                        self._parse_logs_with_llm_async(logs, check_name), self._loop_ref
                    )
                    try:
                        parsed_logs = future.result(timeout=60)
                    except FuturesTimeoutError:
                        logger.warning(f"LLM parsing timed out after 60s for check {check_name}")
                        future.cancel()
                        parsed_logs = logs
                else:
                    logger.warning("Main event loop is not running; skipping LLM log parsing.")
                    parsed_logs = logs
            except Exception as e:
                logger.warning(f"Failed to run async LLM parsing: {e}")
                parsed_logs = logs
        else:
            parsed_logs = None

        submission = TaskSubmission(
            task_text=self._build_repair_task_text(check_name, branch_name, check, parsed_logs),
            repo_url=repo_url,
            branch=branch_name,
            priority=10,
            repair_for_task_id=task_id,
            constraints={"delivery_mode": "draft_pr", "delivery_branch": branch_name},
            session=SubmissionSession(
                channel="ci_polling",
                external_user_id="system:ci-polling",
                external_thread_id=task_id,
                display_name="CI Repair",
            ),
        )

        try:
            outcome = self.task_service.create_task_outcome(submission, delivery_key=delivery_key)
            if not outcome.duplicate:
                if run_id and self.session_factory is not None:
                    self._increment_ci_repair_attempts(run_id)
                logger.info(f"Spawned CI repair task {outcome.task_snapshot.task_id} for {task_id}")
        except Exception as e:
            logger.error(f"Failed to spawn repair task: {e}")

    def _build_repair_task_text(
        self, check_name: str, branch_name: str, check: dict[str, Any], logs: str | None
    ) -> str:
        task_text = f"The CI check '{check_name}' failed for branch '{branch_name}'.\n"
        task_text += f"Link: {check.get('link')}\n\n"
        task_text += (
            f"Error Summary / Logs:\n```\n{logs}\n```\n"
            if logs
            else "Logs could not be fetched. Please review the link.\n"
        )
        return task_text + "\nPlease investigate and fix the issue. Commit and push the fix."

    def _increment_ci_repair_attempts(self, run_id: str) -> None:
        session_factory = self.session_factory
        if session_factory is None:
            return
        with session_scope(session_factory) as session:
            db_run = session.get(WorkerRun, run_id)
            if not db_run:
                return
            metadata = dict(db_run.delivery_metadata or {})
            metadata["ci_repair_attempts"] = int(metadata.get("ci_repair_attempts") or 0) + 1
            db_run.delivery_metadata = metadata
            flag_modified(db_run, "delivery_metadata")

    async def _parse_logs_with_llm_async(self, logs: str, check_name: str) -> str:
        if (
            self.config.ci_polling_llm_profile
            and self.config.ci_polling_llm_profile.lower() == "none"
        ):
            return logs

        worker_facade = self.task_service.worker
        if not worker_facade:
            return logs

        get_worker = getattr(worker_facade, "get_worker", None)
        worker = (
            get_worker("antigravity") or get_worker("codex") or get_worker("openrouter")
            if callable(get_worker)
            else worker_facade
        )
        if not worker or not logs:
            return logs

        prompt = (
            f"You are a CI log analyzer. The check '{check_name}' failed. "
            "Please read the following logs and extract the exact error or test failure, "
            "providing a concise summary of what needs to be fixed. Do NOT suggest code, "
            "just summarize the failure. If you cannot find the error, return the logs as is.\n\n"
            f"Logs:\n{logs}"
        )
        kwargs: dict[str, Any] = {"task_text": prompt}
        if self.config.ci_polling_llm_profile:
            kwargs["worker_profile"] = self.config.ci_polling_llm_profile

        request = WorkerRequest(**kwargs)
        try:
            result = await worker.run(request)
            if result is None:
                logger.warning("LLM parsing returned None result")
                return logs
            if result.status == "success" and result.summary:
                return result.summary
        except Exception as e:
            logger.warning(f"LLM parsing failed: {e}")
        return logs

    def _fetch_logs(
        self,
        repo_spec: str,
        head_sha: str,
        check: dict[str, Any],
        env: dict[str, str],
    ) -> str | None:
        token = env.get("GH_TOKEN") or env.get("GITHUB_TOKEN")
        if not token:
            return None
        return fetch_failed_job_logs_rest(
            repo_spec, head_sha, check, token, self.config.ci_polling_log_limit_bytes
        )
