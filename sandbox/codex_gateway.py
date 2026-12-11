"""Serve a private Responses endpoint backed by the dedicated ChatGPT login."""

from __future__ import annotations

import json
import logging
import re
import socket
from collections.abc import Callable, Iterable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import chain
from pathlib import Path
from typing import Any

import httpx

from sandbox.codex_lease import authorized_model
from sandbox.codex_login import (
    CodexAccess,
    CodexLoginError,
    read_codex_access,
    validate_codex_login,
)

logger = logging.getLogger(__name__)
_URL = "https://chatgpt.com/backend-api/codex/responses"
_PROFILE = Path("/run/code-agent/codex-login")
_LEASE = Path("/run/code-agent/codex-lease")
_MAX_BODY = 12 * 1024 * 1024
_ACCESS_HEADERS = frozenset({"text/event-stream", "application/json"})


_HEADERLESS_SSE_START = re.compile(rb"event:[ \t]*response\.created\r?\ndata:[ \t]*\{")
_SSE_PROBE_BYTES = 128


def _response_stream(response: httpx.Response) -> tuple[str, Iterable[bytes]] | None:
    content_type = response.headers.get("content-type")
    if content_type is not None:
        media_type = content_type.split(";", 1)[0].strip().lower()
        if media_type in _ACCESS_HEADERS:
            return media_type, response.iter_bytes()
        return None

    # The ChatGPT endpoint sometimes omits the header on a valid Responses stream.
    # Look only for its opening event and preserve all bytes consumed during the probe.
    chunks = response.iter_bytes()
    prefix = bytearray()
    for chunk in chunks:
        remaining = _SSE_PROBE_BYTES - len(prefix)
        prefix.extend(chunk[:remaining])
        if _HEADERLESS_SSE_START.match(prefix):
            return "text/event-stream", chain((bytes(prefix), chunk[remaining:]), chunks)
        if len(prefix) == _SSE_PROBE_BYTES or prefix.count(b"\n") >= 2:
            break
    return None


class CodexGateway(ThreadingHTTPServer):
    """A single private task can access this HTTP listener under a worker lease."""

    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        lease_dir: Path,
        access: Callable[[str | None], CodexAccess],
        upstream: httpx.Client,
    ) -> None:
        super().__init__(address, _Handler)
        self.lease_dir = lease_dir
        self.access = access
        self.upstream = upstream


class _Handler(BaseHTTPRequestHandler):
    server: CodexGateway
    protocol_version = "HTTP/1.0"

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(20)

    def log_message(self, _format: str, *args: Any) -> None:
        # Paths and request headers can contain task-controlled content.
        pass

    def _error(self, status: int, message: str) -> None:
        body = json.dumps({"error": {"message": message}}).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self, model: str) -> dict[str, Any] | None:
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,8}", lengths[0]):
            return None
        length = int(lengths[0])
        if not 0 < length <= _MAX_BODY or self.headers.get("Transfer-Encoding"):
            return None
        try:
            body = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeError):
            return None
        if (
            not isinstance(body, dict)
            or body.get("model") != model
            or body.get("stream") is not True
        ):
            return None
        body["store"] = False
        return body

    def _relay(self, response: httpx.Response, authorization: str) -> None:
        stream = _response_stream(response)
        if stream is None:
            self._error(502, "Unexpected Codex response content type")
            return
        if not authorized_model(self.server.lease_dir, authorization):
            self._error(403, "Codex task lease expired")
            return
        content_type, chunks = stream
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        try:
            for chunk in chunks:
                if not authorized_model(self.server.lease_dir, authorization):
                    return
                self.wfile.write(chunk)
                self.wfile.flush()
        except (httpx.HTTPError, OSError):
            logger.warning("Codex gateway stream interrupted")

    def _forward(self, body: dict[str, Any], authorization: str) -> None:
        rejected = None
        for _ in range(2):
            access = self.server.access(rejected)
            if not authorized_model(self.server.lease_dir, authorization):
                self._error(403, "Codex task lease expired")
                return
            headers = {
                "Authorization": f"Bearer {access.access_token}",
                "ChatGPT-Account-Id": access.account_id,
                "Originator": "codex_cli_rs",
                "Accept": "text/event-stream",
            }
            with self.server.upstream.stream("POST", _URL, json=body, headers=headers) as response:
                if response.status_code == 401:
                    rejected = access.access_token
                    continue
                if response.status_code != 200:
                    status = response.status_code
                    logger.warning("Codex gateway upstream status %d", status)
                    self._error(
                        status if status in {400, 403, 429} else 502,
                        "Codex provider rejected the request",
                    )
                    return
                self._relay(response, authorization)
                return
        self._error(502, "Codex login could not be renewed")

    def do_POST(self) -> None:
        if self.path != "/v1/responses":
            self._error(404, "Unknown Codex gateway route")
            return
        headers = self.headers.get_all("Authorization", [])
        authorization = headers[0] if len(headers) == 1 else ""
        model = authorized_model(self.server.lease_dir, authorization)
        if not model:
            self._error(403, "Codex task lease unavailable")
            return
        try:
            body = self._read_body(model)
            if body is None:
                self._error(400, "Invalid Codex request for this task")
                return
            self._forward(body, authorization)
        except (CodexLoginError, httpx.HTTPError):
            logger.warning("Codex gateway could not authenticate an upstream request")
            self._error(502, "Codex login or provider unavailable")
        except OSError:
            logger.warning("Codex gateway client disconnected")


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    # Started before outbound bridge attachment. The hostname resolves to the
    # original task network address so the listener stays off the outbound bridge.
    host = socket.gethostbyname(socket.gethostname())
    if not _LEASE.is_dir() or not host or host.startswith("127."):
        raise RuntimeError("Missing private Codex gateway network or lease")
    validate_codex_login(_PROFILE)
    with httpx.Client(
        follow_redirects=False, trust_env=False, timeout=httpx.Timeout(30, read=90)
    ) as upstream:
        with CodexGateway(
            (host, 8080),
            _LEASE,
            lambda rejected: read_codex_access(_PROFILE, rejected_access=rejected),
            upstream,
        ) as gateway:
            gateway.serve_forever()


if __name__ == "__main__":
    main()
