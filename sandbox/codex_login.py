"""Refresh a dedicated, trusted Codex login without exporting its credentials."""

from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from typing import Any

logger = logging.getLogger(__name__)
MIN_VALIDITY_SECONDS = 30 * 60


class CodexLoginError(RuntimeError):
    """The dedicated Codex login could not be used or refreshed."""


@dataclass(frozen=True)
class _Login:
    access_token: str = field(repr=False)
    expires_at: int
    account_id: str | None = field(default=None, repr=False)


def _read_login(home: Path) -> _Login:
    path = home / "auth.json"
    try:
        if path.is_symlink():
            raise ValueError
        auth = json.loads(path.read_text(encoding="utf-8"))
        if auth["auth_mode"] != "chatgpt" or not auth["tokens"]["refresh_token"]:
            raise ValueError
        token = auth["tokens"]["access_token"]
        _, payload, _ = token.split(".")
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        expiry = claims["exp"]
        if not isinstance(expiry, int) or isinstance(expiry, bool) or expiry <= 0:
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise CodexLoginError("The dedicated Codex home needs a managed ChatGPT sign-in.") from None
    account = auth["tokens"].get("account_id")
    return _Login(token, expiry, account if isinstance(account, str) else None)


@contextmanager
def _lock_home(home: Path) -> Iterator[None]:
    """Serialize this owner's refresh calls, including calls in other processes."""
    with (home / ".code-agent-refresh.lock").open("a+b") as lock:
        deadline = time.monotonic() + 75
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise CodexLoginError(
                        "Timed out waiting for the dedicated Codex login."
                    ) from None
                time.sleep(0.1)
        yield


class _RefreshSession:
    """Talk to the official Codex app server over its private stdio transport."""

    def __init__(self, process: subprocess.Popen[str]) -> None:
        assert process.stdin is not None and process.stdout is not None
        self.stdin = process.stdin
        self.stdout = process.stdout
        self.messages: Queue[dict[str, Any] | None] = Queue()
        Thread(target=self._read_messages, daemon=True).start()

    def _read_messages(self) -> None:
        for line in self.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and ("result" in message or "error" in message):
                self.messages.put(message)
        self.messages.put(None)

    def send(self, message: dict[str, Any]) -> None:
        self.stdin.write(json.dumps(message) + "\n")
        self.stdin.flush()

    def result(self, request_id: int, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                message = self.messages.get(timeout=max(0, deadline - time.monotonic()))
            except Empty:
                break
            if message is None:
                break
            if message.get("id") == request_id:
                result = message.get("result")
                if isinstance(result, dict):
                    return result
                raise CodexLoginError("Codex rejected the managed login refresh.")
        raise CodexLoginError("The Codex app server did not confirm the managed login refresh.")


def _refresh_with_codex(home: Path, codex: str) -> None:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(("CODEX_", "OPENAI_", "CHATGPT_"))
    }
    env["CODEX_HOME"] = str(home)
    with subprocess.Popen(
        [codex, "-c", 'cli_auth_credentials_store="file"', "app-server"],
        cwd=home,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        encoding="utf-8",
    ) as process:
        try:
            client = _RefreshSession(process)
            client.send(
                {
                    "id": 1,
                    "method": "initialize",
                    "params": {"clientInfo": {"name": "code-agent-managed-codex", "version": "1"}},
                }
            )
            client.result(1, timeout=15)
            client.send({"method": "initialized"})
            client.send({"id": 2, "method": "account/read", "params": {"refreshToken": True}})
            account = client.result(2, timeout=60).get("account")
            if not isinstance(account, dict) or account.get("type") != "chatgpt":
                raise CodexLoginError("Codex did not return a managed ChatGPT login.")
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


def _current_login(
    home: Path,
    *,
    codex: str = "codex",
    minimum_validity: int = MIN_VALIDITY_SECONDS,
    force: bool = False,
    rejected_access: str | None = None,
) -> tuple[_Login, bool]:
    if not home.is_absolute() or not home.is_dir() or home.is_symlink() or minimum_validity < 0:
        raise CodexLoginError(
            "Set an absolute, dedicated Codex login directory and valid lifetime."
        )
    try:
        with _lock_home(home):
            previous = _read_login(home)
            if (
                not force
                and previous.access_token != rejected_access
                and previous.expires_at - time.time() > minimum_validity
            ):
                return previous, False
            _refresh_with_codex(home, codex)
            current = _read_login(home)
            if (
                current.access_token == previous.access_token
                or current.expires_at - time.time() <= minimum_validity
            ):
                raise CodexLoginError("Codex did not persist fresh access in the dedicated login.")
    except (OSError, subprocess.SubprocessError):
        raise CodexLoginError(
            "Could not run the managed Codex login refresh in its dedicated home."
        ) from None
    return current, True


def ensure_codex_login(
    home: Path,
    *,
    codex: str = "codex",
    minimum_validity: int = MIN_VALIDITY_SECONDS,
    force: bool = False,
) -> bool:
    """Refresh a dedicated login when needed and report whether it was refreshed."""
    return _current_login(home, codex=codex, minimum_validity=minimum_validity, force=force)[1]


@dataclass(frozen=True)
class CodexAccess:
    """Provider credentials for the trusted gateway and never the task sandbox."""

    access_token: str = field(repr=False)
    account_id: str = field(repr=False)


def validate_codex_login(home: Path) -> None:
    """Check the mounted login before the gateway listens, without refreshing it."""
    if not _read_login(home).account_id:
        raise CodexLoginError("The dedicated Codex login has no ChatGPT account identifier.")


def read_codex_access(home: Path, *, rejected_access: str | None = None) -> CodexAccess:
    login, _ = _current_login(home, rejected_access=rejected_access)
    if not login.account_id:
        raise CodexLoginError("The dedicated Codex login has no ChatGPT account identifier.")
    return CodexAccess(login.access_token, login.account_id)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--auth-dir", type=Path, required=True, help="Dedicated ChatGPT login directory"
    )
    parser.add_argument("--codex-binary", default="codex")
    parser.add_argument(
        "--force", action="store_true", help="Verify refresh even when the login is fresh"
    )
    options = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        refreshed = ensure_codex_login(
            options.auth_dir, codex=options.codex_binary, force=options.force
        )
    except CodexLoginError as error:
        logger.error("%s", error)
        return 1
    logger.info("Dedicated Codex login %s.", "refreshed" if refreshed else "is fresh")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
