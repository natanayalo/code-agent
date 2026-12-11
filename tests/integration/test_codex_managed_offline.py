"""Exercise the actual executor and Codex CLI through a disconnected task gateway."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

from db.enums import WorkerRuntimeMode
from orchestrator.nodes.provisioning import build_init_environment_node
from orchestrator.provider_diagnostics import ProviderDiagnosticsService, resolve_execution_context
from orchestrator.state import OrchestratorState
from orchestrator.task_spec import build_task_spec
from sandbox import WorkspaceManager
from sandbox.codex_lease import MANAGED_CODEX_HOME_ENV
from sandbox.native_agent_executor import (
    DockerNativeAgentExecutor,
    native_executor_workspace_handle,
)
from tests.integration.codex_managed_fake_gateway import MODEL, OUTPUT, save_login
from workers import CodexCliWorker, ShellWorker, WorkerRequest
from workers.cli_runtime import CliRuntimeSettings
from workers.codex_exec_adapter import CodexExecCliRuntimeAdapter


class _OfflineExecutor(DockerNativeAgentExecutor):
    def _docker(self, command: list[str], *, timeout: int = 30) -> subprocess.CompletedProcess[str]:
        if command[:2] == ["network", "connect"]:
            assert command[2] == "bridge"
            # Leave the real task gateway on its --internal network.
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[-1] == "sandbox.codex_gateway":
            command = [*command[:-1], "tests.integration.codex_managed_fake_gateway"]
        result = super()._docker(command, timeout=timeout)
        if command[0] == "create":
            assert result.returncode == 0, result.stderr
        return result


def _initialize_scout(root: Path, workspace_id: str, task_id: str) -> None:
    goal = "Read the fixture repository and report findings"
    repo_url = "https://example.invalid/offline-scout"
    constraints = {"task_type": "scout", "read_only": True}
    state = OrchestratorState(
        task={
            "task_id": task_id,
            "repo_url": repo_url,
            "task_text": goal,
            "constraints": constraints,
        },
        task_spec=build_task_spec(
            task_text=goal, repo_url=repo_url, target_branch="master", constraints=constraints
        ),
        dispatch={"workspace_id": workspace_id},
    )
    node = build_init_environment_node(WorkspaceManager(root), ShellWorker(workspace_root=root))
    result = asyncio.run(node(state))
    assert result["result"] is None, getattr(result["result"], "summary", "")
    assert any("skipped for scout" in update for update in result["progress_updates"])


def _exercise(
    tmp_path: Path, image: str, *, cancel: bool, scratch_namespace: str | None = None
) -> None:
    tmp_path.mkdir()
    workspace = tmp_path / "workspace"
    repo = workspace / "repo"
    repo.mkdir(parents=True)
    # Make the fixture writable before mounting it so the probe checks the bind mount.
    os.chown(repo, 65532, 65532)
    home = tmp_path / "dedicated-login"
    home.mkdir(mode=0o700)
    save_login(home, "initial")
    task_id = "offline-codex-proof"
    request = native_executor_workspace_handle(
        workspace_path=workspace, repo_path=repo, task_id=task_id
    )
    if not cancel:
        (repo / "requirements.txt").write_text("synthetic-only\n", encoding="utf-8")
        _initialize_scout(tmp_path, request.workspace_id, task_id)
        assert not (repo / ".venv").exists()
    os.environ[MANAGED_CODEX_HOME_ENV] = str(home)
    worker = CodexCliWorker(
        runtime_adapter=CodexExecCliRuntimeAdapter(model=MODEL, env={}),
        workspace_root=tmp_path,
        trusted_repo_patterns=[r"^https://example\.invalid/offline-scout$"],
    )
    run, _ = worker._prepare_native_agent_run_request(
        WorkerRequest(
            task_text="Return the offline marker.",
            repo_url="https://example.invalid/offline-scout",
            read_only=True,
            scratch_namespace=scratch_namespace,
        ),
        request,
        CliRuntimeSettings(),
        WorkerRuntimeMode.NATIVE_AGENT,
        None,
    )
    assert run.artifact_root and run.final_message_path
    assert run.command[run.command.index("--sandbox") + 1] == "danger-full-access"
    command = [
        "/bin/sh",
        "-ec",
        "test ! -e /run/code-agent/codex-login && test ! -e /run/code-agent/codex-lease && "
        "test ! -S /var/run/docker.sock && test ! -w /app && "
        'test ! -e "$CODEX_HOME/auth.json" && test ! -w "$PWD" && test ! -w "$1" && '
        'shift && exec "$@"',
        "managed-codex-test",
        str(run.artifact_root),
        *run.command,
    ]
    if cancel:
        command = ["/bin/sh", "-c", "sleep 60"]
    result = _OfflineExecutor(image=image).run(
        command=command,
        prompt=None if cancel else "Return the offline marker.",
        workspace=request,
        artifact_root=run.artifact_root,
        environment={},
        timeout_seconds=45,
        scratch_namespace=scratch_namespace,
        cancel_requested=lambda: cancel,
        redactor=None,
        context=run.context,
    )

    manifest = json.loads(result.manifest_path.read_text())
    assert manifest["network_policy"] == "private_codex_gateway"
    assert manifest["provider_auth_scope"] == "renewable_task_lease"
    assert manifest["workspace_mode"] == "read_only"
    assert manifest["cleanup"] == "removed", manifest["cleanup"]
    assert not list(tmp_path.glob(".codex-lease-*"))
    if cancel:
        assert result.termination_reason == "cancelled"
        assert ".initial" in (home / "auth.json").read_text()
    else:
        assert result.completed.returncode == 0, result.completed.stderr
        assert run.final_message_path.read_text(encoding="utf-8").strip() == OUTPUT
        assert not (repo / ".outer-sandbox-write-probe").exists()
        assert ".renewed" in (home / "auth.json").read_text()


def main() -> None:
    root = Path(os.environ["CODE_AGENT_CODEX_OFFLINE_WORKSPACE"])
    image = os.environ["CODE_AGENT_CODEX_OFFLINE_IMAGE"]
    os.environ[MANAGED_CODEX_HOME_ENV] = str(root / "success" / "dedicated-login")
    os.environ["CODE_AGENT_CODEX_AUTH_DIR"] = str(root / "absent-legacy-login")
    context = resolve_execution_context(
        object(), WorkerRequest(task_text="Read the fixture repository"), worker_type="codex"
    )
    credential_check = ProviderDiagnosticsService().check_credentials(context)
    assert not credential_check.blocking and credential_check.probe_result == "unverified"
    print("PASS: dispatch recognizes the managed login without a worker-local credential file.")
    _exercise(root / "success", image, cancel=False)
    _exercise(root / "node-scoped", image, cancel=False, scratch_namespace="offline-node")
    print("PASS: both scouts ran Codex shell commands and the read-only mounts blocked writes.")
    print("PASS: lockfile-free scouts recovered from a synthetic OAuth 401.")
    _exercise(root / "cancel", image, cancel=True)
    print("PASS: cancellation revoked the lease and cleaned up the disposable Docker network.")


if __name__ == "__main__":
    main()
