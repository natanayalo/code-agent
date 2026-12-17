"""Broker-side GitHub credential resolution shared by delivery and polling."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from orchestrator.github_app_tokens import resolve_github_app_installation_token
from orchestrator.repository_config import load_repository_config
from sandbox import secrets as sandbox_secrets
from sandbox.secrets import (
    EphemeralSecretRecord,
    SecretExposurePolicy,
    SecretScope,
)

if TYPE_CHECKING:
    from sandbox.secrets import SecretRegistry

logger = logging.getLogger(__name__)


def github_app_required(repo_spec: str | None) -> bool:
    """Return whether this repository accepts only a GitHub App credential."""
    if repo_spec is None:
        return False
    repo = repo_spec.strip().lower()
    required = os.environ.get("CODE_AGENT_GITHUB_APP_REQUIRED_REPOS", "")
    return repo in load_repository_config().github_app_installations() or repo in {
        item.strip().lower() for item in required.split(",") if item.strip()
    }


def _is_store_record(record: Any) -> bool:
    return isinstance(record, EphemeralSecretRecord) or (
        isinstance(getattr(record, "value", None), str)
        and hasattr(record, "required_scope")
        and hasattr(record, "exposure_policy")
    )


def _resolve_store_token(
    secret_store: Any,
    lookup_key: str,
    *,
    task_id: str,
    allow_plain_get: bool,
) -> str | None:
    try:
        record = secret_store.get_record(lookup_key, task_id=task_id)
    except Exception as exc:
        logger.info(
            "Unable to resolve task GitHub credential",
            extra={"error_type": type(exc).__name__},
        )
        return None
    if record is None:
        return None
    if _is_store_record(record):
        if (
            record.task_id == task_id
            and record.required_scope == SecretScope.GIT_PUSH
            and record.exposure_policy == SecretExposurePolicy.BROKER_ONLY
            and record.value
        ):
            return record.value
        return None
    if allow_plain_get and callable(getattr(secret_store, "get", None)):
        try:
            value = secret_store.get(lookup_key, task_id=task_id)
        except Exception as exc:
            logger.info(
                "Unable to resolve task GitHub credential",
                extra={"error_type": type(exc).__name__},
            )
            return None
        if isinstance(value, str) and value:
            return value
    return None


def resolve_repository_github_token(
    *,
    task_id: str | None,
    task_secrets: Mapping[str, str] | None,
    secret_refs: Iterable[Any] | None,
    secret_store: Any | None,
    secret_registry: SecretRegistry | None = None,
    include_environment: bool = True,
    repo_spec: str | None = None,
) -> str | None:
    """Resolve the repository's permitted broker credential."""
    if github_app_required(repo_spec):
        token = (
            resolve_github_app_installation_token(repo_spec=repo_spec)
            if include_environment
            else None
        )
        if not token:
            logger.warning(
                "Required GitHub App credential unavailable", extra={"repository": repo_spec}
            )
        return token

    secrets = task_secrets or {}
    token = secrets.get("GH_TOKEN") or secrets.get("GITHUB_TOKEN")
    if token:
        return token

    if secret_store is not None and task_id:
        registry: SecretRegistry | None = secret_registry
        for ref in secret_refs or ():
            name = ref.get("name") if isinstance(ref, Mapping) else getattr(ref, "name", None)
            if not isinstance(name, str) or not name:
                continue
            if name.startswith("ephem_"):
                resolved = _resolve_store_token(
                    secret_store,
                    name,
                    task_id=task_id,
                    allow_plain_get=False,
                )
                if resolved:
                    return resolved
                continue
            if registry is None:
                registry = sandbox_secrets.SecretRegistry(
                    ephemeral_store=secret_store, task_id=task_id
                )
            definition = registry.get(name, task_id=task_id)
            if (
                definition is None
                or definition.exposure_policy != SecretExposurePolicy.BROKER_ONLY
                or definition.required_scope != SecretScope.GIT_PUSH
            ):
                continue
            raw_source_key = getattr(definition, "source_key", None)
            lookup_key = (
                raw_source_key.strip()
                if isinstance(raw_source_key, str) and raw_source_key.strip()
                else name
            )
            resolved = _resolve_store_token(
                secret_store,
                lookup_key,
                task_id=task_id,
                allow_plain_get=True,
            )
            if resolved:
                return resolved

    if include_environment:
        app_token = resolve_github_app_installation_token(repo_spec=repo_spec)
        return app_token or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    return None
