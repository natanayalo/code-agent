"""Unit tests to increase coverage of codex_cli_worker_native."""

from unittest.mock import MagicMock

from sandbox.secrets import SecretExposurePolicy, SecretRef
from sandbox.workspace import WorkspaceCleanupPolicy, WorkspaceHandle
from workers import CodexCliWorker
from workers.base import WorkerRequest, WorkerRuntimeMode
from workers.cli_runtime_types import CliRuntimeSettings
from workers.codex_cli_worker_native import CodexCliWorkerNativeMixin
from workers.native_agent_runner import NativeAgentRunResult


def test_codex_native_prepare_request_secret_refs(monkeypatch, tmp_path):
    class FakeCodexWorker(CodexCliWorkerNativeMixin):
        def __init__(self):
            pass

    worker = FakeCodexWorker()
    worker.tool_registry = MagicMock()
    worker.runtime_adapter = MagicMock()
    worker.native_event_capture_enabled = False
    worker.build_memory_context_string = lambda *args, **kwargs: ""
    worker.is_native_mode = lambda *args, **kwargs: True
    worker._build_native_command = lambda *args, **kwargs: (["echo"], {})
    worker._build_native_prompt = lambda *args, **kwargs: ""

    request = WorkerRequest(
        task_text="echo",
        repo_url="https://github.com/foo/bar",
        secret_refs=[SecretRef(name="my_secret")],
    )

    workspace = WorkspaceHandle(
        workspace_path=tmp_path / "ws",
        repo_path=tmp_path / "repo",
        workspace_id="123",
        task_id="abc",
        repo_url="https://github.com/foo/bar",
        cleanup_policy=WorkspaceCleanupPolicy(),
    )

    runtime_settings = CliRuntimeSettings()

    # Mock registry and bootstrap
    class FakeDefinition:
        name = "builtin"
        exposure_policy = SecretExposurePolicy.SANDBOX_ENV
        source_key = "opaque-openai-key-handle"
        destination_env_var = "OPENAI_API_KEY"

    class FakeBootstrap:
        definitions = [FakeDefinition()]
        file_store = None

    class FakeRegistry:
        def __init__(self, *args, **kwargs):
            pass

        def register(self, *args, **kwargs):
            pass

        def get(self, name, **kwargs):
            if name == "my_secret":
                return FakeDefinition()
            return None

        def __iter__(self):
            return iter([])

        def __len__(self):
            return 0

    class FakeResolved:
        def reveal_secret_value(self):
            return "secret_val"

    class FakeResolver:
        def __init__(self, *args, **kwargs):
            pass

        def resolve_for_sandbox(self, *args, **kwargs):
            return FakeResolved()

    class FakeContext:
        def __init__(self, *args, **kwargs):
            pass

    class FakeGrant:
        def __init__(self, *args, **kwargs):
            pass

        def create_grant(self, *args, **kwargs):
            return FakeGrant()

    load_calls: list[bool] = []

    def _load_bootstrap(*_args, **kwargs):
        load_calls.append(kwargs["has_api_key"])
        return FakeBootstrap()

    monkeypatch.setattr(
        "sandbox.provider_bootstrap.ProviderBootstrapLoader.load",
        _load_bootstrap,
    )
    monkeypatch.setattr("sandbox.secrets.SecretRegistry", FakeRegistry)
    monkeypatch.setattr("sandbox.capability.CapabilityGrantFactory", FakeGrant)
    monkeypatch.setattr("sandbox.secrets.SecretResolver", FakeResolver)
    monkeypatch.setattr("sandbox.trusted_context.TrustedSandboxExecutionContext", FakeContext)
    monkeypatch.setattr(
        "sandbox.capability.validate_grant_for_execution", lambda *args, **kwargs: None
    )

    result, md = worker._prepare_native_agent_run_request(
        request, workspace, runtime_settings, WorkerRuntimeMode.NATIVE_AGENT, None
    )
    assert result is not None
    assert load_calls == [True]


def test_codex_retains_native_failure_code_alongside_final_message(tmp_path) -> None:
    class FakeCodexWorker(CodexCliWorkerNativeMixin):
        native_event_capture_enabled = False

    workspace = WorkspaceHandle(
        workspace_path=tmp_path / "ws",
        repo_path=tmp_path / "repo",
        workspace_id="123",
        task_id="abc",
        repo_url="https://github.com/foo/bar",
        cleanup_policy=WorkspaceCleanupPolicy(),
    )
    native_result = NativeAgentRunResult(
        status="error",
        summary="NATIVE_AGENT_INCOMPLETE_RESULT: only an interim status",
        final_message="Findings from the repository.",
        command="codex",
        exit_code=0,
        duration_seconds=1,
        timed_out=False,
    )
    result = FakeCodexWorker()._build_native_agent_worker_result(
        native_result=native_result,
        sandbox_metadata={},
        runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
        workspace=workspace,
    )
    assert result.summary == "Findings from the repository."
    assert result.budget_usage["native_agent"]["reason_code"] == "incomplete_interim_status"


def test_codex_native_command_applies_stage_env_over_adapter_global(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CODE_AGENT_CODEX_SCOUT_MODEL", "gpt-5.4-mini")
    monkeypatch.setenv("CODE_AGENT_CODEX_SCOUT_REASONING_EFFORT", "low")
    workspace = WorkspaceHandle(
        workspace_path=tmp_path / "ws",
        repo_path=tmp_path / "repo",
        workspace_id="123",
        task_id="abc",
        repo_url="https://example.com/repo.git",
        cleanup_policy=WorkspaceCleanupPolicy(),
    )
    adapter = MagicMock()
    adapter.model = "gpt-4o"
    adapter.profile = "fast"
    adapter.env = {}
    worker = CodexCliWorker(runtime_adapter=adapter, workspace_root=tmp_path)
    command, metadata = worker._build_native_command(
        workspace=workspace,
        request=WorkerRequest(
            task_text="Scout improvements",
            repo_url="https://example.com/repo.git",
            read_only=True,
            constraints={"task_type": "scout", "read_only": True},
        ),
        final_message_path=tmp_path / "final.txt",
        runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
        managed_codex=False,
    )
    assert command[command.index("--model") + 1] == "gpt-5.4-mini"
    assert command[command.index("-c") + 1] == 'model_reasoning_effort="low"'
    assert metadata["model_source"] == "environment"
