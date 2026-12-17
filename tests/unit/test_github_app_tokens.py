"""Tests for broker-side GitHub App installation token minting."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from orchestrator import github_app_tokens as app_tokens
from orchestrator.github_app_tokens import (
    GitHubAppConfig,
    build_app_jwt,
    load_github_app_config,
    mint_installation_token,
    resolve_github_app_installation_token,
    resolve_installation_id,
)
from orchestrator.github_credentials import resolve_repository_github_token


def _config() -> tuple[GitHubAppConfig, str]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return GitHubAppConfig("42", pem, "default", {"acme/repo": "repo-id", "acme": "owner-id"}), pem


def _response(token: str = "installation-token", expires: datetime | None = None) -> MagicMock:
    response = MagicMock()
    response.__enter__.return_value = response
    response.__exit__.return_value = None
    response.read.return_value = json.dumps(
        {
            "token": token,
            "expires_at": (expires or datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        }
    ).encode()
    return response


def test_app_jwt_has_expected_rs256_claims() -> None:
    config, pem = _config()
    token = build_app_jwt(config.app_id, pem, now=1000)
    public_key = serialization.load_pem_private_key(pem.encode(), password=None).public_key()
    claims = jwt.decode(
        token,
        public_key,
        algorithms=["RS256"],
        options={"verify_iat": False, "verify_exp": False},
    )
    assert claims == {"iat": 940, "exp": 1540, "iss": "42"}


def test_installation_exchange_scopes_single_repository(monkeypatch) -> None:
    config, _ = _config()
    app_tokens._TOKEN_CACHE._tokens.clear()
    response = _response()
    opened: list[tuple[object, int]] = []
    monkeypatch.setattr(
        app_tokens,
        "urlopen",
        lambda request, timeout: opened.append((request, timeout)) or response,
    )
    assert mint_installation_token(config, repo_spec="acme/repo", now=1000) == "installation-token"
    request, timeout = opened[0]
    assert request.full_url.endswith("/app/installations/repo-id/access_tokens")
    assert request.get_header("Authorization").startswith("Bearer ")
    assert request.get_header("Accept") == "application/vnd.github+json"
    assert json.loads(request.data) == {"repositories": ["repo"]}
    assert timeout == 30


def test_token_cache_hits_and_refreshes_inside_120_seconds(monkeypatch) -> None:
    config, _ = _config()
    app_tokens._TOKEN_CACHE._tokens.clear()
    calls = iter((_response("first", datetime.fromtimestamp(5000, UTC)), _response("second")))
    monkeypatch.setattr(app_tokens, "urlopen", lambda *_args, **_kwargs: next(calls))
    assert mint_installation_token(config, repo_spec="acme/repo", now=1000) == "first"
    assert mint_installation_token(config, repo_spec="acme/repo", now=2000) == "first"
    assert mint_installation_token(config, repo_spec="acme/repo", now=4881) == "second"


def test_installation_id_lookup_order_and_case() -> None:
    config, _ = _config()
    assert resolve_installation_id(config, "ACME/REPO") == "repo-id"
    assert resolve_installation_id(config, "Acme/other") == "owner-id"
    assert resolve_installation_id(config, "other/repo") == "default"
    assert resolve_installation_id(config, None) == "default"


def test_config_reads_inline_newlines_and_file_key(tmp_path) -> None:
    config = load_github_app_config(
        {"CODE_AGENT_GITHUB_APP_ID": "42", "CODE_AGENT_GITHUB_APP_PRIVATE_KEY": "line1\\nline2"}
    )
    assert config is not None and config.private_key_pem == "line1\nline2"
    path = tmp_path / "key.pem"
    path.write_text("pem", encoding="utf-8")
    file_config = load_github_app_config(
        {"CODE_AGENT_GITHUB_APP_ID": "42", "CODE_AGENT_GITHUB_APP_PRIVATE_KEY_PATH": str(path)}
    )
    assert file_config is not None and file_config.private_key_pem == "pem"


def test_repository_config_rejects_conflicting_installation_ids() -> None:
    env = {
        "CODE_AGENT_GITHUB_APP_ID": "123",
        "CODE_AGENT_GITHUB_APP_PRIVATE_KEY": "test-key",
        "CODE_AGENT_GITHUB_APP_INSTALLATION_IDS": "owner/seenemall:1234",
        "CODE_AGENT_REPOSITORY_CONFIG": (
            '{"repos":{"seenemall":{"url":"https://github.com/owner/SeenemAll.git",'
            '"github_app_installation_id":"5678"}}}'
        ),
    }

    with pytest.raises(ValueError, match="Conflicting GitHub App installations.*owner/seenemall"):
        load_github_app_config(env)


def test_failed_exchange_returns_none_and_environment_resolution_falls_back(monkeypatch) -> None:
    config, _ = _config()
    app_tokens._TOKEN_CACHE._tokens.clear()
    monkeypatch.setenv("GH_TOKEN", "static-token")
    monkeypatch.setattr(app_tokens, "urlopen", MagicMock(side_effect=OSError("offline")))
    assert mint_installation_token(config, repo_spec="acme/repo", now=20000) is None
    assert resolve_github_app_installation_token(env={}) is None
    monkeypatch.setattr(
        "orchestrator.github_credentials.resolve_github_app_installation_token",
        MagicMock(return_value=None),
    )
    assert (
        resolve_repository_github_token(
            task_id=None, task_secrets={}, secret_refs=None, secret_store=None
        )
        == "static-token"
    )


def test_credential_resolver_precedence_and_environment_opt_out(monkeypatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "static-token")
    mint = MagicMock(return_value="app-token")
    monkeypatch.setattr(
        "orchestrator.github_credentials.resolve_github_app_installation_token", mint
    )
    args = {"task_id": None, "task_secrets": {}, "secret_refs": None, "secret_store": None}
    assert resolve_repository_github_token(**args, repo_spec="acme/repo") == "app-token"
    mint.assert_called_once_with(repo_spec="acme/repo")
    assert resolve_repository_github_token(**args, include_environment=False) is None
    direct_args = {**args, "task_secrets": {"GH_TOKEN": "direct"}}
    assert resolve_repository_github_token(**direct_args) == "direct"
    mint.return_value = None
    assert resolve_repository_github_token(**args) == "static-token"


@pytest.mark.parametrize("legacy_config", [False, True])
def test_required_app_repository_fails_closed_for_all_legacy_credentials(
    monkeypatch, legacy_config
) -> None:
    if legacy_config:
        monkeypatch.setenv("CODE_AGENT_GITHUB_APP_REQUIRED_REPOS", " owner/other, Owner/SeenemAll ")
    else:
        monkeypatch.setenv(
            "CODE_AGENT_REPOSITORY_CONFIG",
            '{"repos":{"seenemall":{"url":"https://github.com/owner/SeenemAll.git",'
            '"github_app_installation_id":"1234"}}}',
        )
        monkeypatch.setenv("CODE_AGENT_GITHUB_APP_ID", "123")
        monkeypatch.setenv("CODE_AGENT_GITHUB_APP_PRIVATE_KEY", "test-key")
        config = load_github_app_config()
        assert config is not None
        assert resolve_installation_id(config, "Owner/SeenemAll") == "1234"
    monkeypatch.setenv("GH_TOKEN", "legacy-token")
    mint = MagicMock(return_value="seenemall-app-token")
    monkeypatch.setattr(
        "orchestrator.github_credentials.resolve_github_app_installation_token", mint
    )
    store = MagicMock()
    args = {
        "task_id": "task",
        "task_secrets": {"GH_TOKEN": "direct-token"},
        "secret_refs": [{"name": "ephem_broker"}],
        "secret_store": store,
    }
    assert (
        resolve_repository_github_token(**args, repo_spec="OWNER/SEENEMALL")
        == "seenemall-app-token"
    )
    mint.assert_called_once_with(repo_spec="OWNER/SEENEMALL")
    mint.return_value = None
    assert resolve_repository_github_token(**args, repo_spec="owner/seenemall") is None
    store.get_record.assert_not_called()
    assert resolve_repository_github_token(**args, repo_spec="owner/code-agent") == "direct-token"
    assert (
        resolve_repository_github_token(
            **{**args, "task_secrets": {}, "secret_refs": None}, repo_spec="owner/code-agent"
        )
        == "legacy-token"
    )
