"""Read-only subscription quota snapshots for Antigravity and Codex."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

_PERCENT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*%\s*$")


class QuotaWindow(BaseModel):
    """Normalized remaining/used percentage for one provider quota window."""

    model_config = ConfigDict(extra="forbid")

    bucket: str
    label: str
    window_kind: Literal["five_hour", "weekly", "other"] = "other"
    remaining_percent: float | None = None
    used_percent: float | None = None
    resets_at: str | None = None


class ProviderQuotaSnapshot(BaseModel):
    """Sanitized point-in-time subscription quota snapshot for one provider."""

    model_config = ConfigDict(extra="forbid")

    provider: Literal["antigravity", "codex"]
    status: Literal["ok", "unavailable"]
    reason: str | None = None
    plan_type: str | None = None
    windows: list[QuotaWindow] = Field(default_factory=list)


def _classify_window_label(label: str) -> Literal["five_hour", "weekly", "other"]:
    lowered = label.lower()
    if "weekly" in lowered:
        return "weekly"
    if "five hour" in lowered or "5-hour" in lowered or "5 hour" in lowered:
        return "five_hour"
    return "other"


def _classify_codex_minutes(minutes: Any) -> Literal["five_hour", "weekly", "other"]:
    if minutes == 300:
        return "five_hour"
    if minutes == 10080:
        return "weekly"
    return "other"


def parse_antigravity_quota_output(stdout: str) -> ProviderQuotaSnapshot:
    """Parse tab-separated `agy usage` output into normalized quota windows."""
    windows: list[QuotaWindow] = []
    for raw_line in (stdout or "").splitlines():
        line = raw_line.strip()
        if not line or "\t" not in line:
            continue
        parts = [part.strip() for part in line.split("\t")]
        if len(parts) < 3:
            continue
        bucket, label, raw_pct = parts[0], parts[1], parts[2]
        resets_at = parts[3] if len(parts) >= 4 and parts[3] else None
        match = _PERCENT_RE.match(raw_pct)
        if not match:
            continue
        remaining = max(0.0, min(100.0, float(match.group(1))))
        windows.append(
            QuotaWindow(
                bucket=bucket,
                label=label,
                window_kind=_classify_window_label(label),
                remaining_percent=round(remaining, 1),
                used_percent=round(100.0 - remaining, 1),
                resets_at=resets_at,
            )
        )
    if not windows:
        return ProviderQuotaSnapshot(
            provider="antigravity", status="unavailable", reason="empty_or_unrecognized_output"
        )
    return ProviderQuotaSnapshot(provider="antigravity", status="ok", windows=windows)


def _epoch_to_iso(value: Any) -> str | None:
    if isinstance(value, int | float) and not isinstance(value, bool) and value > 0:
        return datetime.fromtimestamp(float(value), tz=UTC).isoformat()
    return None


def _parse_codex_bucket(bucket_name: str, raw: Any) -> QuotaWindow | None:
    if not isinstance(raw, dict):
        return None
    used_raw = raw.get("usedPercent")
    if not isinstance(used_raw, int | float) or isinstance(used_raw, bool):
        return None
    used = max(0.0, min(100.0, float(used_raw)))
    kind = _classify_codex_minutes(raw.get("windowDurationMins"))
    label = (
        "Five Hour Limit"
        if kind == "five_hour"
        else "Weekly Limit"
        if kind == "weekly"
        else bucket_name
    )
    return QuotaWindow(
        bucket="codex",
        label=label,
        window_kind=kind,
        remaining_percent=round(100.0 - used, 1),
        used_percent=round(used, 1),
        resets_at=_epoch_to_iso(raw.get("resetsAt")),
    )


def parse_codex_rate_limits_response(payload: dict[str, Any]) -> ProviderQuotaSnapshot:
    """Parse `account/rateLimits/read` JSON-RPC response without retaining accountId."""
    result = payload.get("result")
    rate_limits = result.get("rateLimits") if isinstance(result, dict) else None
    if not isinstance(rate_limits, dict):
        return ProviderQuotaSnapshot(
            provider="codex", status="unavailable", reason="missing_rate_limits"
        )
    windows: list[QuotaWindow] = []
    for key in ("primary", "secondary"):
        parsed = _parse_codex_bucket(key, rate_limits.get(key))
        if parsed is not None:
            windows.append(parsed)
    if not windows:
        return ProviderQuotaSnapshot(
            provider="codex", status="unavailable", reason="no_quota_windows"
        )
    plan_raw = rate_limits.get("planType")
    plan_type = plan_raw.strip() if isinstance(plan_raw, str) and plan_raw.strip() else None
    return ProviderQuotaSnapshot(
        provider="codex", status="ok", plan_type=plan_type, windows=windows
    )


def capture_antigravity_quota(
    *, cli_bin: str | None = None, timeout_seconds: int = 15
) -> ProviderQuotaSnapshot:
    """Execute `agy usage` read-only and return sanitized quota windows."""
    binary = (cli_bin or os.environ.get("CODE_AGENT_ANTIGRAVITY_CLI_BIN") or "agy").strip()
    try:
        proc = subprocess.run(
            [binary, "usage"],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except FileNotFoundError:
        return ProviderQuotaSnapshot(
            provider="antigravity", status="unavailable", reason="cli_not_found"
        )
    except subprocess.TimeoutExpired:
        return ProviderQuotaSnapshot(provider="antigravity", status="unavailable", reason="timeout")
    except OSError:
        return ProviderQuotaSnapshot(
            provider="antigravity", status="unavailable", reason="execution_error"
        )
    if proc.returncode != 0:
        return ProviderQuotaSnapshot(
            provider="antigravity", status="unavailable", reason=f"exit_code_{proc.returncode}"
        )
    return parse_antigravity_quota_output(proc.stdout)


def _resolve_codex_auth_file(explicit: Path | None) -> Path | None:
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(explicit)
    env_file = (os.environ.get("CODE_AGENT_CODEX_QUOTA_AUTH_FILE") or "").strip()
    if env_file:
        candidates.append(Path(env_file))
    codex_home = (os.environ.get("CODEX_HOME") or "").strip()
    if codex_home:
        candidates.append(Path(codex_home) / "auth.json")
    candidates.append(Path("/root/.codex/auth.json"))
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def _query_codex_rate_limits_rpc(
    binary: str, codex_home: Path, timeout_seconds: int
) -> dict[str, Any] | None:
    env = dict(os.environ)
    env["CODEX_HOME"] = str(codex_home)
    proc = subprocess.Popen(
        [binary, "app-server", "--stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        init_msg = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {"name": "code-agent-metrics", "version": "0.1.0"}},
        }
        proc.stdin.write(json.dumps(init_msg) + "\n")
        proc.stdin.flush()
        for _ in range(15):
            line = proc.stdout.readline()
            if not line:
                return None
            obj = json.loads(line)
            if isinstance(obj, dict) and obj.get("id") == 1:
                break
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "initialized"}) + "\n")
        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read"}) + "\n"
        )
        proc.stdin.flush()
        for _ in range(15):
            line = proc.stdout.readline()
            if not line:
                return None
            obj = json.loads(line)
            if isinstance(obj, dict) and obj.get("id") == 2:
                return obj
        return None
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=min(3, timeout_seconds))
        except subprocess.TimeoutExpired:
            proc.kill()


def capture_codex_quota(
    *,
    cli_bin: str | None = None,
    auth_file: Path | None = None,
    timeout_seconds: int = 20,
) -> ProviderQuotaSnapshot:
    """Query Codex `account/rateLimits/read` via an isolated temporary CODEX_HOME."""
    binary = (cli_bin or os.environ.get("CODE_AGENT_CODEX_CLI_BIN") or "codex").strip()
    source_auth = _resolve_codex_auth_file(auth_file)
    if source_auth is None:
        return ProviderQuotaSnapshot(
            provider="codex", status="unavailable", reason="auth_not_mounted"
        )
    try:
        with tempfile.TemporaryDirectory(prefix="codex-quota-") as tmpdir:
            tmp_home = Path(tmpdir)
            dest = tmp_home / "auth.json"
            shutil.copyfile(source_auth, dest)
            dest.chmod(0o600)
            payload = _query_codex_rate_limits_rpc(binary, tmp_home, timeout_seconds)
    except FileNotFoundError:
        return ProviderQuotaSnapshot(provider="codex", status="unavailable", reason="cli_not_found")
    except subprocess.TimeoutExpired:
        return ProviderQuotaSnapshot(provider="codex", status="unavailable", reason="timeout")
    except (OSError, ValueError, json.JSONDecodeError):
        return ProviderQuotaSnapshot(
            provider="codex", status="unavailable", reason="execution_error"
        )
    if payload is None:
        return ProviderQuotaSnapshot(
            provider="codex", status="unavailable", reason="empty_response"
        )
    return parse_codex_rate_limits_response(payload)


def collect_provider_quotas() -> dict[str, dict[str, Any]]:
    """Collect best-effort sanitized quota snapshots without failing reliability refreshes."""
    snapshots: dict[str, dict[str, Any]] = {}
    for name, collector in (
        ("antigravity", capture_antigravity_quota),
        ("codex", capture_codex_quota),
    ):
        try:
            snapshots[name] = collector().model_dump(mode="json")
        except Exception:
            logger.exception("Failed collecting %s quota snapshot", name)
            snapshots[name] = ProviderQuotaSnapshot(
                provider=name,  # type: ignore[arg-type]
                status="unavailable",
                reason="collector_error",
            ).model_dump(mode="json")
    return snapshots
