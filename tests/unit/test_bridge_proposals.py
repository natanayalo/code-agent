"""Unit tests for M32 bridge proposal listing, promotion, and rejection."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy.pool import StaticPool

from apps.api.bridge_proposals import (
    BridgeProposalNotFoundError,
    accept_bridge_proposal,
    list_bridge_proposals,
    reject_bridge_proposal,
)
from apps.api.client_tokens import ClientPrincipal
from apps.api.config import SystemConfig
from db.base import Base
from db.enums import ProposalStatus, ProposalType, TaskStatus
from db.models import Proposal, Task, User
from db.models import Session as ConversationSession
from privacy.redaction import PRIVATE_TAG_REPLACEMENT
from repositories import create_engine_from_url, create_session_factory, session_scope


def _sqlite_session_factory():
    engine = create_engine_from_url(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return create_session_factory(engine)


def _system_config() -> SystemConfig:
    return SystemConfig(
        default_image="code-agent-worker",
        workspace_root="/tmp/workspaces",
        allowed_repos={
            "dummy": "https://github.com/org/dummy.git",
            "other": "https://github.com/org/other.git",
        },
    )


def _principal(*repos: str) -> ClientPrincipal:
    return ClientPrincipal(
        token_id="tok-prop",
        client_id="hermes-assistant",
        scopes=frozenset({"tasks:read", "tasks:submit"}),
        repo_keys=frozenset(repos),
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )


def _seed_proposals(session_factory) -> None:
    with session_scope(session_factory) as session:
        user = User(external_user_id="bridge_client:hermes-assistant", display_name="hermes")
        session.add(user)
        session.flush()
        conv = ConversationSession(
            user_id=user.id,
            channel="bridge",
            external_thread_id="thread-prop",
        )
        session.add(conv)
        session.flush()
        tasks = [
            Task(id=tid, session_id=conv.id, task_text=tid, repo_url=url, status=st)
            for tid, url, st in (
                ("task-dummy", "https://github.com/org/dummy.git", TaskStatus.COMPLETED),
                ("task-other", "https://github.com/org/other.git", TaskStatus.COMPLETED),
                ("task-promoted", "https://github.com/org/dummy.git", TaskStatus.PENDING),
            )
        ]
        session.add_all(tasks)
        session.flush()
        session.add_all(
            [
                Proposal(
                    id="prop-dummy",
                    session_id=conv.id,
                    task_id="task-dummy",
                    title="Clean Gemini adapter",
                    summary=(
                        "Remove legacy <private>pii</private> and unused worker code cleanly."
                    ),
                    status=ProposalStatus.PENDING_REVIEW,
                    proposal_type=ProposalType.SCOUT,
                    metadata_payload={
                        "scout_proposal": {
                            "title": "Clean Gemini adapter",
                            "description": "Drop unused files with <private>secret</private>.",
                            "value": "high",
                            "effort": "small",
                            "risk": "low",
                            "validation_path": "pytest tests/unit/test_factory.py",
                        }
                    },
                ),
                Proposal(
                    id="prop-other",
                    session_id=conv.id,
                    task_id="task-other",
                    title="Secret Other Repo Idea",
                    summary="Should not be visible to dummy-only client.",
                    status=ProposalStatus.PENDING_REVIEW,
                    proposal_type=ProposalType.SCOUT,
                    metadata_payload={},
                ),
                Proposal(
                    id="prop-unassigned",
                    session_id=conv.id,
                    task_id=None,
                    title="Unassigned Proposal",
                    summary="No repo metadata.",
                    status=ProposalStatus.PENDING_REVIEW,
                    proposal_type=ProposalType.REFLECTION,
                    metadata_payload={},
                ),
            ]
        )
        session.commit()


def test_list_bridge_proposals_filters_by_repo_grant_and_sanitizes_prose() -> None:
    """Only authorized-repo proposals are returned, with untrusted prose sanitized."""
    sf = _sqlite_session_factory()
    _seed_proposals(sf)
    svc = MagicMock(session_factory=sf)

    res = list_bridge_proposals(
        principal=_principal("dummy"),
        system_config=_system_config(),
        task_service=svc,
    )
    assert res.total == 1
    assert len(res.items) == 1
    item = res.items[0]
    assert item.proposal_id == "prop-dummy"
    assert item.repo_key == "dummy"
    assert item.value == "high"
    assert item.effort == "small"
    assert item.risk == "low"
    assert PRIVATE_TAG_REPLACEMENT in item.summary
    assert "secret" not in item.summary


def test_accept_and_reject_bridge_proposal_enforce_repo_auth_and_outcomes() -> None:
    """accept/reject deny unauthorized proposals cleanly and map domain outcomes."""
    sf = _sqlite_session_factory()
    _seed_proposals(sf)
    svc = MagicMock(session_factory=sf)

    with pytest.raises(BridgeProposalNotFoundError):
        accept_bridge_proposal(
            "prop-other",
            principal=_principal("dummy"),
            system_config=_system_config(),
            task_service=svc,
        )
    svc.accept_proposal.assert_not_called()

    with pytest.raises(BridgeProposalNotFoundError):
        reject_bridge_proposal(
            "prop-unassigned",
            principal=_principal("dummy"),
            system_config=_system_config(),
            task_service=svc,
        )
    svc.reject_proposal.assert_not_called()

    svc.accept_proposal.return_value = ("created", SimpleNamespace(task_id="task-promoted"), None)
    promoted = accept_bridge_proposal(
        "prop-dummy",
        principal=_principal("dummy"),
        system_config=_system_config(),
        task_service=svc,
    )
    assert promoted.task_id == "task-promoted"
    assert promoted.repo_key == "dummy"

    svc.accept_proposal.return_value = ("conflict", None, "already rejected")
    with pytest.raises(HTTPException) as conflict_exc:
        accept_bridge_proposal(
            "prop-dummy",
            principal=_principal("dummy"),
            system_config=_system_config(),
            task_service=svc,
        )
    assert conflict_exc.value.status_code == 409

    now = datetime.now(UTC)
    svc.reject_proposal.return_value = (
        "success",
        SimpleNamespace(
            proposal_id="prop-dummy",
            task_id="task-dummy",
            title="Clean Gemini adapter",
            summary="Rejected idea",
            status=ProposalStatus.REJECTED,
            proposal_type=ProposalType.SCOUT,
            metadata_payload={},
            created_at=now,
            updated_at=now,
        ),
        None,
    )
    rejected = reject_bridge_proposal(
        "prop-dummy",
        principal=_principal("dummy"),
        system_config=_system_config(),
        task_service=svc,
    )
    assert rejected.proposal_id == "prop-dummy"
    assert rejected.status == "rejected"
