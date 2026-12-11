from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from sandbox import codex_login


def _write_login(home: Path, expiry: int, signature: str = "first") -> None:
    payload = base64.urlsafe_b64encode(json.dumps({"exp": expiry}).encode()).decode().rstrip("=")
    (home / "auth.json").write_text(
        json.dumps(
            {
                "auth_mode": "chatgpt",
                "tokens": {
                    "access_token": f"header.{payload}.{signature}",
                    "refresh_token": "synthetic-refresh",
                },
            }
        ),
        encoding="utf-8",
    )


def test_fresh_login_keeps_current_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(codex_login.time, "time", lambda: 10)
    _write_login(tmp_path, 1900)
    original = (tmp_path / "auth.json").read_bytes()

    def unexpected_refresh(*_args):
        pytest.fail("Fresh login should not be rotated")

    monkeypatch.setattr(codex_login, "_refresh_with_codex", unexpected_refresh)
    assert codex_login.ensure_codex_login(tmp_path) is False
    assert (tmp_path / "auth.json").read_bytes() == original


@pytest.mark.parametrize(("expiry", "force"), [(100, False), (2000, True)])
def test_refresh_uses_only_dedicated_home(tmp_path, monkeypatch, expiry, force):
    monkeypatch.setattr(codex_login.time, "time", lambda: 10)
    _write_login(tmp_path, expiry)
    calls = []

    def refresh(home, binary):
        calls.append((home, binary))
        _write_login(home, 3000, "renewed")

    monkeypatch.setattr(codex_login, "_refresh_with_codex", refresh)
    assert codex_login.ensure_codex_login(tmp_path, codex="chosen-codex", force=force) is True
    assert calls == [(tmp_path, "chosen-codex")]


def test_requires_persisted_replacement(tmp_path, monkeypatch):
    _write_login(tmp_path, 100)
    monkeypatch.setattr(codex_login, "_refresh_with_codex", lambda *_args: None)

    with pytest.raises(codex_login.CodexLoginError, match="did not persist fresh access"):
        codex_login.ensure_codex_login(tmp_path)


@pytest.mark.parametrize("content", [None, "invalid json", '{"auth_mode":"apikey"}'])
def test_invalid_profile_fails_without_refresh(tmp_path, monkeypatch, content):
    if content:
        (tmp_path / "auth.json").write_text(content, encoding="utf-8")

    def unexpected_refresh(*_args):
        pytest.fail("Invalid login must not use ambient credentials")

    monkeypatch.setattr(codex_login, "_refresh_with_codex", unexpected_refresh)
    with pytest.raises(codex_login.CodexLoginError, match="managed ChatGPT sign-in"):
        codex_login.ensure_codex_login(tmp_path)


def test_gateway_validates_account_before_refresh(tmp_path, monkeypatch):
    _write_login(tmp_path, 100)
    monkeypatch.setattr(
        codex_login, "_refresh_with_codex", lambda *_: pytest.fail("Unexpected refresh")
    )

    with pytest.raises(codex_login.CodexLoginError, match="no ChatGPT account identifier"):
        codex_login.validate_codex_login(tmp_path)

    file = tmp_path / "auth.json"
    state = json.loads(file.read_text())
    state["tokens"]["account_id"] = "fixture-account"
    file.write_text(json.dumps(state), encoding="utf-8")
    codex_login.validate_codex_login(tmp_path)


def test_access_only_gateway_reuses_a_rotation_made_by_another_gateway(tmp_path, monkeypatch):
    _write_login(tmp_path, int(codex_login.time.time()) + 7200, "current")
    file = tmp_path / "auth.json"
    state = json.loads(file.read_text())
    state["tokens"]["account_id"] = "account-example"
    file.write_text(json.dumps(state))

    def unexpected_refresh(*_args):
        pytest.fail("A rejected token that has already been rotated must not be refreshed twice")

    monkeypatch.setattr(codex_login, "_refresh_with_codex", unexpected_refresh)
    access = codex_login.read_codex_access(tmp_path, rejected_access="older-token")
    assert access.account_id == "account-example"
    assert access.access_token.endswith(".current")
    assert access.access_token not in repr(access)
