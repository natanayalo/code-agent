"""Verify the dashboard's read-only view of the SeenemAll release workflow."""

import httpx
import pytest

from apps.api import seenemall_releases as releases

REPO = {"full_name": releases.REPOSITORY}
BASE_RUN = {
    "id": 49934409222,
    "head_sha": "d" * 40,
    "created_at": "2026-12-17T07:00:00Z",
    "repository": REPO,
    "head_repository": REPO,
    "head_branch": "master",
    "event": "workflow_dispatch",
    "path": ".github/workflows/release.yml@refs/heads/master",
    "status": "completed",
    "conclusion": "success",
    "run_attempt": 1,
}


@pytest.mark.parametrize(
    "changes,review,expected",
    [
        ({}, "approved", "ready"),
        ({}, "rejected", "unavailable"),
        ({}, "wrong_review", "unavailable"),
        ({"status": "in_progress", "conclusion": None}, "pending", "awaiting_approval"),
        ({"status": "in_progress", "conclusion": None}, "", "building"),
        ({"status": "queued", "conclusion": None}, "", "building"),
        ({"conclusion": "failure"}, "", "unavailable"),
        ({"run_attempt": 2}, "", "unavailable"),
        ({"head_repository": {"full_name": "another/SeenemAll"}}, "", None),
    ],
)
def test_discovers_release_status_through_the_repository_app(
    monkeypatch, changes, review, expected
):
    requests = []
    client = httpx.Client

    def respond(request):
        requests.append(request)
        assert request.method == "GET"
        assert request.url.host == "api.github.com"
        assert request.headers["Authorization"] == "Bearer test-installation"
        if request.url.path.endswith("/workflows/release.yml/runs"):
            assert request.url.params == httpx.QueryParams(
                {"branch": "master", "event": "workflow_dispatch", "per_page": 5}
            )
            return httpx.Response(200, json={"workflow_runs": [{**BASE_RUN, **changes}]})
        assert f"/runs/{BASE_RUN['id']}/" in request.url.path
        if request.url.path.endswith("/approvals"):
            return httpx.Response(
                200,
                json=[
                    {
                        "state": "approved" if review == "wrong_review" else review,
                        "user": {
                            "login": "someone-else" if review == "wrong_review" else "natanayalo"
                        },
                        "environments": [{"name": releases.ENVIRONMENT}],
                    }
                ],
            )
        assert request.url.path.endswith("/pending_deployments")
        pending = [{"environment": {"name": releases.ENVIRONMENT}}] if review == "pending" else []
        return httpx.Response(200, json=pending)

    def token(*, repo_spec):
        assert repo_spec == releases.REPOSITORY
        return "test-installation"

    monkeypatch.setattr(releases, "resolve_github_app_installation_token", token)
    monkeypatch.setattr(
        releases.httpx, "Client", lambda **kw: client(**kw, transport=httpx.MockTransport(respond))
    )

    found = releases.fetch_seenemall_releases()
    if expected is None:
        assert found == []
        assert len(requests) == 1
    else:
        assert len(found) == 1
        assert found[0].run_id == str(BASE_RUN["id"])
        assert found[0].commit == BASE_RUN["head_sha"]
        assert found[0].stage == expected


def test_app_is_required_for_release_discovery(monkeypatch):
    monkeypatch.setattr(releases, "resolve_github_app_installation_token", lambda **kw: None)
    with pytest.raises(RuntimeError, match="GitHub App is unavailable"):
        releases.fetch_seenemall_releases()
