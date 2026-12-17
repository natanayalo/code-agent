"""Bootstrap FastAPI application for local development."""

from __future__ import annotations

import asyncio  # noqa: E402
import logging  # noqa: E402
import os  # noqa: E402
from collections.abc import AsyncIterator  # noqa: E402
from contextlib import asynccontextmanager  # noqa: E402
from typing import Any

from fastapi import FastAPI, Request, Response, status  # noqa: E402
from fastapi.encoders import jsonable_encoder  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from apps.api.auth import (  # noqa: E402
    API_SHARED_SECRET_ENV_VAR,
    ApiAuthConfig,
    build_api_auth_config_from_env,
)
from apps.api.ci_polling import CIPollingScheduler  # noqa: E402
from apps.api.config import SystemConfig  # noqa: E402
from apps.api.mcp_facade import mount_mcp_facade  # noqa: E402
from apps.api.progress import create_outbound_http_clients  # noqa: E402
from apps.api.readiness_alerts import (  # noqa: E402
    ReadinessAlertMonitor,
    readiness_alert_configuration,
)
from apps.api.routes.auth import router as auth_router  # noqa: E402
from apps.api.routes.bridge_tasks import router as bridge_tasks_router  # noqa: E402
from apps.api.routes.github import router as github_router  # noqa: E402
from apps.api.routes.health import router as health_router  # noqa: E402
from apps.api.routes.knowledge_base import router as knowledge_base_router  # noqa: E402
from apps.api.routes.metrics import router as metrics_router  # noqa: E402
from apps.api.routes.proposals import router as proposals_router  # noqa: E402
from apps.api.routes.readiness_alerts import router as readiness_alerts_router  # noqa: E402
from apps.api.routes.schedules import router as schedules_router  # noqa: E402
from apps.api.routes.seenemall_release import router as seenemall_release_router  # noqa: E402
from apps.api.routes.sessions import router as sessions_router  # noqa: E402
from apps.api.routes.system import router as system_router  # noqa: E402
from apps.api.routes.tasks import router as tasks_router  # noqa: E402
from apps.api.routes.telegram import router as telegram_router  # noqa: E402
from apps.api.routes.webhook import router as webhook_router  # noqa: E402
from apps.api.scheduler import ScoutScheduler  # noqa: E402
from apps.api.task_service_factory import build_task_service_from_env  # noqa: E402
from apps.api.telegram_body import TelegramBodyLimitMiddleware
from apps.observability import configure_tracing_from_env  # noqa: E402
from apps.runtime import (  # noqa: E402
    RUN_API_ENV_VAR,
    initialize_persisted_cutover,
    should_run_api,
    validate_cutover_configuration,
)
from orchestrator.execution import (  # noqa: E402
    TaskExecutionService,
    bootstrap_phoenix_project_id,
    shutdown_callback_dns_executor,
)
from sandbox.secrets import DeprecatedLegacySecretsError  # noqa: E402

logger = logging.getLogger(__name__)


def _build_readiness_alert_monitor(app: FastAPI) -> ReadinessAlertMonitor | None:
    """Build the opt-in API monitor only when destination and existing credentials exist."""
    from apps.api.webhook_alerts import webhook_configuration

    configured = readiness_alert_configuration()
    webhook = webhook_configuration(os.environ)
    task_service = getattr(app.state, "task_service", None)
    clients = getattr(app.state, "outbound_http_clients", None)
    session_factory = getattr(task_service, "session_factory", None)
    if (
        (configured is None and webhook is None)
        or task_service is None
        or session_factory is None
        or clients is None
    ):
        return None
    chat_id, bot_token = configured or ("", "")
    return ReadinessAlertMonitor(
        task_service=task_service,
        session_factory=session_factory,
        telegram_client=clients.telegram,
        bot_token=bot_token,
        chat_id=chat_id,
        webhook_destination=webhook,
        api_base_url=os.environ.get("CODE_AGENT_TELEGRAM_API_BASE_URL", "https://api.telegram.org"),
    )


def _start_readiness_alert_monitor(app: FastAPI) -> ReadinessAlertMonitor | None:
    """Build, start, and publish the opt-in API readiness monitor."""
    monitor = _build_readiness_alert_monitor(app)
    if monitor is not None:
        monitor.start()
    app.state.readiness_alert_monitor = monitor
    return monitor


def _validate_security_config(app: FastAPI) -> None:
    """Validate critical security configurations at startup."""
    # Startup validation for dashboard auth
    if app.state.api_auth_config.shared_secret and not app.state.api_auth_config.allowed_origins:
        logger.warning(
            "DASHBOARD AUTH WARNING: CODE_AGENT_ALLOWED_ORIGINS is not set. "
            "Dashboard login will succeed, but all state-changing actions "
            "(approval, replay, etc.) "
            "will fail due to mandatory CSRF protection. "
            "Set CODE_AGENT_ALLOWED_ORIGINS to the dashboard URL (e.g., http://localhost:3000)."
        )

    if app.state.task_service is not None and app.state.api_auth_config.shared_secret is None:
        raise RuntimeError(
            "Task service bootstrap requires "
            f"{API_SHARED_SECRET_ENV_VAR} to protect /tasks and /webhook."
        )

    # Verify secret encryption is active (Phase 4 security hardening)
    if (
        app.state.task_service is not None
        and not app.state.task_service.is_secret_encryption_active()
    ):
        logger.critical(
            "SECURITY WARNING: CODE_AGENT_ENCRYPTION_KEY is not set. "
            "Task secrets will be stored in PLAIN TEXT. "
            "To enable encryption, set CODE_AGENT_ENCRYPTION_KEY to a "
            "Base64-encoded 32-byte key (e.g., via "
            "'cryptography.fernet.Fernet.generate_key()')."
        )


@asynccontextmanager
async def _enter_mcp_lifespan(app: FastAPI) -> AsyncIterator[None]:
    mcp_facade = getattr(app.state, "mcp_facade", None)
    if mcp_facade is None:
        yield
        return
    async with mcp_facade.run_session_manager():
        yield


@asynccontextmanager
async def _run_managed_app_lifespan(
    app: FastAPI, auth_config: ApiAuthConfig | None
) -> AsyncIterator[None]:
    outbound_http_clients = create_outbound_http_clients()
    try:
        app.state.outbound_http_clients = outbound_http_clients
        app.state.api_auth_config = (
            auth_config if auth_config is not None else build_api_auth_config_from_env()
        )
        app.state.system_config = SystemConfig.load_from_env()

        built_service = build_task_service_from_env(outbound_http_clients=outbound_http_clients)
        app.state.task_service = built_service
        session_factory = getattr(built_service, "session_factory", None)
        if isinstance(session_factory, sessionmaker):
            initialize_persisted_cutover(session_factory)
        _validate_security_config(app)

        if app.state.task_service is not None:
            async with app.state.task_service:
                readiness_alert_monitor = _start_readiness_alert_monitor(app)
                scout_scheduler = ScoutScheduler(
                    task_service=app.state.task_service, config=app.state.system_config
                )
                scout_scheduler.start()
                ci_polling_scheduler = CIPollingScheduler(
                    task_service=app.state.task_service, config=app.state.system_config
                )
                ci_polling_scheduler.start()
                try:
                    async with _enter_mcp_lifespan(app):
                        yield
                finally:
                    if readiness_alert_monitor is not None:
                        await readiness_alert_monitor.stop()
                    await scout_scheduler.stop()
                    await ci_polling_scheduler.stop()
        else:
            async with _enter_mcp_lifespan(app):
                yield
    finally:
        results = await asyncio.gather(
            outbound_http_clients.telegram.aclose(),
            outbound_http_clients.webhook.aclose(),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, Exception):
                logger.warning(
                    "Failed to close outbound HTTP client during app shutdown",
                    exc_info=result,
                )
        shutdown_callback_dns_executor()


def _build_lifespan(
    task_service: TaskExecutionService | None, auth_config: ApiAuthConfig | None
) -> Any:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not should_run_api():
            raise RuntimeError(
                f"API runtime is disabled for this process. Set {RUN_API_ENV_VAR}=1 to enable it."
            )
        validate_cutover_configuration()

        configure_tracing_from_env(service_name="code-agent-api")
        bootstrap_phoenix_project_id()

        if task_service is None:
            async with _run_managed_app_lifespan(app, auth_config):
                yield
        else:
            try:
                app.state.api_auth_config = auth_config or ApiAuthConfig()
                app.state.system_config = SystemConfig.load_from_env()
                app.state.task_service = task_service
                session_factory = getattr(task_service, "session_factory", None)
                if isinstance(session_factory, sessionmaker):
                    initialize_persisted_cutover(session_factory)
                async with _enter_mcp_lifespan(app):
                    yield
            finally:
                shutdown_callback_dns_executor()

    return lifespan


def _register_routers(app: FastAPI) -> None:
    app.include_router(health_router)
    app.include_router(readiness_alerts_router)
    app.include_router(metrics_router)
    app.include_router(auth_router)
    app.include_router(tasks_router)
    app.include_router(bridge_tasks_router)
    app.include_router(proposals_router)
    app.include_router(schedules_router)
    app.include_router(sessions_router)
    app.include_router(system_router)
    app.include_router(seenemall_release_router)
    app.include_router(knowledge_base_router)
    app.include_router(webhook_router)
    app.include_router(github_router)
    app.include_router(telegram_router)


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(DeprecatedLegacySecretsError)
    async def deprecated_legacy_secrets_error_handler(
        request: Request, exc: DeprecatedLegacySecretsError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": {
                    "code": "DeprecatedLegacySecretsError",
                    "message": (
                        "Legacy raw secrets are no longer accepted. Use secret_refs instead."
                    ),
                }
            },
        )

    @app.exception_handler(RequestValidationError)
    async def request_validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> Response:
        for err in exc.errors():
            loc = tuple(str(x) for x in err.get("loc", ()))
            ctx_err = err.get("ctx", {}).get("error")
            if (
                isinstance(ctx_err, DeprecatedLegacySecretsError)
                or err.get("type") == "DeprecatedLegacySecretsError"
                or "secrets" in loc
            ):
                return JSONResponse(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    content={
                        "detail": {
                            "code": "DeprecatedLegacySecretsError",
                            "message": (
                                "Legacy raw secrets are no longer accepted. "
                                "Use secret_refs instead."
                            ),
                        }
                    },
                )
            if "secret_refs" in loc:
                return JSONResponse(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    content={
                        "detail": {
                            "code": "InvalidSecretRefError",
                            "message": "Invalid secret reference in request.",
                        }
                    },
                )
        encoded_errors = jsonable_encoder(exc.errors())
        if isinstance(encoded_errors, list):
            for item in encoded_errors:
                if isinstance(item, dict):
                    item.pop("input", None)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": encoded_errors},
        )


def create_app(
    *,
    task_service: TaskExecutionService | None = None,
    auth_config: ApiAuthConfig | None = None,
) -> FastAPI:
    """Create a FastAPI app with optional task-execution dependencies."""
    app = FastAPI(
        title="code-agent",
        version="0.1.0",
        description="Bootstrap API for the code-agent service.",
        lifespan=_build_lifespan(task_service, auth_config),
    )
    _register_routers(app)
    mount_mcp_facade(app)
    app.add_middleware(TelegramBodyLimitMiddleware)
    _register_exception_handlers(app)
    return app


app = create_app()
