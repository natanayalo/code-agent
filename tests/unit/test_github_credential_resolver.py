"""Shared repository GitHub credential selection tests."""

from unittest.mock import MagicMock

from orchestrator.github_credentials import resolve_repository_github_token
from sandbox.secrets import EphemeralSecretRecord, SecretExposurePolicy, SecretScope


def _record(
    *, task_id="task-1", scope=SecretScope.GIT_PUSH, policy=SecretExposurePolicy.BROKER_ONLY
):
    return EphemeralSecretRecord(
        handle_id="ephem_token",
        task_id=task_id,
        value="broker-token",
        required_scope=scope,
        exposure_policy=policy,
    )


def test_credential_precedence(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "environment-token")
    store = MagicMock()
    store.get_record.return_value = _record()
    args = dict(task_id="task-1", secret_refs=[{"name": "ephem_token"}], secret_store=store)
    assert (
        resolve_repository_github_token(**args, task_secrets={"GITHUB_TOKEN": "direct"}) == "direct"
    )
    assert resolve_repository_github_token(**args, task_secrets={}) == "broker-token"
    store.get_record.return_value = None
    assert resolve_repository_github_token(**args, task_secrets={}) == "environment-token"


def test_rejects_expired_foreign_task_and_ineligible_records(monkeypatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    store = MagicMock()
    for record in (
        None,  # expired/absent records are omitted by the store
        _record(task_id="another-task"),
        _record(policy=SecretExposurePolicy.SANDBOX_ENV),
        _record(scope=SecretScope.PROVIDER_AUTH),
    ):
        store.get_record.return_value = record
        assert (
            resolve_repository_github_token(
                task_id="task-1",
                task_secrets={},
                secret_refs=[{"name": "ephem_token"}],
                secret_store=store,
            )
            is None
        )


def test_registered_secret_resolves_configured_source_key(monkeypatch):
    from sandbox.secrets import RegisteredSecretDefinition, SecretRegistry, SecretSource

    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    registry = SecretRegistry(
        [
            RegisteredSecretDefinition(
                name="seenemall_pat",
                source=SecretSource.SECRET_STORE,
                source_key="SEENEMALL_GITHUB_TOKEN",
                required_scope=SecretScope.GIT_PUSH,
                exposure_policy=SecretExposurePolicy.BROKER_ONLY,
            )
        ]
    )
    record = EphemeralSecretRecord(
        handle_id="SEENEMALL_GITHUB_TOKEN",
        task_id="task-1",
        value="custom-source-key-token",
        required_scope=SecretScope.GIT_PUSH,
        exposure_policy=SecretExposurePolicy.BROKER_ONLY,
    )
    store = MagicMock()
    store.get_record.side_effect = lambda key, *, task_id=None: (
        record if key == "SEENEMALL_GITHUB_TOKEN" and task_id == "task-1" else None
    )

    resolved = resolve_repository_github_token(
        task_id="task-1",
        task_secrets={},
        secret_refs=[{"name": "seenemall_pat"}],
        secret_store=store,
        secret_registry=registry,
    )

    assert resolved == "custom-source-key-token"
    store.get_record.assert_called_once_with("SEENEMALL_GITHUB_TOKEN", task_id="task-1")
