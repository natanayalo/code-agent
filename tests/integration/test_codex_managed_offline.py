"""Exercise the actual executor and Codex CLI through a disconnected task gateway."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path

from orchestrator.nodes.provisioning import build_init_environment_node
from orchestrator.provider_diagnostics import ProviderDiagnosticsService, resolve_execution_context
from orchestrator.state import OrchestratorState
from orchestrator.task_spec import build_task_spec
from sandbox import WorkspaceManager
from sandbox.capability import FileSystemAccessPolicy, NetworkEgressPolicy, SandboxCapabilityGrant
from sandbox.codex_lease import MANAGED_CODEX_HOME_ENV
from sandbox.native_agent_executor import (
    DockerNativeAgentExecutor,
    native_executor_workspace_handle,
)
from sandbox.provider_bootstrap import ProviderBootstrap
from sandbox.secrets import SecretRegistry, SecretResolver
from sandbox.trusted_context import TrustedSandboxExecutionContext
from tests.integration.codex_managed_fake_gateway import MODEL, OUTPUT, save_login
from workers import ShellWorker
from workers.base import WorkerRequest


class _OfflineExecutor(DockerNativeAgentExecutor):
    def _docker(self, command: list[str], *, timeout: int = 30) -> subprocess.CompletedProcess[str]:
        if command[:2] == ["network", "connect"]:
            assert command[2] == "bridge"
            # Leave the real task gateway on its --internal network.
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[-1] == "sandbox.codex_gateway":
            command = [*command[:-1], "tests.integration.codex_managed_fake_gateway"]
        return super()._docker(command, timeout=timeout)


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


def _exercise(tmp_path: Path, image: str, *, cancel: bool) -> None:
    tmp_path.mkdir()
    workspace = tmp_path / "workspace"
    repo = workspace / "repo"
    repo.mkdir(parents=True)
    home = tmp_path / "dedicated-login"
    home.mkdir(mode=0o700)
    save_login(home, "initial")
    artifacts = workspace / ".code-agent" / "artifacts"
    task_id = "offline-codex-proof"
    request = native_executor_workspace_handle(
        workspace_path=workspace, repo_path=repo, task_id=task_id
    )
    if not cancel:
        (repo / "requirements.txt").write_text("synthetic-only\n", encoding="utf-8")
        _initialize_scout(tmp_path, request.workspace_id, task_id)
        assert not (repo / ".venv").exists()
    context = TrustedSandboxExecutionContext(
        grant=SandboxCapabilityGrant(
            network=NetworkEgressPolicy.ALLOWLISTED_HOSTS,
            filesystem=FileSystemAccessPolicy.READ_ONLY,
            allowed_egress_hosts=("chatgpt.com",),
        ),
        task_id=task_id,
        secret_resolver=SecretResolver(SecretRegistry(), env={}),
        provider_bootstrap=ProviderBootstrap([], {}, {}, ()),
    )
    command = [
        "/bin/sh",
        "-ec",
        "test ! -e /run/code-agent/codex-login && test ! -e /run/code-agent/codex-lease && "
        'test ! -e "$CODEX_HOME/auth.json" && exec codex exec --skip-git-repo-check '
        '--sandbox read-only --color never --ephemeral --json -m "$1" -',
        "managed-codex-test",
        MODEL,
    ]
    if cancel:
        command = ["/bin/sh", "-c", "sleep 60"]
    result = _OfflineExecutor(image=image).run(
        command=command,
        prompt=None if cancel else "Return the offline marker.",
        workspace=request,
        artifact_root=artifacts,
        environment={},
        timeout_seconds=45,
        scratch_namespace=None,
        cancel_requested=lambda: cancel,
        redactor=None,
        context=replace(context, managed_codex_home=home, codex_model=MODEL),
    )

    manifest = json.loads(result.manifest_path.read_text())
    assert manifest["network_policy"] == "private_codex_gateway"
    assert manifest["provider_auth_scope"] == "renewable_task_lease"
    assert manifest["cleanup"] == "removed", manifest["cleanup"]
    assert not list(tmp_path.glob(".codex-lease-*"))
    if cancel:
        assert result.termination_reason == "cancelled"
        assert ".initial" in (home / "auth.json").read_text()
    else:
        assert result.completed.returncode == 0, result.completed.stderr
        assert OUTPUT in result.completed.stdout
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
    print("PASS: lockfile-free scout reached Codex and recovered from a synthetic OAuth 401.")
    _exercise(root / "cancel", image, cancel=True)
    print("PASS: cancellation revoked the lease and cleaned up the disposable Docker network.")


if __name__ == "__main__":
    main()
