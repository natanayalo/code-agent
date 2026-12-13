"""Broker-side GitHub credential resolution shared by delivery and polling."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping
from typing import Any

from sandbox.secrets import SecretExposurePolicy, SecretScope

logger = logging.getLogger(__name__)


def resolve_repository_github_token(
    *,
    task_id: str,
    task_secrets: Mapping[str, str] | None,
    secret_refs: Iterable[Any] | None,
    secret_store: Any | None,
    include_environment: bool = True,
) -> str | None:
    """Resolve direct task token, eligible task-bound broker token, then environment."""
    secrets = task_secrets or {}
    token = secrets.get("GH_TOKEN") or secrets.get("GITHUB_TOKEN")
    if token:
        return token

    if secret_store is not None:
        for ref in secret_refs or ():
            name = ref.get("name") if isinstance(ref, Mapping) else getattr(ref, "name", None)
            if not isinstance(name, str) or not name.startswith("ephem_"):
                continue
            try:
                record = secret_store.get_record(name, task_id=task_id)
            except Exception as exc:
                logger.info(
                    "Unable to resolve task GitHub credential",
                    extra={"error_type": type(exc).__name__},
                )
                continue
            if (
                record
                and record.task_id == task_id
                and record.required_scope == SecretScope.GIT_PUSH
                and record.exposure_policy == SecretExposurePolicy.BROKER_ONLY
                and record.value
            ):
                return record.value

    if include_environment:
        return os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    return None
