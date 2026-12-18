"""Migration and legacy compatibility tests for worker reliability schema (0058)."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from repositories.worker_reliability import WorkerReliabilityRepository


def _alembic_config(database_path: Path) -> Config:
    config = Config(str(Path("alembic.ini").resolve()))
    config.set_main_option("script_location", str(Path("db/migrations").resolve()))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database_path}")
    return config


def _seed_user_session_task(connection, now: str) -> None:
    connection.execute(
        text(
            "INSERT INTO users (id, external_user_id, display_name, created_at, updated_at) "
            "VALUES ('u1', 'http:test-user', 'Tester', :now, :now)"
        ),
        {"now": now},
    )
    connection.execute(
        text(
            "INSERT INTO sessions "
            "(id, user_id, channel, external_thread_id, active_task_id, status, "
            "last_seen_at, created_at, updated_at) "
            "VALUES ('s1', 'u1', 'http', 'thread-1', NULL, 'active', :now, :now, :now)"
        ),
        {"now": now},
    )
    connection.execute(
        text(
            "INSERT INTO tasks "
            "(id, session_id, repo_url, branch, callback_url, task_text, worker_override, "
            "constraints, task_spec, budget, secrets, secrets_encrypted, status, "
            "attempt_count, max_attempts, last_error, priority, chosen_worker, route_reason, "
            "orchestration_runtime, created_at, updated_at) "
            "VALUES ('t1', 's1', 'https://example.com/repo.git', 'master', NULL, "
            "'Inspect legacy flow', NULL, '{}', NULL, '{}', '{}', 0, 'completed', "
            "0, 3, NULL, 0, 'codex', 'test', 'temporal', :now, :now)"
        ),
        {"now": now},
    )
    connection.execute(
        text(
            "INSERT INTO worker_runs "
            "(id, task_id, session_id, worker_type, workspace_id, started_at, finished_at, "
            "retention_expires_at, status, summary, requested_permission, budget_usage, "
            "verifier_outcome, commands_run, files_changed_count, files_changed, "
            "artifact_index, orchestration_runtime) "
            "VALUES ('r1', 't1', 's1', 'codex', NULL, :now, :now, NULL, 'success', "
            "'ok', NULL, '{}', NULL, '[]', 0, '[]', '[]', 'temporal')"
        ),
        {"now": now},
    )


def test_worker_reliability_migration_upgrade_and_downgrade(tmp_path: Path) -> None:
    """Upgrading to 20261218_0058 adds tables + proposal_type, and downgrade cleans up safely."""
    db_path = tmp_path / "worker_reliability.db"
    cfg = _alembic_config(db_path)

    command.upgrade(cfg, "20261208_0057")
    engine = create_engine(f"sqlite:///{db_path}")
    now = "2026-12-18T10:00:00+00:00"
    with engine.begin() as conn:
        _seed_user_session_task(conn, now)

    command.upgrade(cfg, "head")
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert {
        "worker_attempt_usage",
        "worker_reliability_snapshots",
        "worker_reliability_reviews",
        "benchmark_pair_outcomes",
    } <= tables

    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO proposals "
                "(id, session_id, title, summary, proposal_type, status, "
                "metadata_payload, created_at, updated_at) "
                "VALUES ('p-rel', 's1', 'Adopt candidate worker', 'Summary', "
                "'worker_reliability', 'pending_review', '{}', :now, :now)"
            ),
            {"now": now},
        )
        conn.execute(
            text(
                "INSERT INTO proposals "
                "(id, session_id, title, summary, proposal_type, status, "
                "metadata_payload, created_at, updated_at) "
                "VALUES ('p-scout', 's1', 'Scout item', 'Summary', "
                "'scout', 'pending_review', '{}', :now, :now)"
            ),
            {"now": now},
        )
        conn.execute(
            text(
                "INSERT INTO worker_reliability_reviews "
                "(id, comparison_version, checkpoint, status, created_at, updated_at) "
                "VALUES ('rev-1', 'cv-1', 40, 'completed', :now, :now)"
            ),
            {"now": now},
        )
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO worker_reliability_reviews "
                    "(id, comparison_version, checkpoint, status, created_at, updated_at) "
                    "VALUES ('rev-dup', 'cv-1', 40, 'claimed', :now, :now)"
                ),
                {"now": now},
            )

    command.downgrade(cfg, "20261208_0057")
    inspector = inspect(engine)
    tables_after = set(inspector.get_table_names())
    assert "worker_attempt_usage" not in tables_after
    assert "worker_reliability_snapshots" not in tables_after
    assert "worker_reliability_reviews" not in tables_after
    assert "benchmark_pair_outcomes" not in tables_after

    with engine.connect() as conn:
        remaining = conn.execute(text("SELECT proposal_type FROM proposals")).scalars().all()
        assert remaining == ["scout"]
        # Legacy worker_run remains intact
        legacy_run = conn.execute(text("SELECT id, budget_usage FROM worker_runs")).all()
        assert len(legacy_run) == 1

    command.upgrade(cfg, "head")
    with Session(engine) as session:
        repo = WorkerReliabilityRepository(session)
        row = repo.record_attempt_usage(
            attempt_id="legacy-backfill-1",
            worker_type="codex",
            task_id="t1",
            worker_run_id="r1",
            usage_available=False,
        )
        session.commit()
        assert row.usage_available is False
        assert row.cost_unit.value == "unknown"
