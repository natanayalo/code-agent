"""Unit tests for model and reasoning effort resolution."""

from __future__ import annotations

import pytest

from workers.base import ModelExecutionMetadata
from workers.model_config import (
    DEFAULT_ANTIGRAVITY_MODEL,
    DEFAULT_ANTIGRAVITY_REASONING_EFFORT,
    DEFAULT_CODEX_MODEL,
    DEFAULT_CODEX_REASONING_EFFORT,
    build_antigravity_model_cli_args,
    build_codex_model_cli_args,
    parse_antigravity_model_slug,
    resolve_antigravity_model_config,
    resolve_codex_model_config,
)


def test_parse_antigravity_model_slug() -> None:
    assert parse_antigravity_model_slug("gemini-3.8-flash-medium") == (
        "gemini-3.8-flash",
        "medium",
    )
    assert parse_antigravity_model_slug("gemini-3.8-flash-HIGH") == (
        "gemini-3.8-flash",
        "high",
    )
    assert parse_antigravity_model_slug("gemini-3.8-flash") == (
        "gemini-3.8-flash",
        None,
    )
    assert parse_antigravity_model_slug("auto-gemini-2.5") == (
        "auto-gemini-2.5",
        None,
    )


def test_resolve_codex_model_config_provider_defaults() -> None:
    config = resolve_codex_model_config()
    assert config.provider == "codex"
    assert config.model == "gpt-6-luna"
    assert config.model == DEFAULT_CODEX_MODEL
    assert config.reasoning_effort == DEFAULT_CODEX_REASONING_EFFORT
    assert config.model_source == "provider_default"
    assert config.reasoning_effort_source == "provider_default"
    assert config.requested_model is None
    assert config.requested_reasoning_effort is None


def test_resolve_codex_model_config_precedence() -> None:
    env = {
        "CODE_AGENT_CODEX_MODEL": "gpt-5.5",
        "CODE_AGENT_CODEX_REASONING_EFFORT": "low",
    }
    cfg_env = resolve_codex_model_config(env=env)
    assert cfg_env.model == "gpt-5.5"
    assert cfg_env.model_source == "environment"
    assert cfg_env.reasoning_effort == "low"
    assert cfg_env.reasoning_effort_source == "environment"

    cfg_adapter = resolve_codex_model_config(
        adapter_model="gpt-5.4",
        adapter_reasoning_effort="medium",
        env=env,
    )
    assert cfg_adapter.model == "gpt-5.4"
    assert cfg_adapter.model_source == "environment"
    assert cfg_adapter.reasoning_effort == "medium"
    assert cfg_adapter.reasoning_effort_source == "environment"

    cfg_profile = resolve_codex_model_config(
        manifest_worker={"model": "gpt-5.3", "reasoning_effort": "high"},
        adapter_model="gpt-5.4",
        env=env,
    )
    assert cfg_profile.model == "gpt-5.3"
    assert cfg_profile.model_source == "worker_profile"
    assert cfg_profile.reasoning_effort == "high"
    assert cfg_profile.reasoning_effort_source == "worker_profile"

    cfg_task = resolve_codex_model_config(
        task_constraints={"codex_model": "gpt-5.6", "codex_reasoning_effort": "xhigh"},
        manifest_worker={"model": "gpt-5.3", "reasoning_effort": "high"},
        env=env,
    )
    assert cfg_task.model == "gpt-5.6"
    assert cfg_task.model_source == "task_override"
    assert cfg_task.reasoning_effort == "xhigh"
    assert cfg_task.reasoning_effort_source == "task_override"
    assert cfg_task.requested_model == "gpt-5.6"
    assert cfg_task.requested_reasoning_effort == "xhigh"


def test_resolve_codex_model_config_independent_provenance() -> None:
    config = resolve_codex_model_config(
        task_constraints={"reasoning_effort": "low"},
        env={"CODE_AGENT_CODEX_MODEL": "gpt-5.5"},
    )
    assert config.model == "gpt-5.5"
    assert config.model_source == "environment"
    assert config.requested_model is None
    assert config.reasoning_effort == "low"
    assert config.reasoning_effort_source == "task_override"
    assert config.requested_reasoning_effort == "low"


def test_build_codex_model_cli_args() -> None:
    config = resolve_codex_model_config()
    args = build_codex_model_cli_args(config)
    assert args == [
        "--model",
        DEFAULT_CODEX_MODEL,
        "-c",
        f'model_reasoning_effort="{DEFAULT_CODEX_REASONING_EFFORT}"',
    ]


def test_resolve_antigravity_model_config_provider_defaults() -> None:
    config = resolve_antigravity_model_config()
    assert config.provider == "antigravity"
    assert config.model == DEFAULT_ANTIGRAVITY_MODEL
    assert config.reasoning_effort == DEFAULT_ANTIGRAVITY_REASONING_EFFORT
    assert config.model_source == "provider_default"
    assert config.reasoning_effort_source == "provider_default"
    assert config.requested_model is None
    assert config.requested_reasoning_effort is None


def test_resolve_antigravity_model_config_precedence() -> None:
    env = {
        "CODE_AGENT_ANTIGRAVITY_MODEL": "gemini-3-pro",
        "CODE_AGENT_ANTIGRAVITY_REASONING_EFFORT": "low",
    }
    cfg_env = resolve_antigravity_model_config(env=env)
    assert cfg_env.model == "gemini-3-pro"
    assert cfg_env.model_source == "environment"
    assert cfg_env.reasoning_effort == "low"
    assert cfg_env.reasoning_effort_source == "environment"

    cfg_profile = resolve_antigravity_model_config(
        manifest_worker={"model": "gemini-3.8-flash", "reasoning_effort": "high"},
        env=env,
    )
    assert cfg_profile.model == "gemini-3.8-flash"
    assert cfg_profile.model_source == "worker_profile"
    assert cfg_profile.reasoning_effort == "high"
    assert cfg_profile.reasoning_effort_source == "worker_profile"

    cfg_task = resolve_antigravity_model_config(
        task_constraints={
            "antigravity_model": "gemini-3.8-flash",
            "antigravity_reasoning_effort": "medium",
        },
        manifest_worker={"model": "gemini-3.8-flash", "reasoning_effort": "high"},
        env=env,
    )
    assert cfg_task.model == "gemini-3.8-flash"
    assert cfg_task.model_source == "task_override"
    assert cfg_task.reasoning_effort == "medium"
    assert cfg_task.reasoning_effort_source == "task_override"
    assert cfg_task.requested_model == "gemini-3.8-flash"
    assert cfg_task.requested_reasoning_effort == "medium"


def test_resolve_antigravity_compound_slug_decomposition() -> None:
    config = resolve_antigravity_model_config(
        task_constraints={"model": "gemini-3.8-flash-high", "worker_type": "antigravity"}
    )
    assert config.model == "gemini-3.8-flash"
    assert config.reasoning_effort == "high"
    assert config.model_source == "task_override"
    assert config.reasoning_effort_source == "task_override"
    assert config.requested_model == "gemini-3.8-flash-high"
    assert config.requested_reasoning_effort is None


def test_resolve_antigravity_contradiction_raises() -> None:
    with pytest.raises(ValueError, match="Conflicting Antigravity model"):
        resolve_antigravity_model_config(
            task_constraints={
                "antigravity_model": "gemini-3.8-flash-high",
                "antigravity_reasoning_effort": "low",
            }
        )


def test_build_antigravity_model_cli_args() -> None:
    config = resolve_antigravity_model_config()
    args = build_antigravity_model_cli_args(config)
    assert args == [
        "--model",
        DEFAULT_ANTIGRAVITY_MODEL,
        "--effort",
        DEFAULT_ANTIGRAVITY_REASONING_EFFORT,
    ]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"task_constraints": {"antigravity_model": "auto-gemini-2.5"}},
        {"task_constraints": {"model": "auto-gemini-2.5", "worker_type": "antigravity"}},
        {"manifest_worker": {"model": "auto-gemini-2.5"}},
        {"env": {"CODE_AGENT_ANTIGRAVITY_MODEL": "auto-gemini-2.5"}},
        {"adapter_model": "auto-gemini-2.5"},
    ],
)
def test_resolve_antigravity_rejects_auto_routing_aliases(kwargs: dict) -> None:
    with pytest.raises(
        ValueError,
        match=r"Antigravity auto-\* routing aliases cannot be used as execution models",
    ):
        resolve_antigravity_model_config(**kwargs)


def test_config_to_metadata_export() -> None:
    config = resolve_codex_model_config(
        task_constraints={"codex_reasoning_effort": "medium"},
        env={"CODE_AGENT_CODEX_MODEL": "gpt-5.6-luna"},
    )
    meta = config.to_metadata()
    assert isinstance(meta, ModelExecutionMetadata)
    assert meta.provider == "codex"
    assert meta.model == "gpt-5.6-luna"
    assert meta.reasoning_effort == "medium"
    assert meta.model_source == "environment"
    assert meta.reasoning_effort_source == "task_override"
    assert meta.requested_model is None
    assert meta.requested_reasoning_effort == "medium"


def test_resolve_antigravity_compound_slug_env_default_effort() -> None:
    config = resolve_antigravity_model_config(
        env={"CODE_AGENT_ANTIGRAVITY_MODEL": "gemini-3.5-flash-low"}
    )
    assert config.model == "gemini-3.5-flash"
    assert config.reasoning_effort == "low"
    assert config.model_source == "environment"
    assert config.reasoning_effort_source == "environment"


def test_resolve_antigravity_compound_slug_cross_layer_precedence() -> None:
    # 1. Task model (high priority) + env effort (lower priority) -> task embedded effort wins
    cfg1 = resolve_antigravity_model_config(
        task_constraints={"antigravity_model": "gemini-3.8-flash-high"},
        env={"CODE_AGENT_ANTIGRAVITY_REASONING_EFFORT": "medium"},
    )
    assert cfg1.model == "gemini-3.8-flash"
    assert cfg1.reasoning_effort == "high"
    assert cfg1.model_source == "task_override"
    assert cfg1.reasoning_effort_source == "task_override"

    # 2. Env model (lower priority) + task effort (high priority) -> task independent effort wins
    cfg2 = resolve_antigravity_model_config(
        task_constraints={"antigravity_reasoning_effort": "low"},
        env={"CODE_AGENT_ANTIGRAVITY_MODEL": "gemini-3.8-flash-high"},
    )
    assert cfg2.model == "gemini-3.8-flash"
    assert cfg2.reasoning_effort == "low"
    assert cfg2.model_source == "environment"
    assert cfg2.reasoning_effort_source == "task_override"

    # 3. Same layer match -> accepted
    cfg3 = resolve_antigravity_model_config(
        task_constraints={
            "antigravity_model": "gemini-3.8-flash-high",
            "antigravity_reasoning_effort": "high",
        }
    )
    assert cfg3.model == "gemini-3.8-flash"
    assert cfg3.reasoning_effort == "high"
    assert cfg3.reasoning_effort_source == "task_override"

    # 4. Same layer conflict in env -> raises ValueError
    with pytest.raises(ValueError, match="Conflicting Antigravity model"):
        resolve_antigravity_model_config(
            env={
                "CODE_AGENT_ANTIGRAVITY_MODEL": "gemini-3.8-flash-high",
                "CODE_AGENT_ANTIGRAVITY_REASONING_EFFORT": "low",
            }
        )


def test_runtime_adapters_empty_env_provenance() -> None:
    from workers.antigravity_cli_adapter import AntigravityCliRuntimeAdapter
    from workers.codex_exec_adapter import CodexExecCliRuntimeAdapter

    codex_adapter = CodexExecCliRuntimeAdapter.from_env({})
    assert codex_adapter.model is None
    assert codex_adapter.reasoning_effort is None
    codex_cfg = resolve_codex_model_config(
        adapter_model=codex_adapter.model,
        adapter_reasoning_effort=codex_adapter.reasoning_effort,
        env=codex_adapter.env,
    )
    assert codex_cfg.model == DEFAULT_CODEX_MODEL
    assert codex_cfg.reasoning_effort == DEFAULT_CODEX_REASONING_EFFORT
    assert codex_cfg.model_source == "provider_default"
    assert codex_cfg.reasoning_effort_source == "provider_default"

    anti_adapter = AntigravityCliRuntimeAdapter.from_env({})
    assert anti_adapter.model is None
    assert anti_adapter.reasoning_effort is None
    anti_cfg = resolve_antigravity_model_config(
        adapter_model=anti_adapter.model,
        adapter_reasoning_effort=anti_adapter.reasoning_effort,
        env=anti_adapter.env,
    )
    assert anti_cfg.model == DEFAULT_ANTIGRAVITY_MODEL
    assert anti_cfg.reasoning_effort == DEFAULT_ANTIGRAVITY_REASONING_EFFORT
    assert anti_cfg.model_source == "provider_default"
    assert anti_cfg.reasoning_effort_source == "provider_default"


def test_runtime_adapters_explicit_env_provenance() -> None:
    from workers.antigravity_cli_adapter import AntigravityCliRuntimeAdapter
    from workers.codex_exec_adapter import CodexExecCliRuntimeAdapter

    codex_env = {
        "CODE_AGENT_CODEX_MODEL": "gpt-5.6-luna",
        "CODE_AGENT_CODEX_REASONING_EFFORT": "high",
    }
    codex_adapter = CodexExecCliRuntimeAdapter.from_env(codex_env)
    assert codex_adapter.model == "gpt-5.6-luna"
    assert codex_adapter.reasoning_effort == "high"
    codex_cfg = resolve_codex_model_config(
        adapter_model=codex_adapter.model,
        adapter_reasoning_effort=codex_adapter.reasoning_effort,
        env=codex_adapter.env,
    )
    assert codex_cfg.model == "gpt-5.6-luna"
    assert codex_cfg.reasoning_effort == "high"
    assert codex_cfg.model_source == "environment"
    assert codex_cfg.reasoning_effort_source == "environment"

    anti_env = {
        "CODE_AGENT_ANTIGRAVITY_MODEL": "gemini-3.8-flash",
        "CODE_AGENT_ANTIGRAVITY_REASONING_EFFORT": "medium",
    }
    anti_adapter = AntigravityCliRuntimeAdapter.from_env(anti_env)
    assert anti_adapter.model == "gemini-3.8-flash"
    assert anti_adapter.reasoning_effort == "medium"
    anti_cfg = resolve_antigravity_model_config(
        adapter_model=anti_adapter.model,
        adapter_reasoning_effort=anti_adapter.reasoning_effort,
        env=anti_adapter.env,
    )
    assert anti_cfg.model == "gemini-3.8-flash"
    assert anti_cfg.reasoning_effort == "medium"
    assert anti_cfg.model_source == "environment"
    assert anti_cfg.reasoning_effort_source == "environment"


def test_resolve_antigravity_rejects_invalid_effort() -> None:
    with pytest.raises(ValueError, match="Invalid Antigravity reasoning effort 'max'"):
        resolve_antigravity_model_config(task_constraints={"antigravity_reasoning_effort": "max"})

    with pytest.raises(ValueError, match="Invalid Antigravity reasoning effort 'ultra'"):
        resolve_antigravity_model_config(env={"CODE_AGENT_ANTIGRAVITY_REASONING_EFFORT": "ultra"})


def test_parse_antigravity_slug_unsupported_suffix() -> None:
    # 'ultra' or 'max' are not recognized as Antigravity effort suffixes
    base, effort = parse_antigravity_model_slug("gemini-helium-ultra")
    assert base == "gemini-helium-ultra"
    assert effort is None


def test_antigravity_default_and_xhigh_helium() -> None:
    assert DEFAULT_ANTIGRAVITY_MODEL == "gemini-helium"
    assert parse_antigravity_model_slug("gemini-helium-xhigh") == ("gemini-helium", "xhigh")
    config = resolve_antigravity_model_config(
        env={"CODE_AGENT_ANTIGRAVITY_MODEL": "gemini-helium-xhigh"}
    )
    assert config.model == "gemini-helium"
    assert config.reasoning_effort == "xhigh"
    assert config.model_source == "environment"
    assert config.reasoning_effort_source == "environment"


def test_resolve_codex_model_execution_precedence() -> None:
    from workers.model_config import resolve_codex_model_execution

    # Task constraints override all else
    metadata = resolve_codex_model_execution(
        task_constraints={"codex_model": "gpt-5.1-custom", "codex_reasoning_effort": "low"},
        worker_profile={"model": "gpt-4o"},
        env={"CODE_AGENT_CODEX_MODEL": "gpt-5.6"},
    )
    assert metadata.provider == "codex"
    assert metadata.model == "gpt-5.1-custom"
    assert metadata.reasoning_effort == "low"
    assert metadata.model_source == "task_override"
    assert metadata.reasoning_effort_source == "task_override"


def test_resolve_antigravity_model_execution_precedence() -> None:
    from db.enums import WorkerRuntimeMode
    from workers.base import WorkerProfile
    from workers.model_config import resolve_antigravity_model_execution

    profile = WorkerProfile(
        name="antigravity-custom",
        worker_type="antigravity",
        runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
        model="gemini-2.5-pro",
        reasoning_effort="high",
    )
    metadata = resolve_antigravity_model_execution(
        worker_profile=profile,
        env={"CODE_AGENT_ANTIGRAVITY_MODEL": "gemini-3.0-flash"},
    )
    assert metadata.provider == "antigravity"
    assert metadata.model == "gemini-2.5-pro"
    assert metadata.reasoning_effort == "high"
    assert metadata.model_source == "worker_profile"
    assert metadata.reasoning_effort_source == "worker_profile"


def test_resolve_worker_model_execution_routing() -> None:
    from workers.model_config import resolve_worker_model_execution

    codex_meta = resolve_worker_model_execution("codex", task_constraints={"model": "gpt-5"})
    assert codex_meta is not None
    assert codex_meta.provider == "codex"
    assert codex_meta.model == "gpt-5"

    gemini_meta = resolve_worker_model_execution(
        "gemini", task_constraints={"model": "gemini-2.5-pro"}
    )
    assert gemini_meta is not None
    assert gemini_meta.provider == "antigravity"
    assert gemini_meta.model == "gemini-2.5-pro"

    anti_meta = resolve_worker_model_execution("antigravity", default_model="gemini-3")
    assert anti_meta is not None
    assert anti_meta.provider == "antigravity"
    assert anti_meta.model == "gemini-3"

    unknown_meta = resolve_worker_model_execution("other_worker")
    assert unknown_meta is None


def test_stamp_native_agent_model_execution() -> None:
    from workers.base import ModelExecutionMetadata, WorkerResult
    from workers.model_config import stamp_native_agent_model_execution

    model_exec = ModelExecutionMetadata(
        provider="codex",
        model="gpt-5.2-preview",
        reasoning_effort="high",
        model_source="task_override",
        reasoning_effort_source="task_override",
    )
    initial_result = WorkerResult(
        status="error",
        summary="Timeout before execution",
        budget_usage={"runtime_mode": "native_agent", "native_agent": {"exit_code": 124}},
    )

    stamped = stamp_native_agent_model_execution(
        initial_result, model_exec, runtime_mode="native_agent"
    )
    assert stamped.model_execution == model_exec
    assert stamped.budget_usage["native_agent"]["exit_code"] == 124
    assert stamped.budget_usage["native_agent"]["model_execution"] == model_exec.model_dump(
        mode="json"
    )

    # Non-native agent mode only sets result.model_execution
    cli_result = WorkerResult(status="error", summary="CLI failure", budget_usage={})
    stamped_cli = stamp_native_agent_model_execution(cli_result, model_exec, runtime_mode="cli")
    assert stamped_cli.model_execution == model_exec
    assert "native_agent" not in stamped_cli.budget_usage

    # None result returns None safely
    assert stamp_native_agent_model_execution(None, model_exec) is None  # type: ignore[arg-type]


def test_resolve_worker_model_execution_defaults_to_environ(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from workers.model_config import resolve_worker_model_execution

    monkeypatch.setenv("CODE_AGENT_CODEX_MODEL", "gpt-5.6-turbo")
    monkeypatch.setenv("CODE_AGENT_CODEX_REASONING_EFFORT", "medium")
    meta = resolve_worker_model_execution("codex")
    assert meta is not None
    assert meta.model == "gpt-5.6-turbo"
    assert meta.reasoning_effort == "medium"
    assert meta.model_source == "environment"
    assert meta.reasoning_effort_source == "environment"


def test_resolve_worker_model_execution_guards_value_error() -> None:
    from workers.model_config import resolve_worker_model_execution

    meta = resolve_worker_model_execution(
        "antigravity",
        task_constraints={"model": "gemini-3.8-flash-low", "reasoning_effort": "high"},
    )
    assert meta is None

    meta_auto = resolve_worker_model_execution(
        "antigravity",
        task_constraints={"model": "auto-gemini-2.5"},
    )
    assert meta_auto is None


def test_resolve_codex_stage_detection() -> None:
    from workers.model_config import resolve_codex_stage

    assert resolve_codex_stage(task_constraints={"task_type": "scout", "read_only": True}) == (
        "scout"
    )
    assert resolve_codex_stage(task_constraints={"read_only": True}) == "investigation"
    assert resolve_codex_stage(task_constraints={"task_type": "investigation"}) == "investigation"
    assert (
        resolve_codex_stage(task_spec={"allowed_actions": ["read_repo_files"]}) == "investigation"
    )
    assert resolve_codex_stage(stage="review") == "review"
    assert resolve_codex_stage(task_constraints={"codex_stage": "review"}) == "review"
    assert resolve_codex_stage(task_constraints={"task_type": "bugfix"}) == "coding"
    assert resolve_codex_stage() == "coding"


@pytest.mark.parametrize(
    ("stage_kwargs", "model_env_var", "effort_env_var", "expected_model", "expected_effort"),
    [
        (
            {"task_constraints": {"task_type": "scout", "read_only": True}},
            "CODE_AGENT_CODEX_SCOUT_MODEL",
            "CODE_AGENT_CODEX_SCOUT_REASONING_EFFORT",
            "gpt-5.4-mini",
            "low",
        ),
        (
            {"task_constraints": {"read_only": True}},
            "CODE_AGENT_CODEX_INVESTIGATION_MODEL",
            "CODE_AGENT_CODEX_INVESTIGATION_REASONING_EFFORT",
            "gpt-5.4-mini",
            "medium",
        ),
        (
            {"task_constraints": {"task_type": "investigation"}},
            "CODE_AGENT_CODEX_INVESTIGATION_MODEL",
            "CODE_AGENT_CODEX_INVESTIGATION_REASONING_EFFORT",
            "gpt-5.4-mini",
            "medium",
        ),
        (
            {"task_constraints": {"task_type": "feature", "read_only": False}},
            "CODE_AGENT_CODEX_CODING_MODEL",
            "CODE_AGENT_CODEX_CODING_REASONING_EFFORT",
            "gpt-6-luna",
            "high",
        ),
        (
            {"stage": "review"},
            "CODE_AGENT_CODEX_REVIEW_MODEL",
            "CODE_AGENT_CODEX_REVIEW_REASONING_EFFORT",
            "gpt-5.4",
            "medium",
        ),
        (
            {"stage": "verification", "read_only": True},
            "CODE_AGENT_CODEX_REVIEW_MODEL",
            "CODE_AGENT_CODEX_REVIEW_REASONING_EFFORT",
            "gpt-5.4",
            "medium",
        ),
    ],
)
def test_resolve_codex_model_config_stage_env_fallbacks(
    stage_kwargs: dict[str, object],
    model_env_var: str,
    effort_env_var: str,
    expected_model: str,
    expected_effort: str,
) -> None:
    env = {
        "CODE_AGENT_CODEX_MODEL": "gpt-global",
        "CODE_AGENT_CODEX_REASONING_EFFORT": "xhigh",
        model_env_var: expected_model,
        effort_env_var: expected_effort,
    }
    if stage_kwargs.get("stage") == "verification":
        env["CODE_AGENT_CODEX_INVESTIGATION_MODEL"] = "gpt-investigation"
    cfg = resolve_codex_model_config(
        adapter_model="gpt-global",
        adapter_reasoning_effort="xhigh",
        env=env,
        **stage_kwargs,  # type: ignore[arg-type]
    )
    assert cfg.model == expected_model
    assert cfg.model_source == "environment"
    assert cfg.reasoning_effort == expected_effort
    assert cfg.reasoning_effort_source == "environment"


def test_resolve_codex_stage_env_precedence_with_profile_and_override() -> None:
    env = {
        "CODE_AGENT_CODEX_SCOUT_MODEL": "gpt-5.4-mini",
        "CODE_AGENT_CODEX_SCOUT_REASONING_EFFORT": "low",
        "CODE_AGENT_CODEX_MODEL": "gpt-6-luna",
        "CODE_AGENT_CODEX_REASONING_EFFORT": "high",
    }
    profile_cfg = resolve_codex_model_config(
        task_constraints={"task_type": "scout"},
        manifest_worker={"model": "gpt-profile", "reasoning_effort": "medium"},
        env=env,
    )
    assert profile_cfg.model == "gpt-profile"
    assert profile_cfg.model_source == "worker_profile"
    assert profile_cfg.reasoning_effort == "medium"
    assert profile_cfg.reasoning_effort_source == "worker_profile"

    override_cfg = resolve_codex_model_config(
        task_constraints={
            "task_type": "scout",
            "codex_model": "gpt-override",
            "codex_reasoning_effort": "high",
        },
        manifest_worker={"model": "gpt-profile", "reasoning_effort": "medium"},
        env=env,
    )
    assert override_cfg.model == "gpt-override"
    assert override_cfg.model_source == "task_override"
    assert override_cfg.reasoning_effort == "high"
    assert override_cfg.reasoning_effort_source == "task_override"


def test_codex_exec_adapter_preserves_stage_env_without_exposing_to_subprocess() -> None:
    from workers.codex_exec_adapter import CodexExecCliRuntimeAdapter

    adapter = CodexExecCliRuntimeAdapter.from_env(
        {
            "PATH": "/usr/bin",
            "CODE_AGENT_CODEX_MODEL": "gpt-6-luna",
            "CODE_AGENT_CODEX_SCOUT_MODEL": "gpt-5.4-mini",
            "CODE_AGENT_CODEX_SCOUT_REASONING_EFFORT": "low",
        }
    )
    assert "CODE_AGENT_CODEX_SCOUT_MODEL" not in adapter.env
    assert adapter._model_env["CODE_AGENT_CODEX_SCOUT_MODEL"] == "gpt-5.4-mini"
