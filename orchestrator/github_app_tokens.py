"""Broker-only GitHub App installation token minting and caching."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import jwt

from orchestrator.repository_config import load_repository_config

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GitHubAppConfig:
    app_id: str
    private_key_pem: str
    default_installation_id: str | None = None
    installation_ids: Mapping[str, str] = field(default_factory=dict)


def load_github_app_config(
    env: Mapping[str, str] | None = None,
) -> GitHubAppConfig | None:
    """Load App credentials and optional installation routing from the environment."""
    values = env if env is not None else os.environ
    app_id = values.get("CODE_AGENT_GITHUB_APP_ID", "").strip()
    private_key = values.get("CODE_AGENT_GITHUB_APP_PRIVATE_KEY", "")
    if private_key:
        private_key = private_key.replace("\\n", "\n")
    else:
        key_path = values.get("CODE_AGENT_GITHUB_APP_PRIVATE_KEY_PATH", "").strip()
        if key_path:
            try:
                with open(key_path, encoding="utf-8") as key_file:
                    private_key = key_file.read()
            except OSError as exc:
                logger.warning(
                    "Unable to read GitHub App private key file",
                    extra={"error_type": type(exc).__name__},
                )
    if not app_id or not private_key:
        return None
    mappings: dict[str, str] = {}
    for item in values.get("CODE_AGENT_GITHUB_APP_INSTALLATION_IDS", "").split(","):
        key, separator, installation_id = item.strip().partition(":")
        if separator and "/" in key and key.split("/", 1)[0] and key.split("/", 1)[1]:
            mappings[key.lower()] = installation_id.strip()
        elif separator and key:
            mappings[key.lower()] = installation_id.strip()
    for repo, installation_id in load_repository_config(values).github_app_installations().items():
        if mappings.setdefault(repo, installation_id) != installation_id:
            raise ValueError(f"Conflicting GitHub App installations configured for {repo!r}")
    return GitHubAppConfig(
        app_id=app_id,
        private_key_pem=private_key,
        default_installation_id=values.get("CODE_AGENT_GITHUB_APP_INSTALLATION_ID") or None,
        installation_ids=mappings,
    )


def resolve_installation_id(config: GitHubAppConfig, repo_spec: str | None) -> str | None:
    """Select repository, owner, then default installation ID."""
    if repo_spec:
        normalized = repo_spec.strip().lower()
        if normalized in config.installation_ids:
            return config.installation_ids[normalized]
        owner, separator, _ = normalized.partition("/")
        if separator and owner in config.installation_ids:
            return config.installation_ids[owner]
        if not separator and normalized in config.installation_ids:
            return config.installation_ids[normalized]
    return config.default_installation_id


def build_app_jwt(app_id: str, private_key_pem: str, *, now: int | None = None) -> str:
    """Sign a short-lived RS256 GitHub App JWT."""
    issued_at = int(time.time()) if now is None else now
    return jwt.encode(
        {"iat": issued_at - 60, "exp": issued_at + 540, "iss": app_id},
        private_key_pem,
        algorithm="RS256",
    )


class GitHubAppTokenCache:
    """Thread-safe process-local cache for installation tokens."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tokens: dict[tuple[str, str, str], tuple[str, float]] = {}

    def get(self, key: tuple[str, str, str], now: float) -> str | None:
        with self._lock:
            cached = self._tokens.get(key)
            if cached is None or cached[1] - now <= 120:
                return None
            return cached[0]

    def put(self, key: tuple[str, str, str], token: str, expires_at: float) -> None:
        with self._lock:
            self._tokens[key] = (token, expires_at)


_TOKEN_CACHE = GitHubAppTokenCache()


def _repository_name(repo_spec: str | None) -> str | None:
    if not repo_spec:
        return None
    parts = repo_spec.strip().split("/", 1)
    return parts[1] if len(parts) == 2 and all(parts) else None


def _parse_expiration(value: Any) -> float:
    if not isinstance(value, str):
        raise ValueError("GitHub token response has no expiration")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def mint_installation_token(
    config: GitHubAppConfig,
    *,
    repo_spec: str | None = None,
    timeout_seconds: int = 30,
    now: float | None = None,
) -> str | None:
    """Mint or return a cached token for the matching installation."""
    installation_id = resolve_installation_id(config, repo_spec)
    if not installation_id:
        return None
    current_time = time.time() if now is None else now
    key = (config.app_id, installation_id, repo_spec or "")
    cached_token = _TOKEN_CACHE.get(key, current_time)
    if cached_token:
        return cached_token
    try:
        app_jwt = build_app_jwt(config.app_id, config.private_key_pem, now=int(current_time))
        repository = _repository_name(repo_spec)
        body = json.dumps({"repositories": [repository]}).encode() if repository else None
        request = Request(
            f"https://api.github.com/app/installations/{installation_id}/access_tokens",
            data=body,
            method="POST",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {app_jwt}",
                "User-Agent": "code-agent-github-app",
                "X-GitHub-Api-Version": "2022-11-28",
                **({"Content-Type": "application/json"} if body else {}),
            },
        )
        with urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310 - fixed GitHub API host
            payload = json.load(response)
        token = payload.get("token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise ValueError("GitHub token response has no token")
        _TOKEN_CACHE.put(key, token, _parse_expiration(payload.get("expires_at")))
        return token
    except (HTTPError, OSError, TimeoutError, ValueError, TypeError, jwt.PyJWTError) as exc:
        logger.warning(
            "GitHub App installation token exchange failed",
            extra={"error_type": type(exc).__name__},
        )
        return None


def resolve_github_app_installation_token(
    *, repo_spec: str | None = None, env: Mapping[str, str] | None = None
) -> str | None:
    """Load configured App credentials and mint a broker-side installation token."""
    config = load_github_app_config(env)
    return mint_installation_token(config, repo_spec=repo_spec) if config else None
