"""Reconciliation credential selection stays scoped to delivery credentials."""

from unittest.mock import MagicMock, patch

from orchestrator.github_delivery_reconciliation import _task_github_token
from sandbox.secrets import EphemeralSecretRecord, SecretExposurePolicy, SecretScope


def test_broker_secret_takes_precedence_and_failures_do_not_leak(monkeypatch, caplog):
    monkeypatch.setenv("GH_TOKEN", "environment-token")
    task = MagicMock()
    task.id = "matched-task"
    task.secrets = {}
    task.secret_refs = [
        {"name": "other"},
        {"name": None},
        {"name": "ephem_failed"},
        {"name": "ephem_valid"},
    ]
    record = EphemeralSecretRecord(
        handle_id="ephem_valid",
        task_id=task.id,
        value="task-token",
        required_scope=SecretScope.GIT_PUSH,
        exposure_policy=SecretExposurePolicy.BROKER_ONLY,
    )
    store = MagicMock()
    store.get_record.side_effect = [RuntimeError("secret-value-should-not-appear"), record]
    with patch(
        "orchestrator.github_delivery_reconciliation.PostgresEphemeralSecretStore",
        return_value=store,
    ):
        assert _task_github_token(MagicMock(), task) == "task-token"
    assert "secret-value-should-not-appear" not in caplog.text
    assert all(call.kwargs["task_id"] == "matched-task" for call in store.get_record.call_args_list)


def test_legacy_task_credential_takes_precedence_over_environment(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "environment-token")
    task = MagicMock(secrets={"GITHUB_TOKEN": "task-token"})
    assert _task_github_token(MagicMock(), task) == "task-token"


def test_duplicate_credentials_are_not_retried(monkeypatch, caplog):
    from urllib.error import HTTPError

    from orchestrator.github_delivery_reconciliation import _fetch_current_pull_request

    monkeypatch.setenv("GH_TOKEN", "same-token")
    monkeypatch.setenv("GITHUB_TOKEN", "same-token")
    failure = HTTPError("https://api.github.com/", 401, "bad token", {}, None)
    with patch("orchestrator.github_delivery_reconciliation.urlopen", side_effect=failure) as fetch:
        assert _fetch_current_pull_request("https://github.com/owner/repo", 1, "same-token") is None
    assert fetch.call_count == 1
    assert "same-token" not in caplog.text


def test_app_only_reconciliation_never_retries_with_a_legacy_or_anonymous_request(monkeypatch):
    from urllib.error import HTTPError

    from orchestrator.github_delivery_reconciliation import _fetch_current_pull_request

    monkeypatch.setenv("CODE_AGENT_GITHUB_APP_REQUIRED_REPOS", "owner/seenemall")
    monkeypatch.setenv("GH_TOKEN", "legacy-token")
    failure = HTTPError("https://api.github.com/", 401, "bad token", {}, None)
    with patch("orchestrator.github_delivery_reconciliation.urlopen", side_effect=failure) as fetch:
        assert (
            _fetch_current_pull_request("https://github.com/owner/SeenemAll.git", 1, None) is None
        )
        fetch.assert_not_called()
        assert (
            _fetch_current_pull_request("https://github.com/owner/SeenemAll.git", 1, "app-token")
            is None
        )
    fetch.assert_called_once()
    assert fetch.call_args.args[0].get_header("Authorization") == "Bearer app-token"


def test_reconciliation_forwards_configured_secret_registry(monkeypatch):
    from sandbox.secrets import (
        RegisteredSecretDefinition,
        SecretRegistry,
        SecretSource,
    )

    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    registry = SecretRegistry(
        [
            RegisteredSecretDefinition(
                name="custom_repo_pat",
                source=SecretSource.SECRET_STORE,
                source_key="CUSTOM_REPO_PAT_KEY",
                required_scope=SecretScope.GIT_PUSH,
                exposure_policy=SecretExposurePolicy.BROKER_ONLY,
            )
        ]
    )
    task = MagicMock()
    task.id = "matched-task"
    task.secrets = {}
    task.secret_refs = [{"name": "custom_repo_pat"}]
    record = EphemeralSecretRecord(
        handle_id="CUSTOM_REPO_PAT_KEY",
        task_id=task.id,
        value="reconcile-source-key-token",
        required_scope=SecretScope.GIT_PUSH,
        exposure_policy=SecretExposurePolicy.BROKER_ONLY,
    )
    store = MagicMock()
    store.get_record.side_effect = lambda key, *, task_id=None: (
        record if key == "CUSTOM_REPO_PAT_KEY" and task_id == "matched-task" else None
    )
    with patch(
        "orchestrator.github_delivery_reconciliation.PostgresEphemeralSecretStore",
        return_value=store,
    ):
        assert (
            _task_github_token(MagicMock(), task, secret_registry=registry)
            == "reconcile-source-key-token"
        )
    store.get_record.assert_called_once_with("CUSTOM_REPO_PAT_KEY", task_id="matched-task")


def test_reconciliation_passes_repository_spec_to_token_resolver():
    task = MagicMock()
    task.id = "matched-task"
    task.secrets = {}
    task.secret_refs = []
    task.repo_url = "https://github.com/Acme/Widget.git"
    with (
        patch(
            "orchestrator.github_delivery_reconciliation.PostgresEphemeralSecretStore",
            return_value=MagicMock(),
        ),
        patch(
            "orchestrator.github_delivery_reconciliation.resolve_repository_github_token",
            return_value="app-token",
        ) as resolve_token,
    ):
        assert _task_github_token(MagicMock(), task) == "app-token"
    assert resolve_token.call_args.kwargs["repo_spec"] == "Acme/Widget"
