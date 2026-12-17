#!/usr/bin/env python3
"""Poll the SeenemAll run-ID inbox once from the Windows Docker Desktop host."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

if os.name == "nt":
    import msvcrt

LOG = logging.getLogger(__name__)
REPO = "natanayalo/SeenemAll"
PROJECT = "seenemall-local-release"
RUN_ID = re.compile(r"[1-9][0-9]{0,17}")
SHA = re.compile(r"[a-f0-9]{40}")
MERGE_REQUEST = re.compile(r"pr-([1-9][0-9]{0,11})-([a-f0-9]{40})")
MERGE_BOT = "seenemall-code-agent[bot]"
LIVE_SERVICES = ("api", "frontend")
RESULTS = ("deployed", "already_current", "rejected", "failed", "rolled_back", "rollback_failed")


class RejectedRelease(ValueError):
    """The run does not qualify to change this site."""


def command(executable: str, *args: str, timeout: int = 60) -> str:
    """Run a bounded native command without logging secrets or tool output."""
    try:
        result = subprocess.run(
            [executable, *args],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        # A CLI failure must never expose Compose interpolation or credentials.
        raise RuntimeError(f"{Path(executable).stem} {' '.join(args[:2])} failed") from None
    return result.stdout.strip()


def image_ref(service: str, value: object) -> str:
    pattern = rf"ghcr\.io/natanayalo/seenemall-{service}@sha256:[a-f0-9]{{64}}"
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise RejectedRelease(f"Invalid {service} image digest")
    return value


def approved_images(
    gh: str, run_id: str, site: Path, *, dashboard_commit: str | None = None
) -> dict[str, str]:
    endpoint = f"repos/{REPO}/actions/runs/{run_id}"
    run = json.loads(command(gh, "api", endpoint))
    commit = run.get("head_sha", "")
    if (
        run.get("id") != int(run_id)
        or run.get("repository", {}).get("full_name") != REPO
        or run.get("head_repository", {}).get("full_name") != REPO
        or run.get("event") != ("push" if dashboard_commit else "workflow_dispatch")
        or run.get("head_branch") != "master"
        or run.get("conclusion") != "success"
        or run.get("run_attempt") != 1
        or run.get("path", "").split("@", 1)[0] != ".github/workflows/release.yml"
        or not SHA.fullmatch(commit)
    ):
        raise RejectedRelease(
            "Run must be a successful first attempt of SeenemAll Release on master"
        )
    artifact = "seenemall-approved-release"
    if dashboard_commit:
        if commit != dashboard_commit or (run.get("actor") or {}).get("login") != MERGE_BOT:
            raise RejectedRelease("The dashboard release does not match the requested merge")
        artifact = "seenemall-dashboard-release"
    else:
        verify_environment_approval(gh, endpoint)
    with tempfile.TemporaryDirectory(prefix="release-manifest-", dir=site) as directory:
        command(
            gh,
            "run",
            "download",
            run_id,
            "--repo",
            REPO,
            "--name",
            artifact,
            "--dir",
            directory,
        )
        manifest = json.loads((Path(directory) / "seenemall-release.json").read_text("utf-8"))
    if manifest.get("commit") != commit:
        raise RejectedRelease("Approved image manifest belongs to a different commit")
    LOG.info("Verified SeenemAll run %s at %s", run_id, commit)
    return {service: image_ref(service, manifest.get(service)) for service in LIVE_SERVICES}


def verify_environment_approval(gh: str, endpoint: str) -> None:
    approvals = json.loads(command(gh, "api", f"{endpoint}/approvals"))
    if not any(
        record["state"] == "approved"
        and record["user"]["login"] == "natanayalo"
        and any(env["name"] == "seenemall-production" for env in record["environments"])
        for record in approvals
    ):
        raise RejectedRelease("Missing natanayalo approval for seenemall-production")


def write_json(path: Path, data: dict[str, object]) -> None:
    staged = path.with_suffix(".tmp")
    try:
        with staged.open("w", encoding="utf-8") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def write_overlay(path: Path, run_id: str, images: dict[str, str]) -> None:
    write_json(
        path,
        {
            "x-seenemall-release-run": run_id,
            "services": {service: {"image": image} for service, image in images.items()},
        },
    )


@dataclass(frozen=True)
class Site:
    directory: Path
    docker: str
    gh: str
    minimum_run: int

    @property
    def active(self) -> Path:
        return self.directory / "release-images.json"

    @property
    def candidate(self) -> Path:
        return self.directory / "release-candidate.json"

    def active_run(self) -> int:
        if self.active.is_file():
            active = json.loads(self.active.read_text("utf-8"))["x-seenemall-release-run"]
            return max(self.minimum_run, int(active))
        return self.minimum_run

    def engine(self, *args: str, timeout: int = 60) -> str:
        return command(self.docker, "--context", "desktop-linux", *args, timeout=timeout)

    def compose(self, *args: str, overlay: Path | None = None, timeout: int = 60) -> str:
        flags = [
            "compose",
            "--project-name",
            PROJECT,
            "--project-directory",
            str(self.directory),
            "--env-file",
            str(self.directory / ".env"),
            "-f",
            str(self.directory / "compose.yml"),
        ]
        if overlay is not None:
            flags.extend(["-f", str(overlay)])
        return self.engine(*flags, *args, timeout=timeout)

    def configured_images(self, overlay: Path | None) -> dict[str, str]:
        refs = self.compose("config", "--images", *LIVE_SERVICES, overlay=overlay).splitlines()
        return {
            service: image_ref(
                service,
                next(
                    (
                        ref
                        for ref in refs
                        if ref.startswith(f"ghcr.io/natanayalo/seenemall-{service}@")
                    ),
                    None,
                ),
            )
            for service in LIVE_SERVICES
        }

    def smoke(self, images: dict[str, str]) -> None:
        for service, image in images.items():
            container = self.compose("ps", "-q", service)
            if (
                not container
                or self.engine(
                    "inspect",
                    "--format",
                    "{{.Config.Image}} {{.State.Health.Status}}",
                    container,
                )
                != f"{image} healthy"
            ):
                raise RuntimeError(f"SeenemAll {service} is not healthy at the expected digest")
        opener = build_opener(ProxyHandler({}))
        with opener.open("http://127.0.0.1:13000/", timeout=10) as response:
            if response.status != 200 or b"Seen'emAll" not in response.read(8192):
                raise RuntimeError("SeenemAll homepage smoke check failed")
        recommend = "http://127.0.0.1:13000/recommend?user_id=release-smoke&limit=1"
        with opener.open(recommend, timeout=15) as response:
            if not isinstance(json.load(response).get("items"), list):
                raise RuntimeError("SeenemAll recommendation proxy smoke check failed")

    def verify_schema(self, candidate_api: str) -> None:
        database_heads = self.compose(
            "exec",
            "-T",
            "db",
            "psql",
            "-U",
            "seenemall",
            "-d",
            "seenemall",
            "-Atc",
            "select version_num from alembic_version order by version_num",
        ).splitlines()
        image_heads = self.engine(
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt=no-new-privileges",
            "--memory",
            "128m",
            "--pids-limit",
            "64",
            "--user",
            "65534:65534",
            "--entrypoint",
            "/opt/venv/bin/alembic",
            candidate_api,
            "heads",
        )
        heads = re.findall(r"(?m)^(\S+) \(head\)$", image_heads)
        if not heads or sorted(heads) != database_heads:
            raise RejectedRelease("Candidate needs a separately managed database migration")

    def rollout(self, overlay: Path | None, images: dict[str, str]) -> None:
        self.compose(
            "up",
            "--detach",
            "--no-deps",
            "--no-build",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "180",
            *LIVE_SERVICES,
            overlay=overlay,
            timeout=240,
        )
        self.smoke(images)


def deploy(site: Site, run_id: str, *, dashboard_commit: str | None = None) -> str:
    if int(run_id) < site.active_run():
        raise RejectedRelease("An equal or newer run is required by the local release baseline")
    images = (
        approved_images(site.gh, run_id, site.directory, dashboard_commit=dashboard_commit)
        if dashboard_commit
        else approved_images(site.gh, run_id, site.directory)
    )
    active = site.active if site.active.is_file() else None
    current = site.configured_images(active)
    site.smoke(current)
    if images == current:
        write_overlay(site.active, run_id, images)
        return "already_current"
    for image in images.values():
        site.engine("pull", image, timeout=1800)
    site.verify_schema(images["api"])
    write_overlay(site.candidate, run_id, images)
    site.rollout(site.candidate, images)
    site.candidate.replace(site.active)
    return "deployed"


def mark(request: Path, result: str) -> None:
    try:
        with request.with_suffix(f".{result}").open("xb"):
            pass
    except FileExistsError:
        pass
    LOG.info("SeenemAll run %s: %s", request.name, result)


def recover(site: Site, queue: Path) -> None:
    """Restore the active overlay if a rollout failed or the host exited mid-rollout."""
    run_id = json.loads(site.candidate.read_text("utf-8"))["x-seenemall-release-run"]
    active = site.active if site.active.is_file() else None
    request = queue / run_id
    try:
        site.rollout(active, site.configured_images(active))
    except (OSError, RuntimeError, ValueError) as exc:
        mark(request, "rollback_failed")
        raise RuntimeError("SeenemAll rollback must succeed before processing another run") from exc
    mark(request, "rolled_back")
    site.candidate.unlink()


def safe_directory(path: Path) -> bool:
    attributes = getattr(path.lstat(), "st_file_attributes", 0)
    return (
        not (attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        and not path.is_symlink()
        and path.is_dir()
    )


def dashboard_merge_commit(site: Site, number: str, expected_head: str) -> str | None:
    pull = json.loads(command(site.gh, "api", f"repos/{REPO}/pulls/{number}"))
    if (
        pull.get("head", {}).get("sha") != expected_head
        or pull.get("base", {}).get("ref") != "master"
    ):
        raise RejectedRelease("The pull request no longer matches the reviewed revision")
    if not pull.get("merged"):
        if pull.get("state") == "closed":
            raise RejectedRelease("The pull request was closed without merging")
        return None
    commit = pull.get("merge_commit_sha") or ""
    if (pull.get("merged_by") or {}).get("login") != MERGE_BOT or not SHA.fullmatch(commit):
        raise RejectedRelease("The SeenemAll App did not merge the requested PR")
    return commit


def find_dashboard_run(site: Site, commit: str) -> dict[str, object] | None:
    endpoint = f"repos/{REPO}/actions/workflows/release.yml/runs"
    response = json.loads(
        command(
            site.gh, "api", f"{endpoint}?event=push&branch=master&head_sha={commit}&per_page=10"
        )
    )
    return next((run for run in response["workflow_runs"] if run.get("head_sha") == commit), None)


def advance_merge_request(site: Site, queue: Path, request: Path, match: re.Match[str]) -> None:
    status_file = request / "status.json"
    status = json.loads(status_file.read_text("utf-8")) if status_file.is_file() else {}
    if status.get("run_id") or status.get("state") in {"failed", "rejected"}:
        return
    commit = dashboard_merge_commit(site, *match.groups())
    if not commit:
        return
    run = find_dashboard_run(site, commit)
    if not run or run.get("status") != "completed":
        if status.get("commit") != commit:
            write_json(status_file, {"state": "testing", "commit": commit})
        return
    run_id = str(run.get("id"))
    if not RUN_ID.fullmatch(run_id):
        raise RejectedRelease("Invalid dashboard release run ID")
    if run.get("conclusion") != "success":
        write_json(status_file, {"state": "failed", "commit": commit, "run_id": run_id})
        return
    release = queue / run_id
    release.mkdir(exist_ok=True)
    if not safe_directory(release):
        raise RejectedRelease("Invalid dashboard release inbox entry")
    write_json(release / "dashboard.json", {"commit": commit, "request": request.name})
    write_json(status_file, {"state": "deploying", "commit": commit, "run_id": run_id})


def poll_merge_requests(site: Site, queue: Path) -> None:
    for request in queue.glob("pr-*-*"):
        match = MERGE_REQUEST.fullmatch(request.name)
        if match is None or not safe_directory(request):
            continue
        try:
            advance_merge_request(site, queue, request, match)
        except RejectedRelease as exc:
            LOG.warning("Rejected SeenemAll request %s: %s", request.name, exc)
            write_json(request / "status.json", {"state": "rejected"})
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            LOG.warning("Could not check SeenemAll request %s; will retry", request.name)


def read_dashboard_commit(queue: Path, request: Path) -> str | None:
    authorization = request / "dashboard.json"
    if not authorization.is_file():
        return None
    if authorization.is_symlink():
        raise RejectedRelease("Invalid dashboard release authorization")
    record = json.loads(authorization.read_text("utf-8"))
    commit = record.get("commit", "")
    name = record.get("request", "")
    if not SHA.fullmatch(commit) or not MERGE_REQUEST.fullmatch(name):
        raise RejectedRelease("Invalid dashboard release authorization")
    intent = queue / name
    if not intent.exists() or not safe_directory(intent):
        raise RejectedRelease("Missing dashboard merge request")
    status = json.loads((intent / "status.json").read_text("utf-8"))
    if status.get("commit") != commit or status.get("run_id") != request.name:
        raise RejectedRelease("The release does not match its dashboard request")
    return commit


def poll(site: Site, queue: Path) -> None:
    if site.candidate.is_file():
        recover(site, queue)
    poll_merge_requests(site, queue)
    (queue / ".dashboard-deploy-v1").touch()
    requests = (entry for entry in queue.iterdir() if RUN_ID.fullmatch(entry.name))
    for request in sorted(requests, key=lambda entry: int(entry.name)):
        if not safe_directory(request):
            continue
        if any(request.with_suffix(f".{result}").exists() for result in RESULTS):
            continue
        try:
            dashboard_commit = read_dashboard_commit(queue, request)
            result = deploy(site, request.name, dashboard_commit=dashboard_commit)
        except RejectedRelease as exc:
            LOG.warning("Rejected SeenemAll run %s: %s", request.name, exc)
            mark(request, "rejected")
        except (OSError, RuntimeError, ValueError) as exc:
            LOG.error("SeenemAll run %s failed: %s", request.name, exc)
            if site.candidate.is_file():
                recover(site, queue)
            else:
                mark(request, "failed")
        else:
            mark(request, result)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site-dir", required=True, type=Path)
    parser.add_argument("--queue-dir", required=True, type=Path)
    parser.add_argument("--minimum-run", required=True, type=int)
    parser.add_argument("--docker", default=shutil.which("docker.exe"))
    parser.add_argument("--gh", default=shutil.which("gh.exe"))
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Run from the Windows Docker Desktop host")
    site = Site(args.site_dir.resolve(strict=True), args.docker, args.gh, args.minimum_run)
    queue = args.queue_dir.resolve(strict=True)
    if site.directory.is_relative_to(queue) or queue.is_relative_to(site.directory):
        parser.error("The inbox and site must be separate directory trees")
    if not args.docker or not args.gh or not RUN_ID.fullmatch(str(args.minimum_run)):
        parser.error("Set both native tools and a positive minimum GitHub run ID")
    os.environ["GH_HOST"] = "github.com"
    os.environ["GH_PROMPT_DISABLED"] = "1"
    logging.basicConfig(
        filename=site.directory / "release-runner.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        encoding="utf-8",
    )
    with (site.directory / "release-runner.lock").open("a+b") as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return
        try:
            poll(site, queue)
        except (OSError, RuntimeError, ValueError):
            LOG.error("SeenemAll runner stopped before completing the queue; check site health")
            raise SystemExit(1) from None


if __name__ == "__main__":
    main()
