"""Exercise the operator-only SeenemAll handoff through Code Agent's application."""

import json
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from apps.api.auth import (
    API_SHARED_SECRET_HEADER,
    DASHBOARD_COOKIE_NAME,
    ApiAuthConfig,
    create_dashboard_token,
)
from apps.api.main import create_app
from apps.api.routes import seenemall_release
from apps.api.seenemall_releases import SeenemAllRelease
from scripts import run_seenemall_release_queue as runner

ROUTE = "/system/deployments/seenemall"
SECRET = "a" * 32
HEADERS = {API_SHARED_SECRET_HEADER: SECRET}
DASHBOARD_ORIGIN = "http://testserver"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CODE_AGENT_SEENEMALL_RELEASE_QUEUE", str(tmp_path))
    auth = ApiAuthConfig(shared_secret=SECRET, allowed_origins=[DASHBOARD_ORIGIN])
    with TestClient(create_app(auth_config=auth)) as test_client:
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


@pytest.fixture
def merge_github(tmp_path, monkeypatch):
    head = "a" * 40
    commit = "b" * 40
    pull = {
        "base": {"repo": {"full_name": runner.REPO}, "ref": "master"},
        "head": {"sha": head},
        "state": "open",
        "draft": False,
        "mergeable": True,
        "mergeable_state": "clean",
    }
    review = {"state": "APPROVED", "commit_id": head, "user": {"login": "natanayalo"}}
    intent = tmp_path / f"pr-54-{head}"
    requests = []

    def github(request):
        requests.append((request.method, request.url.path))
        if request.url.path.endswith("/reviews"):
            return httpx.Response(200, json=[review])
        if request.url.path.endswith("/merge"):
            assert intent.is_dir()
            assert json.loads(request.content) == {"sha": head, "merge_method": "squash"}
            pull.update(state="closed", merged=True, merged_by={"login": runner.MERGE_BOT})
            return httpx.Response(200, json={"sha": commit, "merged": True})
        return httpx.Response(200, json=pull)

    monkeypatch.setattr(
        seenemall_release,
        "seenemall_github_client",
        lambda: httpx.Client(
            base_url=f"https://api.github.com/repos/{runner.REPO}/",
            transport=httpx.MockTransport(github),
        ),
    )
    (tmp_path / ".dashboard-deploy-v1").touch()
    return {
        "head": head,
        "commit": commit,
        "pull": pull,
        "review": review,
        "intent": intent,
        "requests": requests,
    }


def test_merge_and_deploy_persists_intent_and_reports_host_outcome(client, tmp_path, merge_github):
    url = f"{ROUTE}/merge-deploy"
    payload = {"pr_number": 54, "head_sha": merge_github["head"]}
    eligibility = client.get(f"{url}/eligibility/54/{payload['head_sha']}", headers=HEADERS)
    assert eligibility.json()["eligible"] is True
    client.cookies.set(DASHBOARD_COOKIE_NAME, create_dashboard_token(SECRET))
    for _ in range(2):
        response = client.post(url, json=payload, headers={"Origin": DASHBOARD_ORIGIN})
        assert response.status_code == 202
        assert response.json()["state"] == "merging"
    assert [method for method, _ in merge_github["requests"]].count("PUT") == 1

    assert client.get(url, headers=HEADERS).json() == [
        {**payload, "state": "merging", "commit": None, "run_id": None}
    ]


def test_dashboard_click_to_runner_result(client, tmp_path, monkeypatch, merge_github):
    url = f"{ROUTE}/merge-deploy"
    payload = {"pr_number": 54, "head_sha": merge_github["head"]}
    client.cookies.set(DASHBOARD_COOKIE_NAME, create_dashboard_token(SECRET))
    assert client.post(url, json=payload, headers={"Origin": DASHBOARD_ORIGIN}).status_code == 202
    commit = merge_github["commit"]
    run_id = "49934409222"
    pull = {**merge_github["pull"], "merge_commit_sha": commit}
    release_run = {
        "head_sha": commit,
        "id": int(run_id),
        "status": "completed",
        "conclusion": "success",
    }

    def github(executable, *args):
        return json.dumps(
            pull if args[-1].endswith("/pulls/54") else {"workflow_runs": [release_run]}
        )

    monkeypatch.setattr(runner, "command", github)
    site_dir = tmp_path / "site"
    site_dir.mkdir()
    site = runner.Site(site_dir, "docker", "gh", 1)
    for method in ("engine", "verify_schema", "rollout", "smoke"):
        monkeypatch.setattr(runner.Site, method, Mock())
    monkeypatch.setattr(runner.Site, "configured_images", Mock(return_value={}))
    images = {
        service: f"ghcr.io/natanayalo/seenemall-{service}@sha256:{'e' * 64}"
        for service in runner.LIVE_SERVICES
    }
    approved = Mock(return_value=images)
    monkeypatch.setattr(runner, "approved_images", approved)
    runner.poll(site, tmp_path)

    approved.assert_called_once_with("gh", run_id, site_dir, dashboard_commit=commit)
    site.rollout.assert_called_once_with(site.candidate, images)
    assert client.get(url, headers=HEADERS).json() == [
        {**payload, "state": "deployed", "commit": commit, "run_id": run_id}
    ]


@pytest.mark.parametrize(
    "issue",
    [
        "runner_missing",
        "stale_review",
        "updated_head",
        "no_operator",
        "header_only",
        "foreign_origin",
    ],
)
def test_merge_and_deploy_requires_runner_operator_and_exact_review(
    client, tmp_path, merge_github, issue
):
    headers = {"Origin": DASHBOARD_ORIGIN}
    if issue == "no_operator":
        headers = {"Authorization": "Bearer x"}
    elif issue == "header_only":
        headers = HEADERS
    else:
        client.cookies.set(DASHBOARD_COOKIE_NAME, create_dashboard_token(SECRET))
        if issue == "foreign_origin":
            headers = {"Origin": "https://example.com"}
    if issue == "runner_missing":
        (tmp_path / ".dashboard-deploy-v1").unlink()
    if issue == "stale_review":
        merge_github["review"]["commit_id"] = "c" * 40
    if issue == "updated_head":
        merge_github["pull"]["head"]["sha"] = "c" * 40
    response = client.post(
        f"{ROUTE}/merge-deploy",
        json={"pr_number": 54, "head_sha": merge_github["head"]},
        headers=headers,
    )
    expected = {
        "no_operator": 403,
        "header_only": 401,
        "foreign_origin": 403,
        "runner_missing": 503,
    }
    assert response.status_code == expected.get(issue, 409)
    assert not merge_github["intent"].exists()
    assert "PUT" not in [method for method, _ in merge_github["requests"]]


def test_merge_requests_reject_invalid_heads_and_symlinked_inboxes(client, tmp_path, merge_github):
    client.cookies.set(DASHBOARD_COOKIE_NAME, create_dashboard_token(SECRET))
    url = f"{ROUTE}/merge-deploy"
    headers = {"Origin": DASHBOARD_ORIGIN}
    response = client.post(url, json={"pr_number": 54, "head_sha": "../escape"}, headers=headers)
    assert response.status_code == 422
    merge_github["intent"].symlink_to(tmp_path.parent, target_is_directory=True)
    response = client.post(
        url, json={"pr_number": 54, "head_sha": merge_github["head"]}, headers=headers
    )
    assert response.status_code == 404
    assert merge_github["requests"] == []
