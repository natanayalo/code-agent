"""Helpers for reconciling pending GitHub pull request deliveries."""

from __future__ import annotations

import json
import logging
import os
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from sqlalchemy.orm import Session

from db.models import Task
from orchestrator.github_credentials import github_app_required, resolve_repository_github_token
from orchestrator.github_repo import github_repo_spec_from_url
from sandbox.ephemeral_store_postgres import PostgresEphemeralSecretStore
from sandbox.secrets import SecretRegistry

logger = logging.getLogger(__name__)


def _task_github_token(
    session: Session,
    task: Task,
    *,
    secret_registry: SecretRegistry | None = None,
) -> str | None:
    """Use only the matched task's delivery credentials and configured API token."""
    store = PostgresEphemeralSecretStore(session)
    return resolve_repository_github_token(
        task_id=task.id,
        task_secrets=task.secrets,
        secret_refs=task.secret_refs,
        secret_store=store,
        secret_registry=secret_registry,
        repo_spec=(
            github_repo_spec_from_url(task.repo_url)
            if isinstance(getattr(task, "repo_url", None), str) and task.repo_url
            else None
        ),
    )


def _fetch_current_pull_request(
    repo_url: str, pr_number: int, token: str | None
) -> dict[str, Any] | None:
    """Read the current PR snapshot when a pending webhook cannot order itself."""
    repo_spec = github_repo_spec_from_url(repo_url)
    if not repo_spec or repo_spec.count("/") != 1:
        return None
    owner, repository = repo_spec.split("/", 1)
    if github_app_required(repo_spec):
        if not token:
            return None
        candidates: list[str | None] = [token]
    else:
        candidates = list(
            dict.fromkeys(
                candidate
                for candidate in (token, os.environ.get("GH_TOKEN"), os.environ.get("GITHUB_TOKEN"))
                if candidate
            )
        )
        if not candidates:
            candidates.append(None)
    for candidate in candidates:
        request = Request(
            "https://api.github.com/repos/"
            f"{quote(owner, safe='')}/{quote(repository, safe='')}/pulls/{pr_number}",
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "code-agent-delivery-reconciliation",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        if candidate:
            request.add_header("Authorization", f"Bearer {candidate}")
        try:
            with urlopen(request, timeout=15) as response:  # noqa: S310 - fixed GitHub API host
                snapshot = json.load(response)
        except HTTPError as exc:
            status = exc.code
            exc.close()
            if status in {401, 403, 404}:
                logger.info(
                    "GitHub PR verification credential was rejected", extra={"status": status}
                )
                continue
            logger.info("GitHub PR verification failed", extra={"status": status})
            return None
        except (json.JSONDecodeError, OSError, TimeoutError, ValueError) as exc:
            logger.info(
                "Unable to verify current GitHub PR state during pending delivery reconciliation",
                extra={"pr_number": pr_number, "error_type": type(exc).__name__},
            )
            return None
        return snapshot if isinstance(snapshot, dict) else None
    return None


def _prepare_pending_pr_payload(
    payload: dict[str, Any],
    repo_url: str,
    pr_number: int | None,
    head_sha: str | None,
    meta: dict[str, Any],
    session: Session,
    task: Task,
    *,
    secret_registry: SecretRegistry | None = None,
) -> tuple[dict[str, Any] | None, bool, str | None]:
    """Verify pending head changes when stored timestamps cannot order them."""
    pr = payload.get("pull_request") or {}
    incoming_at, current_at = pr.get("updated_at"), meta.get("pr_updated_at")
    current_head = meta.get("head_sha")
    mismatch = bool(head_sha and current_head and head_sha != current_head)
    unordered = not incoming_at or not current_at or incoming_at == current_at
    if not mismatch or not unordered:
        return payload, False, None

    snapshot = (
        _fetch_current_pull_request(
            repo_url,
            pr_number,
            _task_github_token(session, task, secret_registry=secret_registry),
        )
        if pr_number
        else None
    )
    if snapshot is None:
        logger.info("Pending PR delivery remains retryable until state can be verified")
        return None, False, "pending"
    if (snapshot.get("head") or {}).get("sha") != head_sha:
        logger.info("Ignoring pending PR delivery superseded by current GitHub state")
        return None, False, "ignored"
    return {**payload, "pull_request": snapshot}, True, None


def _known_superseded_pr_event(
    payload: dict[str, Any], event: str, head_sha: str | None, meta: dict[str, Any]
) -> bool:
    """Return whether an ignored pending PR event is known to be stale."""
    if event != "pull_request" or not head_sha or head_sha == meta.get("head_sha"):
        return False
    if head_sha in (meta.get("head_history") or []):
        return True
    incoming = (payload.get("pull_request") or {}).get("updated_at")
    current = meta.get("pr_updated_at")
    return bool(incoming and current and incoming < current)
