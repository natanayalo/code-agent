"""Integration-style checks for the local Docker infrastructure config."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from apps.api.config import SystemConfig
from orchestrator.schedule_spec import ScheduleSpec
from orchestrator.temporal.scheduled_review import ScheduledReviewActivities


@pytest.fixture(scope="module")
def compose_config() -> dict[str, Any]:
    """Load the docker-compose configuration for structural assertions."""
    with Path("docker-compose.yml").open("r", encoding="utf-8") as compose_file:
        config = yaml.safe_load(compose_file)

    assert isinstance(config, dict)
    return config


def test_docker_compose_defines_api_and_postgres_services(
    compose_config: dict[str, Any],
) -> None:
    """The local stack exposes the API and Postgres services."""
    services = compose_config["services"]

    assert "api" in services
    assert "postgres" in services


def test_api_service_waits_for_healthy_postgres(compose_config: dict[str, Any]) -> None:
    """The API service depends on a healthy Postgres container and exposes its port."""
    api_service = compose_config["services"]["api"]

    assert api_service["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert "127.0.0.1:8000:8000" in api_service["ports"]


def test_compose_requires_explicit_database_credentials(
    compose_config: dict[str, Any],
) -> None:
    """The local stack requires DB credentials from .env instead of weak defaults."""
    postgres_env = compose_config["services"]["postgres"]["environment"]
    api_env = compose_config["services"]["api"]["environment"]

    assert postgres_env["POSTGRES_DB"] == "${POSTGRES_DB?Please set POSTGRES_DB in .env}"
    assert postgres_env["POSTGRES_USER"] == "${POSTGRES_USER?Please set POSTGRES_USER in .env}"
    assert (
        postgres_env["POSTGRES_PASSWORD"]
        == "${POSTGRES_PASSWORD?Please set POSTGRES_PASSWORD in .env}"
    )
    assert api_env["POSTGRES_DB"] == "${POSTGRES_DB?Please set POSTGRES_DB in .env}"
    assert api_env["POSTGRES_USER"] == "${POSTGRES_USER?Please set POSTGRES_USER in .env}"
    assert (
        api_env["POSTGRES_PASSWORD"] == "${POSTGRES_PASSWORD?Please set POSTGRES_PASSWORD in .env}"
    )
    assert (
        api_env["DATABASE_URL"]
        == "postgresql+psycopg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@${DATABASE_HOST:-postgres}:${DATABASE_PORT:-5432}/${POSTGRES_DB}"
    )


def test_api_service_has_healthcheck(compose_config: dict[str, Any]) -> None:
    """The API service defines a healthcheck against the local health endpoint."""
    api_service = compose_config["services"]["api"]
    expected_healthcheck = (
        "import urllib.request; "
        "urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5).read()"
    )

    assert api_service["healthcheck"]["test"] == [
        "CMD",
        "python",
        "-c",
        expected_healthcheck,
    ]


def test_readiness_alert_destination_is_optional_api_only_configuration(
    compose_config: dict[str, Any],
) -> None:
    """The API receives the optional destination while worker execution stays unchanged."""
    services = compose_config["services"]
    api_env = services["api"]["environment"]
    worker_env = services["worker"]["environment"]

    assert (
        api_env["CODE_AGENT_READINESS_ALERT_TELEGRAM_CHAT_ID"]
        == "${CODE_AGENT_READINESS_ALERT_TELEGRAM_CHAT_ID:-}"
    )
    assert "CODE_AGENT_READINESS_ALERT_TELEGRAM_CHAT_ID" not in worker_env


def test_postgres_service_has_healthcheck_and_port_mapping(
    compose_config: dict[str, Any],
) -> None:
    """Postgres exposes a local port and a healthcheck for Compose gating."""
    postgres_service = compose_config["services"]["postgres"]
    expected_healthcheck = (
        "pg_isready -U ${POSTGRES_USER?Please set POSTGRES_USER in .env} "
        "-d ${POSTGRES_DB?Please set POSTGRES_DB in .env}"
    )

    assert "127.0.0.1:5432:5432" in postgres_service["ports"]
    assert postgres_service["healthcheck"]["test"] == [
        "CMD-SHELL",
        expected_healthcheck,
    ]


def test_worker_waits_for_a_healthy_temporal_service(
    compose_config: dict[str, Any],
) -> None:
    """Temporal must be ready before the worker accepts durable commands."""
    temporal_service = compose_config["services"]["temporal"]
    worker_service = compose_config["services"]["worker"]

    assert temporal_service["healthcheck"]["test"] == [
        "CMD-SHELL",
        'tctl --address "$(hostname -i):7233" cluster health',
    ]
    assert worker_service["depends_on"]["temporal"]["condition"] == "service_healthy"
    assert worker_service["restart"] == "unless-stopped"
    assert worker_service["environment"]["CODE_AGENT_TEMPORAL_WORKER_ID"] == (
        "${CODE_AGENT_TEMPORAL_WORKER_ID:-}"
    )


def test_core_services_use_aligned_restart_policies(
    compose_config: dict[str, Any],
) -> None:
    """Core runtime services recover together while one-shot migrate stays manual."""
    services = compose_config["services"]

    for name in ("postgres", "temporal", "temporal-ui", "api", "worker", "dashboard"):
        assert services[name]["restart"] == "unless-stopped"
    assert services["migrate"]["restart"] == "no"


def test_startup_script_waits_for_liveness_then_execution_readiness() -> None:
    """Production-like startup must consume the public readiness contract."""
    script = Path("scripts/up.sh").read_text(encoding="utf-8")

    health_position = script.index("http://127.0.0.1:8000/health")
    readiness_position = script.index("http://127.0.0.1:8000/ready")
    assert health_position < readiness_position
    assert "Waiting for execution readiness (/ready)" in script


def test_compose_exposes_no_legacy_runtime_selector_or_task_queue_controls(
    compose_config: dict[str, Any],
) -> None:
    """Production-like startup must not expose a Postgres polling fallback."""
    services = compose_config["services"]
    api_env = services["api"]["environment"]
    worker_env = services["worker"]["environment"]
    retired_settings = {
        "CODE_AGENT_EXECUTION_RUNTIME",
        "CODE_AGENT_QUEUE_POLL_INTERVAL_SECONDS",
        "CODE_AGENT_QUEUE_LEASE_SECONDS",
        "CODE_AGENT_QUEUE_CAPACITY",
        "CODE_AGENT_QUEUE_WORKER_ID",
        "CODE_AGENT_CHECKPOINT_DB_PATH",
    }

    assert retired_settings.isdisjoint(api_env)
    assert retired_settings.isdisjoint(worker_env)
    assert worker_env["TEMPORAL_ADDRESS"] == "${TEMPORAL_ADDRESS_DOCKER:-temporal:7233}"
    assert worker_env["CODE_AGENT_QUEUE_MAX_ATTEMPTS"] == "${CODE_AGENT_QUEUE_MAX_ATTEMPTS:-3}"


def test_compose_includes_optional_phoenix_observability_service(
    compose_config: dict[str, Any],
) -> None:
    """Phoenix should be available as an opt-in local observability sidecar."""
    phoenix_service = compose_config["services"]["phoenix"]

    assert phoenix_service["image"] == "arizephoenix/phoenix:latest"
    assert "observability" in phoenix_service["profiles"]
    assert "127.0.0.1:6006:6006" in phoenix_service["ports"]
    assert "127.0.0.1:4317:4317" in phoenix_service["ports"]


def test_api_and_worker_expose_tracing_env_overrides(compose_config: dict[str, Any]) -> None:
    """API and worker services should wire tracing env vars for OTLP export."""
    api_env = compose_config["services"]["api"]["environment"]
    worker_env = compose_config["services"]["worker"]["environment"]

    assert api_env["CODE_AGENT_ENABLE_TRACING"] == "${CODE_AGENT_ENABLE_TRACING:-0}"
    assert (
        api_env["CODE_AGENT_TRACING_OTLP_ENDPOINT"]
        == "${CODE_AGENT_TRACING_OTLP_ENDPOINT:-http://phoenix:6006/v1/traces}"
    )
    assert worker_env["CODE_AGENT_ENABLE_TRACING"] == "${CODE_AGENT_ENABLE_TRACING:-0}"
    assert (
        worker_env["CODE_AGENT_TRACING_OTLP_ENDPOINT"]
        == "${CODE_AGENT_TRACING_OTLP_ENDPOINT:-http://phoenix:6006/v1/traces}"
    )


def test_api_and_worker_share_optional_deployment_identity_overrides(
    compose_config: dict[str, Any],
) -> None:
    """Evidence runs must pass one pinned build and environment to both runtimes."""
    api_env = compose_config["services"]["api"]["environment"]
    worker_env = compose_config["services"]["worker"]["environment"]

    assert api_env["BUILD_SHA"] == "${BUILD_SHA:-}"
    assert worker_env["BUILD_SHA"] == "${BUILD_SHA:-}"
    assert api_env["CODE_AGENT_ENV"] == "${CODE_AGENT_ENV:-local}"
    assert worker_env["CODE_AGENT_ENV"] == "${CODE_AGENT_ENV:-local}"


def test_api_and_worker_share_repository_allowlist_configuration(
    compose_config: dict[str, Any],
) -> None:
    """API and worker receive the same repository selection and setup settings."""
    api_env = compose_config["services"]["api"]["environment"]
    worker_env = compose_config["services"]["worker"]["environment"]
    for name in (
        "CODE_AGENT_ALLOWED_REPOS",
        "CODE_AGENT_SCOUT_ALLOWED_REPOS",
        "CODE_AGENT_PIP_REQUIREMENTS_REPOS",
    ):
        assert api_env[name] == f"${{{name}:-}}"
        assert worker_env[name] == api_env[name]


@pytest.mark.anyio
async def test_compose_worker_registry_admits_general_and_scout_reviews(
    compose_config: dict[str, Any],
) -> None:
    """Use the Compose worker settings to revalidate both kinds of repository key."""
    configured = {
        "CODE_AGENT_ALLOWED_REPOS": "general:https://example.com/general,shared:https://example.com/main",
        "CODE_AGENT_SCOUT_ALLOWED_REPOS": "scout:https://example.com/scout,shared:https://example.com/other",
    }
    worker_env = compose_config["services"]["worker"]["environment"]
    effective_env = {
        name: value if worker_env.get(name) == f"${{{name}:-}}" else ""
        for name, value in configured.items()
    }
    config = SystemConfig.load_from_env(effective_env)
    submissions = []

    class Service:
        def create_task_outcome(self, submission, **kwargs):
            submissions.append(submission)
            return SimpleNamespace(duplicate=False, task_snapshot=SimpleNamespace(task_id="task"))

    activity = ScheduledReviewActivities(Service(), config)
    for repo_key in ("general", "scout", "shared"):
        spec = ScheduleSpec(
            version=1,
            purpose="dependency_review",
            repo_key=repo_key,
            weekdays=("monday",),
            time="09:00",
            timezone="UTC",
        )
        result = await activity.submit("weekly", repo_key, spec.model_dump(mode="json"))
        assert result["outcome"] == "submitted"
    assert [submission.repo_url for submission in submissions] == [
        "https://example.com/general",
        "https://example.com/scout",
        "https://example.com/main",
    ]


def test_api_and_worker_expose_context_envelope_rollout_flag(
    compose_config: dict[str, Any],
) -> None:
    """The supported stack must honor the documented envelope rollback switch."""
    api_env = compose_config["services"]["api"]["environment"]
    worker_env = compose_config["services"]["worker"]["environment"]
    expected = "${CODE_AGENT_CONTEXT_ENVELOPE_ENABLED:-true}"

    assert api_env["CODE_AGENT_CONTEXT_ENVELOPE_ENABLED"] == expected
    assert worker_env["CODE_AGENT_CONTEXT_ENVELOPE_ENABLED"] == expected


def test_api_and_worker_expose_post_terminal_quality_evaluation_flag(
    compose_config: dict[str, Any],
) -> None:
    """The local stack must pass the evaluation-mode switch to API and worker."""
    api_env = compose_config["services"]["api"]["environment"]
    worker_env = compose_config["services"]["worker"]["environment"]
    expected = "${CODE_AGENT_ENABLE_POST_TERMINAL_QUALITY_EVALUATION_MODE:-0}"

    assert api_env["CODE_AGENT_ENABLE_POST_TERMINAL_QUALITY_EVALUATION_MODE"] == expected
    assert worker_env["CODE_AGENT_ENABLE_POST_TERMINAL_QUALITY_EVALUATION_MODE"] == expected


def test_api_and_worker_share_antigravity_profile_configuration(
    compose_config: dict[str, Any],
) -> None:
    """API profile validation must expose every Antigravity profile the worker can run."""
    api_env = compose_config["services"]["api"]["environment"]
    worker_env = compose_config["services"]["worker"]["environment"]

    for name in (
        "CODE_AGENT_ANTIGRAVITY_CLI_BIN",
        "CODE_AGENT_ANTIGRAVITY_MODEL",
        "CODE_AGENT_ANTIGRAVITY_TIMEOUT_SECONDS",
        "CODE_AGENT_ANTIGRAVITY_NATIVE_SANDBOX_ENABLED",
        "CODE_AGENT_ANTIGRAVITY_TOOL_PERMISSION",
        "CODE_AGENT_ANTIGRAVITY_ARTIFACT_REVIEW_POLICY",
    ):
        assert api_env[name] == worker_env[name]
