"""Worker-owned lease state for one private Codex gateway."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import shutil
import tempfile
import time
from pathlib import Path

from sandbox.provider_stager import provider_credential_path

MANAGED_CODEX_HOME_ENV = "CODE_AGENT_CODEX_MANAGED_LOGIN_DIR"
LEASE_SECONDS = 30 * 60
_GATEWAY_URL = "http://native-egress-proxy:8080/v1"
_STATE = "lease.json"


def managed_codex_login_home() -> Path | None:
    """Return the worker's operator-configured Docker bind source."""
    value = os.environ.get(MANAGED_CODEX_HOME_ENV, "").strip()
    return Path(value) if value else None


class CodexLeaseExpired(RuntimeError):
    """The worker missed the lease renewal window."""


class CodexTaskLease:
    """The task reads a bearer value. Only the worker can update its deadline."""

    def __init__(self, workspace: Path, model: str) -> None:
        if not model or not model.strip():
            raise ValueError("Managed Codex execution requires a resolved model")
        self.directory = Path(
            tempfile.mkdtemp(prefix=".codex-lease-", dir=workspace.resolve().parent)
        )
        self.token = secrets.token_urlsafe(32)
        self.model = model
        self._renew_at = 0.0
        self._deadline = 0.0
        self._closed = False

    def renew(self) -> None:
        now = time.monotonic()
        if self._closed or now < self._renew_at:
            return
        if self._deadline and now >= self._deadline:
            raise CodexLeaseExpired("The managed Codex task lease expired")
        payload = {
            "token_hash": hashlib.sha256(self.token.encode()).hexdigest(),
            "expires_at": now + LEASE_SECONDS,
            "model": self.model,
        }
        temporary = self.directory / ".lease.new"
        temporary.write_text(json.dumps(payload), encoding="utf-8")
        temporary.replace(self.directory / _STATE)
        self._deadline = now + LEASE_SECONDS
        self._renew_at = now + LEASE_SECONDS / 2

    def stage_config(self, agent_home: Path) -> Path:
        config = provider_credential_path(agent_home, ".codex/config.toml")
        config.parent.mkdir(parents=True, exist_ok=True)
        with config.open("x", encoding="utf-8") as output:
            output.write(
                'model_provider = "code_agent_lease"\n'
                'web_search = "disabled"\n'
                "[model_providers.code_agent_lease]\n"
                'name = "Code Agent Codex Gateway"\n'
                f'base_url = "{_GATEWAY_URL}"\n'
                'wire_api = "responses"\n'
                "supports_websockets = false\n"
                "request_max_retries = 0\n"
                "stream_max_retries = 0\n"
                f'experimental_bearer_token = "{self.token}"\n'
            )
        config.chmod(0o600)
        return config

    def revoke(self) -> None:
        if not self._closed:
            (self.directory / _STATE).unlink(missing_ok=True)
            self._closed = True

    def close(self) -> None:
        self.revoke()
        if self.directory.exists():
            shutil.rmtree(self.directory)


def authorized_model(directory: Path, authorization: str | None) -> str | None:
    """Read the current deadline every time so renewals and revocation are immediate."""
    if not authorization or not authorization.startswith("Bearer "):
        return None
    try:
        state = json.loads((directory / _STATE).read_text(encoding="utf-8"))
        expires = state["expires_at"]
        if (
            not isinstance(expires, int | float)
            or isinstance(expires, bool)
            or not math.isfinite(expires)
            or time.monotonic() >= expires
        ):
            return None
        digest = hashlib.sha256(authorization[7:].encode()).hexdigest()
        if hmac.compare_digest(state["token_hash"], digest) and isinstance(state["model"], str):
            return state["model"]
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return None
    return None
