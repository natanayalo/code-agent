"""Exercise approval verification and safe queue processing without Docker or GitHub."""

import json
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from scripts import run_seenemall_release_queue as runner

COMMIT = "d" * 40
RUN_ID = "49934409222"
RUN = {
    "id": int(RUN_ID),
    "repository": {"full_name": runner.REPO},
    "head_repository": {"full_name": runner.REPO},
    "head_sha": COMMIT,
    "event": "workflow_dispatch",
    "head_branch": "master",
    "conclusion": "success",
    "run_attempt": 1,
    "path": ".github/workflows/release.yml@refs/heads/master",
}
APPROVALS = [
    {
        "state": "approved",
        "user": {"login": "natanayalo"},
        "environments": [{"name": "seenemall-production"}],
    }
]
IMAGES = {
    service: f"ghcr.io/natanayalo/seenemall-{service}@sha256:{'a' * 64}"
    for service in runner.LIVE_SERVICES
}
NEW_IMAGES = {key: value.replace("a" * 64, "b" * 64) for key, value in IMAGES.items()}


@pytest.fixture
def github(monkeypatch):
    def gh(executable, *args):
        if args[0] == "run":
            assert args == (
                "run",
                "download",
                RUN_ID,
                "--repo",
                runner.REPO,
                "--name",
                state.get("artifact", "seenemall-approved-release"),
                "--dir",
                args[-1],
            )
            (Path(args[-1]) / "seenemall-release.json").write_text(json.dumps(state["manifest"]))
            return ""
        return json.dumps(state["approvals"] if args[-1].endswith("/approvals") else state["run"])

    state = {"run": RUN.copy(), "approvals": APPROVALS, "manifest": {"commit": COMMIT, **IMAGES}}
    monkeypatch.setattr(runner, "command", gh)
    return state


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", 1),
        ("repository", {"full_name": "other/repo"}),
        ("head_repository", {}),
        ("event", "pull_request"),
        ("head_branch", "fork"),
        ("conclusion", "failure"),
        ("run_attempt", 2),
        ("path", ".github/workflows/ci.yml"),
        ("head_sha", "d" * 39),
    ],
)
def test_rejects_wrong_release_run(github, tmp_path, field, value):
    github["run"][field] = value
    with pytest.raises(runner.RejectedRelease, match="successful first attempt"):
        runner.approved_images("gh", RUN_ID, tmp_path)


@pytest.mark.parametrize(
    "approvals",
    [
        [],
        [{"state": "approved", "user": {"login": "other"}, "environments": []}],
        [
            {
                "state": "approved",
                "user": {"login": "natanayalo"},
                "environments": [{"name": "preview"}],
            }
        ],
    ],
)
def test_rejects_missing_exact_environment_approval(github, tmp_path, approvals):
    github["approvals"] = approvals
    with pytest.raises(runner.RejectedRelease, match="Missing natanayalo approval"):
        runner.approved_images("gh", RUN_ID, tmp_path)


@pytest.mark.parametrize(
    "change",
    [{"commit": "1" * 40}, {"api": "arbitrary:latest"}, {"frontend": IMAGES["api"]}],
)
def test_rejects_manifest_with_unapproved_commit_or_image(github, tmp_path, change):
    github["manifest"].update(change)
    with pytest.raises(runner.RejectedRelease):
        runner.approved_images("gh", RUN_ID, tmp_path)


def test_reads_approved_image_digests(github, tmp_path):
    assert runner.approved_images("gh", RUN_ID, tmp_path) == IMAGES


def test_dashboard_release_requires_matching_commit_and_app_actor(github, tmp_path):
    github["run"].update(event="push", actor={"login": runner.MERGE_BOT})
    github["artifact"] = "seenemall-dashboard-release"
    github["approvals"] = None
    with pytest.raises(runner.RejectedRelease):
        runner.approved_images("gh", RUN_ID, tmp_path)
    with pytest.raises(runner.RejectedRelease, match="requested merge"):
        runner.approved_images("gh", RUN_ID, tmp_path, dashboard_commit="e" * 40)
    assert runner.approved_images("gh", RUN_ID, tmp_path, dashboard_commit=COMMIT) == IMAGES
    github["run"]["actor"] = {"login": "other"}
    with pytest.raises(runner.RejectedRelease, match="requested merge"):
        runner.approved_images("gh", RUN_ID, tmp_path, dashboard_commit=COMMIT)


@pytest.fixture
def site(tmp_path, monkeypatch):
    directory = tmp_path / "site"
    directory.mkdir()
    queue = tmp_path / "queue"
    queue.mkdir()
    (queue / RUN_ID).mkdir()
    site = runner.Site(directory, "docker", "gh", int(RUN_ID))
    for method in ("engine", "verify_schema", "rollout", "smoke", "configured_images"):
        monkeypatch.setattr(runner.Site, method, Mock(name=method))
    site.configured_images.return_value = IMAGES
    return site, queue


def test_poll_records_idempotent_current_release_and_never_replays(site, monkeypatch):
    target, queue = site
    approved = Mock(return_value=IMAGES)
    monkeypatch.setattr(runner, "approved_images", approved)
    runner.poll(target, queue)
    runner.poll(target, queue)
    assert (queue / f"{RUN_ID}.already_current").exists()
    assert target.active_run() == int(RUN_ID)
    target.rollout.assert_not_called()
    target.engine.assert_not_called()
    target.smoke.assert_called_once_with(IMAGES)
    approved.assert_called_once()


def test_poll_activates_only_after_schema_validation_and_healthy_rollout(site, monkeypatch):
    target, queue = site
    monkeypatch.setattr(runner, "approved_images", Mock(return_value=NEW_IMAGES))
    runner.poll(target, queue)
    assert (queue / f"{RUN_ID}.deployed").exists()
    assert json.loads(target.active.read_text())["services"] == {
        service: {"image": image} for service, image in NEW_IMAGES.items()
    }
    assert not target.candidate.exists()
    target.verify_schema.assert_called_once_with(NEW_IMAGES["api"])
    target.rollout.assert_called_once_with(target.candidate, NEW_IMAGES)
    assert target.engine.call_args_list == [
        call("pull", image, timeout=1800) for image in NEW_IMAGES.values()
    ]


def test_dashboard_request_waits_for_exact_commit_then_uses_existing_rollout(site, monkeypatch):
    target, queue = site
    head = "a" * 40
    intent = queue / f"pr-54-{head}"
    intent.mkdir()
    (queue / RUN_ID).rmdir()
    run = dict(RUN, status="in_progress")

    def github(executable, *args):
        path = args[-1]
        if path.endswith("/pulls/54"):
            return json.dumps(
                {
                    "head": {"sha": head},
                    "base": {"ref": "master"},
                    "merged": True,
                    "merge_commit_sha": COMMIT,
                    "merged_by": {"login": runner.MERGE_BOT},
                }
            )
        assert f"head_sha={COMMIT}" in path
        return json.dumps({"workflow_runs": [dict(run, head_sha="e" * 40), run]})

    monkeypatch.setattr(runner, "command", github)
    images = Mock(return_value=NEW_IMAGES)
    monkeypatch.setattr(runner, "approved_images", images)
    runner.poll(target, queue)
    assert json.loads((intent / "status.json").read_bytes())["state"] == "testing"
    assert not (queue / RUN_ID).exists()
    target.rollout.assert_not_called()
    run["status"] = "completed"
    runner.poll(target, queue)
    runner.poll(target, queue)
    images.assert_called_once_with("gh", RUN_ID, target.directory, dashboard_commit=COMMIT)
    assert (queue / f"{RUN_ID}.deployed").is_file()
    assert json.loads((intent / "status.json").read_bytes())["run_id"] == RUN_ID


def test_dashboard_run_without_the_original_request_cannot_deploy(site):
    target, queue = site
    runner.write_json(
        queue / RUN_ID / "dashboard.json", {"commit": COMMIT, "request": f"pr-54-{'a' * 40}"}
    )
    runner.poll(target, queue)
    assert (queue / f"{RUN_ID}.rejected").is_file()
    target.rollout.assert_not_called()


def test_failed_rollout_restores_the_original_images(site, monkeypatch):
    target, queue = site
    monkeypatch.setattr(runner, "approved_images", Mock(return_value=NEW_IMAGES))
    target.rollout.side_effect = [RuntimeError("failed candidate"), None]
    runner.poll(target, queue)
    assert target.rollout.call_args_list == [call(target.candidate, NEW_IMAGES), call(None, IMAGES)]
    assert (queue / f"{RUN_ID}.rolled_back").exists()
    assert not target.candidate.exists()
    assert not target.active.exists()


def test_rollback_failure_keeps_journal_and_recovers_before_new_requests(site, monkeypatch):
    target, queue = site
    runner.write_overlay(target.candidate, RUN_ID, NEW_IMAGES)
    following = str(int(RUN_ID) + 1)
    (queue / following).mkdir()
    approved = Mock(return_value=IMAGES)
    monkeypatch.setattr(runner, "approved_images", approved)
    target.rollout.side_effect = [RuntimeError("failed rollback"), None]
    with pytest.raises(RuntimeError, match="rollback must succeed"):
        runner.poll(target, queue)
    assert target.candidate.exists()
    assert (queue / f"{RUN_ID}.rollback_failed").exists()
    approved.assert_not_called()
    runner.poll(target, queue)
    assert not target.candidate.exists()
    assert (queue / f"{RUN_ID}.rolled_back").exists()
    assert (queue / f"{following}.already_current").exists()
    approved.assert_called_once_with(target.gh, following, target.directory)


def test_rejects_old_run_before_github_or_docker(site, monkeypatch):
    target, queue = site
    runner.write_overlay(target.active, str(int(RUN_ID) + 1), IMAGES)
    approved = Mock()
    monkeypatch.setattr(runner, "approved_images", approved)
    runner.poll(target, queue)
    assert (queue / f"{RUN_ID}.rejected").exists()
    target.engine.assert_not_called()
    approved.assert_not_called()


def test_requires_migration_before_rollout(site, monkeypatch):
    target, queue = site
    monkeypatch.setattr(runner, "approved_images", Mock(return_value=NEW_IMAGES))
    target.verify_schema.side_effect = runner.RejectedRelease("candidate needs a migration")
    runner.poll(target, queue)
    assert (queue / f"{RUN_ID}.rejected").exists()
    assert not target.candidate.exists()
    target.rollout.assert_not_called()


def test_unavailable_github_marks_request_failed_without_docker(site, monkeypatch):
    target, queue = site
    monkeypatch.setattr(runner, "approved_images", Mock(side_effect=RuntimeError("gh failed")))
    runner.poll(target, queue)
    assert (queue / f"{RUN_ID}.failed").exists()
    target.engine.assert_not_called()


def test_schema_heads_must_match_database(monkeypatch, tmp_path):
    target = runner.Site(tmp_path, "docker", "gh", 1)
    engine = Mock(return_value="first (head)\nsecond (head)")
    database = Mock(return_value="first\nsecond")
    monkeypatch.setattr(runner.Site, "engine", engine)
    monkeypatch.setattr(runner.Site, "compose", database)
    target.verify_schema(IMAGES["api"])
    assert engine.call_args.args[:4] == ("run", "--rm", "--network", "none")
    assert engine.call_args.args[-2:] == (IMAGES["api"], "heads")
    database.return_value = "first"
    with pytest.raises(runner.RejectedRelease, match="separately managed database migration"):
        target.verify_schema(IMAGES["api"])
