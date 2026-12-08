"""FastAPI dependency helpers for the API entrypoints."""

from __future__ import annotations

import hashlib
import hmac
import logging
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from apps.api.task_schemas import SanitizedCreateTaskIngress, SanitizedTaskReplayIngress
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session, sessionmaker

from apps.api.auth import (
    API_SHARED_SECRET_HEADER,
    DASHBOARD_COOKIE_NAME,
    GITHUB_WEBHOOK_SIGNATURE_HEADER,
    TELEGRAM_WEBHOOK_SECRET_HEADER,
    ApiAuthConfig,
    decode_dashboard_token,
)
from apps.api.client_token_auth import (
    authenticate_and_authorize_request,
    has_bearer_authorization,
)
from apps.api.client_tokens import ClientPrincipal
from apps.api.config import SystemConfig
from apps.api.github_body import read_github_body
from apps.api.telegram_security import SECRET_PATTERN
from orchestrator.execution import TaskExecutionService

logger = logging.getLogger(__name__)


def get_task_service(request: Request) -> TaskExecutionService:
    """Return the configured task service or fail clearly when unavailable."""
    task_service = cast(
        TaskExecutionService | None, getattr(request.app.state, "task_service", None)
    )
    if task_service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Task execution service is not configured for this app instance.",
        )
    return task_service


def get_api_auth_config(request: Request) -> ApiAuthConfig:
    """Return the configured inbound auth settings for the app instance."""
    return cast(ApiAuthConfig, request.app.state.api_auth_config)


def get_system_config(request: Request) -> SystemConfig:
    """Return the pre-loaded system configuration for the app instance."""
    return cast(SystemConfig, request.app.state.system_config)


def get_session_factory(request: Request) -> sessionmaker[Session]:
    """Return the persistence session factory for bridge auth or fail closed."""
    explicit_factory = getattr(request.app.state, "session_factory", None)
    if explicit_factory is not None:
        return cast(sessionmaker[Session], explicit_factory)
    task_service = getattr(request.app.state, "task_service", None)
    service_factory = getattr(task_service, "session_factory", None)
    if service_factory is not None:
        return cast(sessionmaker[Session], service_factory)
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Persistence session factory is not configured for this app instance.",
    )


def _reject_bearer_token_on_operator_route(request: Request) -> None:
    """Reject Bearer tokens on operator routes even when operator credentials are present."""
    if has_bearer_authorization(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Bearer tokens are confined to the bridge and cannot authenticate "
                "operator endpoints."
            ),
        )


def require_scoped_client_token(
    required_scope: str,
    *,
    operation: str | None = None,
) -> Callable[..., ClientPrincipal]:
    """Build a FastAPI dependency that validates a scoped bridge bearer token."""
    resolved_operation = operation or required_scope

    def _dependency(
        request: Request,
        session_factory: sessionmaker[Session] = Depends(get_session_factory),
        system_config: SystemConfig = Depends(get_system_config),
    ) -> ClientPrincipal:
        return authenticate_and_authorize_request(
            request=request,
            session_factory=session_factory,
            system_config=system_config,
            required_scope=required_scope,
            operation=resolved_operation,
        )

    return _dependency


def _ensure_secret_matches(
    *,
    request: Request,
    expected_secret: str,
    header_name: str,
    missing_detail: str,
    invalid_detail: str,
) -> None:
    """Reject requests with missing or invalid shared-secret headers."""
    provided_secret = request.headers.get(header_name)
    if provided_secret is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=missing_detail,
        )
    if not hmac.compare_digest(provided_secret, expected_secret):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=invalid_detail,
        )


def require_api_auth(request: Request) -> None:
    """Require the shared API secret for direct task and generic webhook routes."""
    _reject_bearer_token_on_operator_route(request)
    auth_config = get_api_auth_config(request)
    if auth_config.shared_secret is None:
        if getattr(request.app.state, "task_service", None) is None:
            return
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="API authentication is not configured for this app instance.",
        )

    _ensure_secret_matches(
        request=request,
        expected_secret=auth_config.shared_secret,
        header_name=API_SHARED_SECRET_HEADER,
        missing_detail=f"Missing {API_SHARED_SECRET_HEADER} header.",
        invalid_detail="Invalid API authentication secret.",
    )


def require_dashboard_user(request: Request) -> None:
    """Require a valid dashboard session cookie."""
    _reject_bearer_token_on_operator_route(request)
    auth_config = get_api_auth_config(request)
    if auth_config.shared_secret is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="API authentication is not configured for this app instance.",
        )

    token = request.cookies.get(DASHBOARD_COOKIE_NAME)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing session cookie.",
        )

    payload = decode_dashboard_token(token, auth_config.shared_secret)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or expired session token.",
        )


def enforce_csrf_protection(request: Request) -> None:
    """Reject requests from untrusted origins when using cookie authentication."""
    auth_config = get_api_auth_config(request)

    # 1. Fail closed if allowed origins are not configured.
    if not auth_config.allowed_origins:
        logger.warning(
            "DASHBOARD AUTH WARNING: CODE_AGENT_ALLOWED_ORIGINS is not set. "
            "Dashboard login will succeed, but all state-changing actions "
            "(approval, replay, etc.) will be blocked."
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF protection: Allowed origins are not configured.",
        )

    # 2. Extract and normalize Origin (preferred) or Referer.
    origin = request.headers.get("Origin")
    if not origin:
        referer = request.headers.get("Referer")
        if referer:
            # Extract scheme://host[:port] from Referer
            parsed = urlparse(referer)
            if parsed.scheme and parsed.netloc:
                origin = f"{parsed.scheme}://{parsed.netloc}"

    if not origin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF protection: Missing Origin or Referer header.",
        )

    # 3. Normalize: trim trailing slash and convert to lowercase for comparison.
    normalized_origin = origin.rstrip("/").lower()

    # 4. Direct match against pre-normalized allowlist.
    if normalized_origin not in auth_config.allowed_origins:
        logger.warning(f"CSRF check failed: Origin '{normalized_origin}' not in allowlist.")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"CSRF protection: Origin '{normalized_origin}' is not trusted.",
        )


def require_any_valid_auth(request: Request) -> None:
    """Allow either header-based or cookie-based authentication."""
    _reject_bearer_token_on_operator_route(request)
    auth_config = get_api_auth_config(request)
    if auth_config.shared_secret is None:
        # If task service is active but no secret is set, it's a server misconfiguration.
        if getattr(request.app.state, "task_service", None) is not None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="API authentication is not configured for this app instance.",
            )
        return

    # 1. Try header first (for automation/CLI).
    if API_SHARED_SECRET_HEADER in request.headers:
        # If header is present, it MUST be valid. No fallback if invalid.
        require_api_auth(request)
        return

    # 2. Try cookie (for dashboard).
    token = request.cookies.get(DASHBOARD_COOKIE_NAME)
    if token:
        require_dashboard_user(request)
        # If cookie auth is used, enforce CSRF protection for mutating methods.
        if request.method in ("POST", "PUT", "DELETE", "PATCH"):
            enforce_csrf_protection(request)
        return

    # 3. Both missing
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=(
            f"Authentication required: Provide {API_SHARED_SECRET_HEADER} header or session cookie."
        ),
    )


def require_telegram_webhook_auth(request: Request) -> None:
    """Require explicit enablement and one well-formed authenticated header."""
    auth_config = get_api_auth_config(request)
    if not auth_config.telegram_webhook_enabled:
        raise HTTPException(status_code=404, detail="Not found")
    expected = auth_config.telegram_webhook_secret
    if not expected:
        raise HTTPException(status_code=503, detail="Telegram authentication is not configured")
    values = request.headers.getlist(TELEGRAM_WEBHOOK_SECRET_HEADER)
    if not values:
        raise HTTPException(status_code=401, detail="Missing Telegram webhook authentication")
    if len(values) != 1 or not SECRET_PATTERN.fullmatch(values[0]):
        raise HTTPException(status_code=403, detail="Invalid Telegram webhook authentication")
    if not hmac.compare_digest(values[0].encode("ascii"), expected.encode("ascii")):
        raise HTTPException(status_code=403, detail="Invalid Telegram webhook authentication")


async def require_github_webhook_auth(request: Request) -> bytes:
    """Validate GitHub webhook HMAC-SHA256 signature against request body."""
    auth_config = get_api_auth_config(request)
    if not auth_config.github_webhook_secret:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="GitHub webhook authentication is not configured for this app instance.",
        )
    signature_header = request.headers.get(GITHUB_WEBHOOK_SIGNATURE_HEADER)
    if not signature_header:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Missing {GITHUB_WEBHOOK_SIGNATURE_HEADER} header.",
        )
    body = await read_github_body(request)
    expected_mac = hmac.new(
        auth_config.github_webhook_secret.encode("utf-8"),
        body,
        hashlib.sha256,
    ).hexdigest()
    expected_header = f"sha256={expected_mac}"
    if not hmac.compare_digest(signature_header, expected_header):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid GitHub webhook signature.",
        )
    return body


def _check_no_raw_secrets(raw_body: Any) -> None:
    if isinstance(raw_body, Mapping):
        raw_secrets = raw_body.get("secrets")
        if raw_secrets is not None and raw_secrets != {}:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "code": "DeprecatedLegacySecretsError",
                    "message": (
                        "Legacy raw secrets are no longer accepted. Use secret_refs instead."
                    ),
                },
            )
        raw_refs = raw_body.get("secret_refs")
        if isinstance(raw_refs, list | tuple):
            for ref in raw_refs:
                if isinstance(ref, Mapping) and ref.get("metadata"):
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail={
                            "code": "InvalidSecretRefMetadataError",
                            "message": (
                                "SecretRef metadata must be empty for security policy compliance."
                            ),
                        },
                    )


async def get_sanitized_webhook_payload(request: Request) -> Any:
    from fastapi.exceptions import RequestValidationError
    from pydantic import ValidationError

    from apps.api.routes.webhook import WebhookPayload

    try:
        raw_body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    _check_no_raw_secrets(raw_body)

    if isinstance(raw_body, Mapping) and "secrets" in raw_body and not raw_body["secrets"]:
        raw_body = {k: v for k, v in raw_body.items() if k != "secrets"}

    try:
        return WebhookPayload.model_validate(raw_body)
    except ValidationError as e:
        raise RequestValidationError(e.errors())


async def get_sanitized_task_ingress(request: Request) -> SanitizedCreateTaskIngress:
    from fastapi.exceptions import RequestValidationError
    from pydantic import ValidationError

    from apps.api.task_schemas import CreateTaskRequest, SanitizedCreateTaskIngress
    from sandbox.ingress import sanitize_legacy_ingress_payload

    try:
        raw_body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    _check_no_raw_secrets(raw_body)

    try:
        sanitized_copy = sanitize_legacy_ingress_payload(raw_body)
    except ValueError as e:
        raise RequestValidationError([{"loc": ("body",), "msg": str(e), "type": "value_error"}])

    if isinstance(sanitized_copy, dict) and "secrets" in sanitized_copy:
        sanitized_copy = {k: v for k, v in sanitized_copy.items() if k != "secrets"}

    try:
        validated = CreateTaskRequest.model_validate(sanitized_copy)
    except ValidationError as e:
        raise RequestValidationError(e.errors())

    validated.secrets = {}
    return SanitizedCreateTaskIngress(request=validated)


async def get_sanitized_task_replay_ingress(request: Request) -> SanitizedTaskReplayIngress:
    from fastapi.exceptions import RequestValidationError
    from pydantic import ValidationError

    from apps.api.task_schemas import SanitizedTaskReplayIngress
    from orchestrator.execution_types import TaskReplayRequest
    from sandbox.ingress import sanitize_legacy_ingress_payload

    try:
        body_bytes = await request.body()
        if not body_bytes:
            return SanitizedTaskReplayIngress(request=None)
        raw_body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    _check_no_raw_secrets(raw_body)

    try:
        sanitized_copy = sanitize_legacy_ingress_payload(raw_body)
    except ValueError as e:
        raise RequestValidationError([{"loc": ("body",), "msg": str(e), "type": "value_error"}])

    if isinstance(sanitized_copy, dict) and "secrets" in sanitized_copy:
        sanitized_copy = {k: v for k, v in sanitized_copy.items() if k != "secrets"}

    try:
        validated = TaskReplayRequest.model_validate(sanitized_copy)
    except ValidationError as e:
        raise RequestValidationError(e.errors())

    if validated.secrets is not None:
        validated.secrets = {}
    return SanitizedTaskReplayIngress(request=validated)
