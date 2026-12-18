"""Shared configuration for API system-wide settings."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from apps.runtime import coerce_non_negative_int_env, coerce_positive_int_env, is_enabled
from orchestrator.github_repo import github_repo_spec_from_url
from orchestrator.repository_config import load_repository_config
from sandbox.container import DEFAULT_SANDBOX_IMAGE
from sandbox.workspace import default_workspace_root

DEFAULT_SCOUT_TASK_TEXT = (
    "Scout this repository for small, low-risk improvement proposals. "
    "Do not modify files. Produce concise findings with evidence, "
    "expected impact, and suggested verification."
)

DEFAULT_RETENTION_SECONDS: int = 7 * 24 * 60 * 60
MAX_EVALUATION_RETENTION_SECONDS: int = 259_200


def resolve_retention_seconds(environ: Mapping[str, str]) -> int:
    """Resolve retention seconds with evaluation-mode bounds enforcement."""
    post_terminal_eval = is_enabled(
        environ.get("CODE_AGENT_ENABLE_POST_TERMINAL_QUALITY_EVALUATION_MODE"),
        default=False,
    )
    raw = environ.get("CODE_AGENT_RETENTION_SECONDS")
    if raw is not None and raw.strip():
        stripped = raw.strip()
        if post_terminal_eval:
            try:
                val = int(stripped)
            except ValueError as exc:
                raise ValueError(
                    f"CODE_AGENT_RETENTION_SECONDS must be a valid integer, got {stripped!r}"
                ) from exc
            if val < 1 or val > MAX_EVALUATION_RETENTION_SECONDS:
                raise ValueError(
                    f"CODE_AGENT_RETENTION_SECONDS ({val}) must be between 1 and "
                    f"{MAX_EVALUATION_RETENTION_SECONDS} (72 hours) when "
                    "CODE_AGENT_ENABLE_POST_TERMINAL_QUALITY_EVALUATION_MODE is enabled."
                )
            return val
        return coerce_positive_int_env(stripped, default=DEFAULT_RETENTION_SECONDS)
    if post_terminal_eval:
        return MAX_EVALUATION_RETENTION_SECONDS
    return DEFAULT_RETENTION_SECONDS


def _parse_repo_map(repo_str: str) -> dict[str, str]:
    """Parse comma-separated key:url pairs into a repository registry."""
    repos: dict[str, str] = {}
    if not repo_str:
        return repos
    for pair in repo_str.split(","):
        if ":" not in pair:
            continue
        key, url = pair.split(":", 1)
        key = key.strip()
        url = url.strip()
        if key and url:
            repos[key] = url
    return repos


@dataclass(frozen=True, slots=True)
class SystemConfig:
    """Consolidated system-level configuration."""

    default_image: str
    workspace_root: str
    scout_scheduler_enabled: bool = False
    scout_idle_trigger_minutes: int = 30
    scout_schedule_interval_minutes: int = 1440
    ci_polling_enabled: bool = False
    ci_polling_interval_minutes: int = 15
    ci_polling_log_limit_bytes: int = 50000
    ci_polling_llm_profile: str | None = None
    review_comment_max_repair_passes: int = 3
    scout_task_text: str = DEFAULT_SCOUT_TASK_TEXT
    scout_repo_key: str | None = None
    scout_branch: str | None = None
    telegram_default_repo_key: str | None = None
    webhook_default_repo_key: str | None = None
    allowed_repos: dict[str, str] = field(default_factory=dict)
    scout_allowed_repos: dict[str, str] = field(default_factory=dict)
    retention_seconds: int = DEFAULT_RETENTION_SECONDS
    github_owner_login: str | None = None
    github_issue_label: str = "code-agent"
    worker_reliability_review_enabled: bool = False
    worker_reliability_review_profile: str | None = None
    worker_reliability_review_repo_key: str | None = None

    @classmethod
    def load_from_env(cls, env: Mapping[str, str] | None = None) -> SystemConfig:
        """Load and normalize system configuration from environment variables."""
        environ = env if env is not None else os.environ
        image = environ.get("CODE_AGENT_SANDBOX_IMAGE", "").strip() or DEFAULT_SANDBOX_IMAGE
        workspace_root = environ.get("CODE_AGENT_WORKSPACE_ROOT", "").strip() or str(
            default_workspace_root(environ)
        )

        allowed_repos_str = environ.get("CODE_AGENT_ALLOWED_REPOS", "").strip()
        scout_allowed_repos_str = environ.get("CODE_AGENT_SCOUT_ALLOWED_REPOS", "").strip()

        allowed_repos = _parse_repo_map(allowed_repos_str)
        scout_allowed_repos = _parse_repo_map(scout_allowed_repos_str)
        for key, url in scout_allowed_repos.items():
            allowed_repos.setdefault(key, url)
        for key, registration in load_repository_config(environ).repos.items():
            if allowed_repos.setdefault(key, registration.url) != registration.url:
                raise ValueError(f"Conflicting repository URLs configured for key {key!r}")

        return cls(
            default_image=image,
            workspace_root=workspace_root,
            scout_scheduler_enabled=is_enabled(
                environ.get("CODE_AGENT_SCOUT_SCHEDULER_ENABLED"), default=False
            ),
            scout_idle_trigger_minutes=coerce_non_negative_int_env(
                environ.get("CODE_AGENT_SCOUT_IDLE_MINUTES"), default=30
            ),
            scout_schedule_interval_minutes=coerce_non_negative_int_env(
                environ.get("CODE_AGENT_SCOUT_SCHEDULE_INTERVAL_MINUTES"), default=1440
            ),
            ci_polling_enabled=is_enabled(
                environ.get("CODE_AGENT_CI_POLLING_ENABLED"), default=False
            ),
            ci_polling_interval_minutes=coerce_non_negative_int_env(
                environ.get("CODE_AGENT_CI_POLLING_INTERVAL_MINUTES"), default=15
            ),
            ci_polling_log_limit_bytes=coerce_non_negative_int_env(
                environ.get("CODE_AGENT_CI_POLLING_LOG_LIMIT_BYTES"), default=50000
            ),
            ci_polling_llm_profile=(
                (environ.get("CODE_AGENT_CI_POLLING_LLM_PROFILE") or "").strip() or None
            ),
            review_comment_max_repair_passes=coerce_non_negative_int_env(
                environ.get("CODE_AGENT_REVIEW_COMMENT_MAX_REPAIR_PASSES"), default=3
            ),
            scout_task_text=environ.get("CODE_AGENT_SCOUT_TASK_TEXT", "").strip()
            or DEFAULT_SCOUT_TASK_TEXT,
            scout_repo_key=(
                environ.get("CODE_AGENT_SCOUT_REPO_KEY")
                or environ.get("CODE_AGENT_SCOUT_REPO_URL")
                or ""
            ).strip()
            or None,
            scout_branch=(environ.get("CODE_AGENT_SCOUT_BRANCH") or "").strip() or None,
            telegram_default_repo_key=(
                environ.get("CODE_AGENT_TELEGRAM_DEFAULT_REPO_KEY") or ""
            ).strip()
            or None,
            webhook_default_repo_key=(
                environ.get("CODE_AGENT_WEBHOOK_DEFAULT_REPO_KEY") or ""
            ).strip()
            or None,
            allowed_repos=allowed_repos,
            scout_allowed_repos=scout_allowed_repos,
            retention_seconds=resolve_retention_seconds(environ),
            github_owner_login=(environ.get("CODE_AGENT_GITHUB_OWNER_LOGIN") or "").strip() or None,
            github_issue_label=(environ.get("CODE_AGENT_GITHUB_ISSUE_LABEL") or "").strip()
            or "code-agent",
            worker_reliability_review_enabled=is_enabled(
                environ.get("CODE_AGENT_WORKER_RELIABILITY_REVIEW_ENABLED"), default=False
            ),
            worker_reliability_review_profile=(
                environ.get("CODE_AGENT_WORKER_RELIABILITY_REVIEW_PROFILE", "").strip() or None
            ),
            worker_reliability_review_repo_key=(
                environ.get("CODE_AGENT_WORKER_RELIABILITY_REVIEW_REPO_KEY", "").strip() or None
            ),
        )

    def resolve_repo_key(self, key: str | None) -> str | None:
        """Resolve a repo key to a URL using the allowed_repos registry."""
        if not key:
            return None
        return self.allowed_repos.get(key)

    def resolve_github_repo_url(self, repo_full_name_or_url: str | None) -> str | None:
        """Resolve a GitHub repo name or URL against the allowed_repos registry."""
        if not repo_full_name_or_url:
            return None
        spec = github_repo_spec_from_url(repo_full_name_or_url)
        if not spec:
            return None
        spec_lower = spec.lower()
        for configured_url in self.allowed_repos.values():
            configured_spec = github_repo_spec_from_url(configured_url)
            if configured_spec and configured_spec.lower() == spec_lower:
                return configured_url
        for key, configured_url in self.allowed_repos.items():
            key_spec = github_repo_spec_from_url(key)
            if key_spec and key_spec.lower() == spec_lower:
                return configured_url
        return None
