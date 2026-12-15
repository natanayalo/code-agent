"""Unit tests for orchestrator/temporal/command_dispatcher.py."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import temporalio.exceptions
import temporalio.service
from sqlalchemy.pool import StaticPool

from db.base import Base, utc_now
from db.enums import TaskStatus
from db.models import TemporalCommand
from orchestrator.temporal.command_dispatcher import TemporalCommandDispatcher
from repositories import (
    SessionRepository,
    TaskRepository,
    TemporalCommandRepository,
    UserRepository,
    create_engine_from_url,
    create_session_factory,
    session_scope,
)


@pytest.mark.asyncio
async def test_dispatcher_deliver():
    client = MagicMock()
    client.start_workflow = AsyncMock()
    handle = MagicMock()
    handle.signal = AsyncMock()
    handle.cancel = AsyncMock()
    client.get_workflow_handle.return_value = handle

    dispatcher = TemporalCommandDispatcher(client=client, session_factory=MagicMock())

    # start
    await dispatcher._deliver(task_id="t1", command_type="start", command_key="k1", payload={})
    client.start_workflow.assert_called_once()

    # start already started
    client.start_workflow.side_effect = temporalio.exceptions.WorkflowAlreadyStartedError(
        workflow_id="task-t1",
        workflow_type="TaskExecutionWorkflow",
        run_id="r1",
    )
    await dispatcher._deliver(task_id="t1", command_type="start", command_key="k1", payload={})

    # signal
    await dispatcher._deliver(
        task_id="t1",
        command_type="signal",
        command_key="k2",
        payload={"signal_name": "sig1", "signal_arg": True},
    )
    handle.signal.assert_called_once()

    # cancel
    await dispatcher._deliver(task_id="t1", command_type="cancel", command_key="k3", payload={})
    handle.cancel.assert_called_once()

    # unknown
    with pytest.raises(ValueError, match="Unknown Temporal command type"):
        await dispatcher._deliver(
            task_id="t1", command_type="unknown", command_key="k4", payload={}
        )


@pytest.mark.asyncio
async def test_dispatcher_dispatch_pending():
    client = MagicMock()
    session_factory = MagicMock()
    sess = MagicMock()
    session_factory.return_value.__enter__.return_value = sess

    dispatcher = TemporalCommandDispatcher(client=client, session_factory=session_factory)

    cmd = MagicMock()
    cmd.id = "c1"
    cmd.claim_token = "token1"
    cmd.command_type = "start"
    cmd.command_key = "k1"
    cmd.payload = {}
    cmd.task_id = "t1"
    cmd.superseded_at = None

    with patch("orchestrator.temporal.command_dispatcher.session_scope") as mock_scope:
        mock_scope.return_value.__enter__.return_value = sess
        sess.get.return_value = cmd
        dispatcher._deliver = AsyncMock()
        await dispatcher._dispatch_one("c1", "token1")
        dispatcher._deliver.assert_called_once()


def test_dispatcher_retry_and_non_retryable():
    dispatcher = TemporalCommandDispatcher(client=MagicMock(), session_factory=MagicMock())
    assert dispatcher._is_non_retryable(ValueError("invalid")) is True
    assert dispatcher._is_non_retryable(RuntimeError("transient")) is False


def _seed_command(
    session_factory: Any,
    *,
    task_status: TaskStatus,
    command_type: str = "signal",
    attempts: int = 0,
) -> tuple[str, str]:
    with session_scope(session_factory) as session:
        user = UserRepository(session).create(external_user_id="dispatcher-unit")
        conversation = SessionRepository(session).create(
            user_id=user.id, channel="http", external_thread_id="thread-1"
        )
        task = TaskRepository(session).create(
            session_id=conversation.id,
            task_text="check dispatcher dead-lettering",
        )
        task.status = task_status
        session.flush()
        repo = TemporalCommandRepository(session)
        repo.enqueue(
            task_id=task.id,
            command_type="start",
            command_key=f"start:{task.id}",
            payload={},
        )
        start = session.query(TemporalCommand).filter_by(command_key=f"start:{task.id}").one()
        start.delivered_at = utc_now()
        repo.enqueue(
            task_id=task.id,
            command_type=command_type,
            command_key=f"{command_type}:{task.id}",
            payload={"signal_name": "handle_approval", "signal_arg": False}
            if command_type == "signal"
            else {},
        )
        cmd = (
            session.query(TemporalCommand).filter_by(command_key=f"{command_type}:{task.id}").one()
        )
        cmd.attempts = attempts
        session.flush()
        claimed = repo.claim_pending(limit=1, lease_seconds=30)[0]
        assert claimed.claim_token is not None
        return claimed.id, claimed.claim_token


def _in_memory_session_factory():
    engine = create_engine_from_url(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return create_session_factory(engine)


@pytest.mark.parametrize(
    "terminal_status",
    [TaskStatus.CANCELLED, TaskStatus.FAILED, TaskStatus.COMPLETED],
)
def test_dispatcher_dead_letters_missing_workflow_signal_for_terminal_task(
    terminal_status: TaskStatus,
) -> None:
    session_factory = _in_memory_session_factory()
    cmd_id, claim_token = _seed_command(session_factory, task_status=terminal_status)
    dispatcher = TemporalCommandDispatcher(client=MagicMock(), session_factory=session_factory)
    err = temporalio.service.RPCError(
        "sql: no rows in result set",
        temporalio.service.RPCStatusCode.NOT_FOUND,
        b"",
    )

    dispatcher._record_failure(cmd_id, claim_token, err)

    with session_scope(session_factory) as session:
        cmd = session.get(TemporalCommand, cmd_id)
        assert cmd is not None
        assert cmd.attempts == 1
        assert cmd.dead_lettered_at is not None


def test_dispatcher_retries_missing_workflow_signal_for_active_task_until_max_attempts() -> None:
    session_factory = _in_memory_session_factory()
    cmd_id, claim_token = _seed_command(
        session_factory, task_status=TaskStatus.IN_PROGRESS, attempts=0
    )
    dispatcher = TemporalCommandDispatcher(
        client=MagicMock(), session_factory=session_factory, max_attempts=3
    )
    not_found = temporalio.service.RPCError(
        "workflow execution not found",
        temporalio.service.RPCStatusCode.NOT_FOUND,
        b"",
    )

    dispatcher._record_failure(cmd_id, claim_token, not_found)

    with session_scope(session_factory) as session:
        cmd = session.get(TemporalCommand, cmd_id)
        assert cmd is not None
        assert cmd.attempts == 1
        assert cmd.dead_lettered_at is None
        cmd.attempts = 2
        cmd.next_attempt_at = utc_now()
        session.flush()
        reclaimed = TemporalCommandRepository(session).claim_pending(limit=1, lease_seconds=30)[0]
        assert reclaimed.claim_token is not None
        next_token = reclaimed.claim_token

    dispatcher._record_failure(cmd_id, next_token, RuntimeError("still failing"))

    with session_scope(session_factory) as session:
        cmd = session.get(TemporalCommand, cmd_id)
        assert cmd is not None
        assert cmd.attempts == 3
        assert cmd.dead_lettered_at is not None
