"""Exercise the operator-only SeenemAll handoff through Code Agent's application."""

import pytest
from fastapi.testclient import TestClient

from apps.api.auth import API_SHARED_SECRET_HEADER, ApiAuthConfig
from apps.api.main import create_app
from apps.api.routes import seenemall_release
from apps.api.seenemall_releases import SeenemAllRelease

ROUTE = "/system/deployments/seenemall"
SECRET = "a" * 32
HEADERS = {API_SHARED_SECRET_HEADER: SECRET}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CODE_AGENT_SEENEMALL_RELEASE_QUEUE", str(tmp_path))
    with TestClient(create_app(auth_config=ApiAuthConfig(shared_secret=SECRET))) as test_client:
        yield test_client


def test_queue_and_read_release_without_replaying(client, tmp_path):
    payload = {"run_id": "49934409222"}
    detail = f"{ROUTE}/{payload['run_id']}"
    assert client.get(detail, headers=HEADERS).status_code == 404
    queued = client.post(ROUTE, json=payload, headers=HEADERS)
    assert queued.status_code == 202
    assert queued.json() == {**payload, "state": "queued"}
    request = tmp_path / payload["run_id"]
    assert list(request.iterdir()) == []
    request.with_suffix(".rollback_failed").touch()
    assert client.get(detail, headers=HEADERS).json() == {**payload, "state": "rollback_failed"}
    request.with_suffix(".rolled_back").touch()
    assert client.get(detail, headers=HEADERS).json() == {**payload, "state": "rolled_back"}
    assert client.post(ROUTE, json=payload, headers=HEADERS).json() == {
        **payload,
        "state": "rolled_back",
    }


@pytest.mark.parametrize("headers,expected", [({}, 401), ({"Authorization": "Bearer x"}, 403)])
def test_operator_authentication_required(client, tmp_path, headers, expected):
    assert client.post(ROUTE, json={"run_id": "42"}, headers=headers).status_code == expected
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "payload",
    [
        {"run_id": "../42"},
        {"run_id": "42\n"},
        {"run_id": 42},
        {"run_id": "042"},
        {"run_id": "42", "project": "familyfin"},
        {"run_id": "1" * 19},
    ],
)
def test_only_a_run_id_can_cross_handoff(client, tmp_path, payload):
    assert client.post(ROUTE, json=payload, headers=HEADERS).status_code == 422
    assert list(tmp_path.iterdir()) == []


def test_invalid_run_path_cannot_read_queue(client):
    assert client.get(f"{ROUTE}/release-manifest", headers=HEADERS).status_code == 422


def test_inbox_symlinks_cannot_be_used_as_requests_or_status(client, tmp_path):
    (tmp_path / "42").symlink_to(tmp_path.parent, target_is_directory=True)
    assert client.post(ROUTE, json={"run_id": "42"}, headers=HEADERS).status_code == 404
    (tmp_path / "43").mkdir()
    (tmp_path / "43.deployed").symlink_to(__file__)
    assert client.get(f"{ROUTE}/43", headers=HEADERS).status_code == 404


def test_queue_disabled_by_default(client, monkeypatch):
    monkeypatch.delenv("CODE_AGENT_SEENEMALL_RELEASE_QUEUE")
    assert client.post(ROUTE, json={"run_id": "42"}, headers=HEADERS).status_code == 404


def test_queue_requires_a_configured_operator_secret(tmp_path, client):
    with TestClient(create_app(auth_config=ApiAuthConfig(shared_secret=None))) as unprotected_app:
        assert unprotected_app.post(ROUTE, json={"run_id": "42"}).status_code == 404
    assert list(tmp_path.iterdir()) == []


def test_missing_queue_fails_closed(client, monkeypatch, tmp_path):
    monkeypatch.setenv("CODE_AGENT_SEENEMALL_RELEASE_QUEUE", str(tmp_path / "missing"))
    assert client.post(ROUTE, json={"run_id": "42"}, headers=HEADERS).status_code == 503


def test_queue_disk_failure_fails_closed(client, tmp_path, monkeypatch):
    def fail_mkdir(*args, **kwargs):
        raise PermissionError("read-only inbox")

    monkeypatch.setattr(type(tmp_path), "mkdir", fail_mkdir)
    assert client.post(ROUTE, json={"run_id": "42"}, headers=HEADERS).status_code == 503


def test_list_combines_github_release_metadata_and_local_outcome(client, tmp_path, monkeypatch):
    release = SeenemAllRelease.model_validate(
        {
            "run_id": "42",
            "commit": "a" * 40,
            "created_at": "2026-12-17T07:00:00Z",
            "stage": "ready",
        }
    )
    monkeypatch.setattr(seenemall_release, "fetch_seenemall_releases", lambda: [release])
    assert client.get(ROUTE).status_code == 401
    assert client.get(ROUTE, headers=HEADERS).json() == [
        {**release.model_dump(mode="json"), "deployment": None}
    ]
    (tmp_path / "42").mkdir()
    (tmp_path / "42.already_current").touch()
    assert client.get(ROUTE, headers=HEADERS).json() == [
        {**release.model_dump(mode="json"), "deployment": "already_current"}
    ]


def test_list_hides_github_errors(client, monkeypatch):
    def fail():
        raise RuntimeError("private backend details")

    monkeypatch.setattr(seenemall_release, "fetch_seenemall_releases", fail)
    response = client.get(ROUTE, headers=HEADERS)
    assert response.status_code == 502
    assert response.json() == {"detail": "Could not load SeenemAll releases."}
