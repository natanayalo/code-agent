"""Mock the provider and login refresh in an offline Docker smoke test."""

from __future__ import annotations

import base64
import json
import socket
import time
from pathlib import Path

import httpx

from sandbox import codex_login
from sandbox.codex_gateway import CodexGateway

MODEL = "gpt-6-luna"
OUTPUT = "MANAGED CODEX OFFLINE OK"
PROBE_CALL_ID = "call_verify_read_only"
PROBE_MARKER = "WORKSPACE WRITE BLOCKED"


def fake_access(signature: str) -> str:
    payload = (
        base64.urlsafe_b64encode(json.dumps({"exp": int(time.time()) + 86400}).encode())
        .decode()
        .rstrip("=")
    )
    return f"header.{payload}.{signature}"


def save_login(home: Path, signature: str) -> None:
    (home / "auth.json").write_text(
        json.dumps(
            {
                "auth_mode": "chatgpt",
                "tokens": {
                    "access_token": fake_access(signature),
                    "refresh_token": "fixture-refresh-only",
                    "account_id": "fixture-account",
                },
            }
        ),
        encoding="utf-8",
    )


def _events(*, run_probe: bool) -> str:
    part = {"type": "output_text", "text": OUTPUT, "annotations": []}
    message = {
        "id": "msg_offline",
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [part],
    }
    if run_probe:
        message = {
            "id": "fc_verify_read_only",
            "type": "function_call",
            "status": "completed",
            "call_id": PROBE_CALL_ID,
            "name": "exec_command",
            "arguments": json.dumps(
                {
                    "cmd": 'test "$(id -u)" = 65532 && test -r requirements.txt && '
                    f"! touch .outer-sandbox-write-probe && printf '%s\\n' '{PROBE_MARKER}'",
                }
            ),
        }
    created = {
        "id": "resp_offline",
        "object": "response",
        "created_at": 0,
        "status": "in_progress",
        "model": MODEL,
        "output": [],
    }
    completed = {
        **created,
        "status": "completed",
        "output": [message],
        "usage": {
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
    }
    records = [
        {"type": "response.created", "response": created},
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {**message, "status": "in_progress", "content": []},
        },
    ]
    if not run_probe:
        records.append(
            {
                "type": "response.output_text.delta",
                "output_index": 0,
                "content_index": 0,
                "item_id": message["id"],
                "delta": OUTPUT,
            }
        )
    records.extend(
        [
            {"type": "response.output_item.done", "output_index": 0, "item": message},
            {"type": "response.completed", "response": completed},
        ]
    )
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in records)


def upstream(request: httpx.Request) -> httpx.Response:
    assert request.url == "https://chatgpt.com/backend-api/codex/responses"
    assert request.headers["chatgpt-account-id"] == "fixture-account"
    body = json.loads(request.content)
    assert body["store"] is False
    if request.headers["authorization"].endswith(".initial"):
        return httpx.Response(401)
    assert request.headers["authorization"].endswith(".renewed")
    for item in body["input"]:
        if item.get("type") == "function_call_output" and item.get("call_id") == PROBE_CALL_ID:
            assert PROBE_MARKER in item["output"]
            return httpx.Response(200, content=_events(run_probe=False).encode())
    return httpx.Response(200, content=_events(run_probe=True).encode())


def main() -> None:
    home = Path("/run/code-agent/codex-login")
    lease = Path("/run/code-agent/codex-lease")

    def simulate_refresh(path: Path, _executable: str) -> None:
        save_login(path, "renewed")

    codex_login._refresh_with_codex = simulate_refresh
    codex_login.validate_codex_login(home)
    host = socket.gethostbyname(socket.gethostname())
    with httpx.Client(transport=httpx.MockTransport(upstream)) as client:
        with CodexGateway(
            (host, 8080),
            lease,
            lambda rejected: codex_login.read_codex_access(home, rejected_access=rejected),
            client,
        ) as gateway:
            gateway.serve_forever()


if __name__ == "__main__":
    main()
