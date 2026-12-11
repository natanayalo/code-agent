from __future__ import annotations

import json
import tomllib
from collections.abc import Iterator
from pathlib import Path
from threading import Thread

import httpx
import pytest

from sandbox import codex_lease
from sandbox.codex_gateway import CodexGateway
from sandbox.codex_lease import LEASE_SECONDS, CodexTaskLease, authorized_model
from sandbox.codex_login import CodexAccess


@pytest.fixture
def lease(tmp_path: Path) -> Iterator[CodexTaskLease]:
    workspace = tmp_path / "task"
    workspace.mkdir()
    task = CodexTaskLease(workspace, "pilot-model")
    task.renew()
    try:
        yield task
    finally:
        task.close()


def test_lease_renewal_expiry_and_revocation(lease, monkeypatch):
    deadline = lease._deadline
    monkeypatch.setattr(codex_lease.time, "monotonic", lambda: deadline - LEASE_SECONDS / 2 - 1)
    lease.renew()
    assert lease._deadline == deadline

    monkeypatch.setattr(codex_lease.time, "monotonic", lambda: deadline - 1)
    lease.renew()
    renewed_until = lease._deadline
    assert renewed_until > deadline

    authorization = f"Bearer {lease.token}"
    monkeypatch.setattr(codex_lease.time, "monotonic", lambda: deadline + 1)
    assert authorized_model(lease.directory, authorization) == "pilot-model"

    monkeypatch.setattr(codex_lease.time, "monotonic", lambda: renewed_until)
    assert authorized_model(lease.directory, authorization) is None
    with pytest.raises(RuntimeError, match="expired"):
        lease.renew()
    lease.close()
    assert not lease.directory.exists()


def test_task_configuration_contains_only_task_lease(lease, tmp_path):
    home = tmp_path / "task" / "agent-home"
    config = lease.stage_config(home)
    assert config.is_relative_to(home)
    assert not lease.directory.is_relative_to(tmp_path / "task")
    provider = tomllib.loads(config.read_text())["model_providers"]["code_agent_lease"]
    assert provider["experimental_bearer_token"] == lease.token
    assert provider["supports_websockets"] is False
    assert not (home / ".codex/auth.json").exists()


class _Chunks(httpx.SyncByteStream):
    def __init__(self, chunks: tuple[bytes, ...]) -> None:
        self.chunks = chunks

    def __iter__(self) -> Iterator[bytes]:
        yield from self.chunks


@pytest.fixture
def gateway(lease):
    access_calls = []
    upstream_calls = []
    state = {
        "statuses": [200],
        "media_type": "text/event-stream",
        "chunks": (b"data: success\n\n",),
    }

    def access(rejected: str | None) -> CodexAccess:
        access_calls.append(rejected)
        return CodexAccess("fresh-upstream" if rejected else "initial-upstream", "account-example")

    def upstream(request: httpx.Request) -> httpx.Response:
        upstream_calls.append(request)
        headers = {"x-private": "not-forwarded"}
        if state["media_type"] is not None:
            headers["content-type"] = state["media_type"]
        return httpx.Response(
            state["statuses"].pop(0), headers=headers, stream=_Chunks(state["chunks"])
        )

    with httpx.Client(transport=httpx.MockTransport(upstream)) as client:
        with CodexGateway(("127.0.0.1", 0), lease.directory, access, client) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with httpx.Client(
                    base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False
                ) as caller:
                    yield caller, state, access_calls, upstream_calls
            finally:
                server.shutdown()
                thread.join(timeout=2)


def test_gateway_handles_one_refresh_and_streams_upstream(lease, gateway):
    caller, state, access_calls, upstream_calls = gateway
    state["statuses"] = [401, 200]
    reply = caller.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {lease.token}", "ChatGPT-Account-Id": "wrong"},
        json={"model": "pilot-model", "stream": True, "store": True, "input": "synthetic"},
    )
    assert reply.status_code == 200
    assert reply.text == "data: success\n\n"
    assert "x-private" not in reply.headers
    assert access_calls == [None, "initial-upstream"]
    assert [request.headers["authorization"] for request in upstream_calls] == [
        "Bearer initial-upstream",
        "Bearer fresh-upstream",
    ]
    assert all(
        request.headers["chatgpt-account-id"] == "account-example" for request in upstream_calls
    )
    assert all(
        str(request.url) == "https://chatgpt.com/backend-api/codex/responses"
        for request in upstream_calls
    )
    assert all(json.loads(request.content)["store"] is False for request in upstream_calls)


def test_gateway_rejects_wrong_route_model_and_revoked_lease(lease, gateway):
    caller, _, access_calls, upstream_calls = gateway
    headers = {"Authorization": f"Bearer {lease.token}"}
    body = {"model": "pilot-model", "stream": True}
    assert caller.post("/v1/responses", json=body).status_code == 403
    assert caller.post("/v1/models", headers=headers, json=body).status_code == 404
    assert (
        caller.post("/v1/responses", headers=headers, json={**body, "model": "other"}).status_code
        == 400
    )
    lease.close()
    assert caller.post("/v1/responses", headers=headers, json=body).status_code == 403
    assert not access_calls
    assert not upstream_calls


def test_gateway_does_not_repeat_rejected_refresh(lease, gateway):
    caller, state, access_calls, _ = gateway
    state["statuses"] = [401, 401]
    reply = caller.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {lease.token}"},
        json={"model": "pilot-model", "stream": True},
    )
    assert reply.status_code == 502
    assert access_calls == [None, "initial-upstream"]


_OPENING_EVENT = b'event: response.created\r\ndata: {"type":"response.created"}\r\n\r\n'


@pytest.mark.parametrize(
    ("media_type", "chunks", "status"),
    [
        (None, (_OPENING_EVENT[:5], _OPENING_EVENT[5:30], _OPENING_EVENT[30:]), 200),
        (None, (_OPENING_EVENT + b"x" * 256,), 200),
        (None, (b"<!doctype html>unexpected page",), 502),
        (None, (b"x" * 256,), 502),
        (None, (b"event: unknown\ndata: {}\n\n",), 502),
        ("text/html", (_OPENING_EVENT,), 502),
        ("Text/Event-Stream; charset=utf-8", (_OPENING_EVENT,), 200),
    ],
)
def test_gateway_accepts_only_recognizable_headerless_sse(
    lease, gateway, media_type, chunks, status
):
    caller, state, _, _ = gateway
    state.update(media_type=media_type, chunks=chunks)
    reply = caller.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {lease.token}"},
        json={"model": "pilot-model", "stream": True},
    )

    assert reply.status_code == status
    if status == 200:
        assert reply.headers["content-type"] == "text/event-stream"
        assert reply.content == b"".join(chunks)
    else:
        assert reply.json()["error"]["message"] == "Unexpected Codex response content type"
