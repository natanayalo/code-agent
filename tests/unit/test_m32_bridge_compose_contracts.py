"""Compose override and security invariant contracts for M32-5 Hermes bridge prep."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from apps.api.mcp_security import (
    DEFAULT_MCP_ALLOWED_HOSTS,
    DEFAULT_MCP_ALLOWED_ORIGINS,
    McpTransportSecurityConfig,
    validate_mcp_host_and_origin,
)

ROOT = Path(__file__).resolve().parents[2]
BASE_COMPOSE = ROOT / "docker-compose.yml"
BRIDGE_COMPOSE = ROOT / "docker-compose.bridge.yml"
CODEX_ONLY_COMPOSE = ROOT / "docker-compose.codex-only.yml"
NGINX_CONF = ROOT / "deploy/telegram/nginx.conf"

_COMPOSE_DUMMY_ENV: dict[str, str] = {
    "POSTGRES_DB": "code_agent",
    "POSTGRES_USER": "code_agent",
    "POSTGRES_PASSWORD": "synthetic-password",
    "CODE_AGENT_API_SHARED_SECRET": "synthetic-secret",
    "CODE_AGENT_CODEX_AUTH_DIR": "/tmp/synthetic-codex",
    "CODE_AGENT_ANTIGRAVITY_AUTH_DIR": "/tmp/synthetic-agy",
    "NGROK_AUTHTOKEN": "synthetic-ngrok-token",
}


def _load_yaml(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _render_merged_compose(
    extra_env: dict[str, str] | None = None, *, overrides: tuple[Path, ...] = ()
) -> dict[str, Any] | None:
    if shutil.which("docker") is None:
        return None
    env = {**os.environ, **_COMPOSE_DUMMY_ENV, **(extra_env or {})}
    probe = subprocess.run(
        ["docker", "compose", "version"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    if probe.returncode != 0:
        return None
    compose_files = [
        part for path in (BASE_COMPOSE, BRIDGE_COMPOSE, *overrides) for part in ("-f", str(path))
    ]
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            *compose_files,
            "--profile",
            "tunnel",
            "--profile",
            "observability",
            "config",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, "Docker Compose rejected the merged configuration"
    rendered = yaml.safe_load(result.stdout)
    assert isinstance(rendered, dict)
    return rendered


def test_bridge_compose_override_is_minimal_and_api_only() -> None:
    """The opt-in bridge override attaches only api to an internal network with alias."""
    bridge = _load_yaml(BRIDGE_COMPOSE)
    services = bridge["services"]
    assert set(services) == {"api"}

    api_service = services["api"]
    assert "ports" not in api_service
    assert api_service["networks"] == {
        "code_agent_hermes_bridge": {
            "aliases": ["code-agent-api"],
        }
    }
    assert api_service["environment"] == {
        "CODE_AGENT_MCP_ALLOWED_HOSTS": "${CODE_AGENT_MCP_ALLOWED_HOSTS:-}",
        "CODE_AGENT_MCP_ALLOWED_ORIGINS": "${CODE_AGENT_MCP_ALLOWED_ORIGINS:-}",
    }

    networks = bridge["networks"]
    assert set(networks) == {"code_agent_hermes_bridge"}
    assert networks["code_agent_hermes_bridge"] == {
        "name": "code_agent_hermes_bridge",
        "internal": True,
    }


def test_merged_compose_preserves_m2_loopback_ports_and_isolation() -> None:
    """Merged base+bridge Compose keeps loopback bindings, edge isolation, and bridge alias."""
    base = _load_yaml(BASE_COMPOSE)
    bridge = _load_yaml(BRIDGE_COMPOSE)

    base_services = base["services"]
    assert set(base_services) >= {
        "postgres",
        "temporal",
        "temporal-ui",
        "migrate",
        "api",
        "worker",
        "phoenix",
        "dashboard",
        "telegram-ingress",
        "ngrok",
        "init-webhook",
    }
    assert "code_agent_hermes_bridge" not in base.get("networks", {})
    assert set(bridge["services"]) == {"api"}

    rendered = _render_merged_compose()
    if rendered is None:
        pytest.skip("docker compose CLI is unavailable in this environment")

    rendered_services = rendered["services"]
    for name, service in rendered_services.items():
        ports = service.get("ports", [])
        for port in ports:
            assert port["host_ip"] == "127.0.0.1", f"{name} exposed non-loopback port: {port}"
        if name == "api":
            assert len(ports) == 1
            assert ports[0]["published"] == "8000"
            assert ports[0]["target"] == 8000

    assert "ports" not in rendered_services["telegram-ingress"]
    assert "ports" not in rendered_services["worker"]
    assert "ports" not in rendered_services["migrate"]
    assert "ports" not in rendered_services["init-webhook"]

    attached_to_bridge = [
        name
        for name, service in rendered_services.items()
        if "code_agent_hermes_bridge" in service.get("networks", {})
    ]
    assert attached_to_bridge == ["api"]

    api_networks = rendered_services["api"]["networks"]
    assert set(api_networks) == {"default", "telegram-upstream", "code_agent_hermes_bridge"}
    assert api_networks["code_agent_hermes_bridge"]["aliases"] == ["code-agent-api"]

    assert set(rendered_services["telegram-ingress"]["networks"]) == {
        "telegram-upstream",
        "telegram-edge",
    }
    assert set(rendered_services["ngrok"]["networks"]) == {"telegram-edge"}

    rendered_networks = rendered["networks"]
    assert rendered_networks["code_agent_hermes_bridge"]["name"] == "code_agent_hermes_bridge"
    assert rendered_networks["code_agent_hermes_bridge"]["internal"] is True
    assert rendered_networks["telegram-upstream"]["internal"] is True


def test_codex_only_override_requires_an_explicit_socket_and_workspace() -> None:
    override = yaml.load(CODEX_ONLY_COMPOSE.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert set(override["services"]) == {"api", "worker"}
    mounts = {mount["target"]: mount for mount in override["services"]["worker"]["volumes"]}
    assert mounts["/var/run/docker.sock"]["source"].startswith(
        "${CODE_AGENT_ISOLATED_DOCKER_SOCKET:?"
    )
    assert any(target.startswith("${CODE_AGENT_WORKSPACE_ROOT:?") for target in mounts)


def test_codex_only_compose_keeps_only_the_approved_worker_mounts() -> None:
    from apps.api.task_service_factory import ANTIGRAVITY_CONFIG_ENV_VARS, GEMINI_CONFIG_ENV_VARS

    socket = "/run/code-agent-pilot/docker.sock"
    workspace = "/var/lib/code-agent-pilot/workspaces"
    baseline = _render_merged_compose()
    rendered = _render_merged_compose(
        {"CODE_AGENT_ISOLATED_DOCKER_SOCKET": socket, "CODE_AGENT_WORKSPACE_ROOT": workspace},
        overrides=(CODEX_ONLY_COMPOSE,),
    )
    if rendered is None or baseline is None:
        pytest.skip("docker compose CLI is unavailable in this environment")

    before, after = baseline["services"], rendered["services"]
    assert set(before) == set(after)
    assert all(before[name] == after[name] for name in before.keys() - {"api", "worker"})
    assert baseline["networks"] == rendered["networks"]
    for name in ("api", "worker"):
        assert before[name].get("ports") == after[name].get("ports")
        assert before[name]["networks"] == after[name]["networks"]
        environment = after[name]["environment"]
        assert not any(
            environment.get(key) for key in (*ANTIGRAVITY_CONFIG_ENV_VARS, *GEMINI_CONFIG_ENV_VARS)
        )
        assert not environment.get("OPENROUTER_API_KEY")

    assert after["worker"]["environment"]["CODE_AGENT_WORKSPACE_ROOT"] == workspace
    mounts = {mount["target"]: mount for mount in after["worker"]["volumes"]}
    assert set(mounts) == {"/var/run/docker.sock", "/root/.codex/auth.json", workspace}
    assert mounts["/var/run/docker.sock"]["source"] == socket
    assert mounts["/root/.codex/auth.json"]["source"] == "/tmp/synthetic-codex/auth.json"
    assert mounts["/root/.codex/auth.json"]["read_only"] is True
    assert mounts[workspace]["source"] == workspace
    assert all(mount["bind"]["create_host_path"] is False for mount in mounts.values())


def test_nginx_ingress_exposes_no_mcp_or_bridge_route() -> None:
    """Public M2 nginx ingress continues to forward only /telegram/webhook."""
    conf = NGINX_CONF.read_text(encoding="utf-8")
    assert "location = /telegram/webhook" in conf
    assert "location / { return 404; }" in conf
    assert "/mcp" not in conf
    assert "/bridge" not in conf


def test_mcp_allowed_hosts_supports_bridge_alias_with_compose_env() -> None:
    """Rendered Compose env keeps code-agent-api:8000 accepted by /mcp Host/Origin checks."""
    rendered = _render_merged_compose()
    if rendered is not None:
        api_env = {
            str(k): "" if v is None else str(v)
            for k, v in rendered["services"]["api"]["environment"].items()
        }
    else:
        api_env = {
            "CODE_AGENT_MCP_ALLOWED_HOSTS": "",
            "CODE_AGENT_MCP_ALLOWED_ORIGINS": "",
        }

    default_cfg = McpTransportSecurityConfig.load_from_env(api_env)
    assert default_cfg.allowed_hosts == DEFAULT_MCP_ALLOWED_HOSTS
    assert default_cfg.allowed_origins == DEFAULT_MCP_ALLOWED_ORIGINS
    assert "code-agent-api" in default_cfg.allowed_hosts
    assert "code-agent-api:*" in default_cfg.allowed_hosts
    assert validate_mcp_host_and_origin({"Host": "code-agent-api:8000"}, default_cfg) is None
    assert (
        validate_mcp_host_and_origin(
            {"Host": "code-agent-api:8000", "Origin": "http://code-agent-api:8000"},
            default_cfg,
        )
        is None
    )
    evil_result = validate_mcp_host_and_origin({"Host": "evil.example.com:8000"}, default_cfg)
    assert evil_result is not None and evil_result[0] == 421

    if rendered is not None:
        scoped_rendered = _render_merged_compose(
            extra_env={
                "CODE_AGENT_MCP_ALLOWED_HOSTS": "code-agent-api:8000",
                "CODE_AGENT_MCP_ALLOWED_ORIGINS": "http://code-agent-api:8000",
            }
        )
        assert scoped_rendered is not None
        scoped_env = {
            str(k): "" if v is None else str(v)
            for k, v in scoped_rendered["services"]["api"]["environment"].items()
        }
    else:
        scoped_env = {
            "CODE_AGENT_MCP_ALLOWED_HOSTS": "code-agent-api:8000",
            "CODE_AGENT_MCP_ALLOWED_ORIGINS": "http://code-agent-api:8000",
        }

    scoped_cfg = McpTransportSecurityConfig.load_from_env(scoped_env)
    assert validate_mcp_host_and_origin({"Host": "code-agent-api:8000"}, scoped_cfg) is None
    rejected_localhost = validate_mcp_host_and_origin({"Host": "localhost:8000"}, scoped_cfg)
    assert rejected_localhost is not None and rejected_localhost[0] == 421
