"""Migration upgrade, null-backfill, and downgrade coverage for M32-3 columns."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text


def _alembic_config(db_path: Path) -> Config:
    config = Config(str(Path("alembic.ini").resolve()))
    config.set_main_option("script_location", str(Path("db/migrations").resolve()))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    return config


def test_bridge_attribution_and_digest_migration_upgrade_write_and_downgrade(
    tmp_path: Path,
) -> None:
    """Existing tasks retain NULL attribution across upgrade; new writes and downgrade work."""
    db_path = tmp_path / "bridge_attribution_migration.db"
    config = _alembic_config(db_path)
    command.upgrade(config, "20261207_0056")

    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (id, external_user_id, created_at, updated_at) "
                "VALUES ('u1', 'http:op', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO sessions (id, user_id, channel, external_thread_id, status, "
                "created_at, updated_at) VALUES ('s1', 'u1', 'http', 'thr-1', 'active', "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO tasks (id, session_id, task_text, constraints, budget, secrets, "
                "secrets_encrypted, secret_refs, status, attempt_count, max_attempts, priority, "
                "queue_lane, trace_context, created_at, updated_at) "
                "VALUES ('t-pre', 's1', 'existing', '{}', '{}', '{}', 0, '[]', 'pending', "
                "0, 3, 0, 'primary', '{}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )

    command.upgrade(config, "head")
    inspector = inspect(engine)
    assert "created_by_client_id" in {c["name"] for c in inspector.get_columns("tasks")}
    assert "ix_tasks_created_by_client_id" in {i["name"] for i in inspector.get_indexes("tasks")}
    assert "payload_digest" in {c["name"] for c in inspector.get_columns("inbound_deliveries")}

    with engine.begin() as conn:
        existing_attr = conn.execute(
            text("SELECT created_by_client_id FROM tasks WHERE id = 't-pre'")
        ).scalar_one()
        assert existing_attr is None
        conn.execute(
            text(
                "INSERT INTO tasks (id, session_id, task_text, constraints, budget, secrets, "
                "secrets_encrypted, secret_refs, status, attempt_count, max_attempts, priority, "
                "queue_lane, trace_context, created_by_client_id, created_at, updated_at) "
                "VALUES ('t-bridge', 's1', 'bridge', '{}', '{}', '{}', 0, '[]', 'pending', "
                "0, 3, 0, 'primary', '{}', 'hermes-assistant', CURRENT_TIMESTAMP, "
                "CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO inbound_deliveries (id, channel, delivery_id, payload_digest, "
                "task_id, created_at, updated_at) "
                "VALUES ('d1', 'bridge', 'hermes-assistant:k1', :digest, 't-bridge', "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ),
            {"digest": "a" * 64},
        )
        assert (
            conn.execute(
                text("SELECT payload_digest FROM inbound_deliveries WHERE id = 'd1'")
            ).scalar_one()
            == "a" * 64
        )

    command.downgrade(config, "20261207_0056")
    post_inspector = inspect(engine)
    assert "created_by_client_id" not in {c["name"] for c in post_inspector.get_columns("tasks")}
    assert "payload_digest" not in {
        c["name"] for c in post_inspector.get_columns("inbound_deliveries")
    }
    command.upgrade(config, "head")
