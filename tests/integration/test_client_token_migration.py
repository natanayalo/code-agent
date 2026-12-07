"""Migration upgrade, write-path, and downgrade coverage for scoped client tokens."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError


def _alembic_config(db_path: Path) -> Config:
    config = Config(str(Path("alembic.ini").resolve()))
    config.set_main_option("script_location", str(Path("db/migrations").resolve()))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    return config


def _insert_token(
    connection,
    *,
    token_id: str,
    client_id: str,
    digest: str,
    rotated_from_token_id: str | None = None,
) -> None:
    connection.execute(
        text(
            "INSERT INTO scoped_client_tokens "
            "(id, client_id, token_digest, scopes, repo_keys, expires_at, "
            "revoked_at, revoked_reason, rotated_from_token_id, created_at, updated_at) "
            "VALUES (:id, :client_id, :digest, '[\"tasks:read\"]', "
            "'[\"dummy\"]', '2027-01-01T00:00:00+00:00', NULL, NULL, :rotated_from, "
            "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ),
        {
            "id": token_id,
            "client_id": client_id,
            "digest": digest,
            "rotated_from": rotated_from_token_id,
        },
    )


def test_scoped_client_tokens_migration_upgrades_and_enforces_constraints(
    tmp_path: Path,
) -> None:
    """Upgrade creates scoped_client_tokens with expected columns, indexes, and constraints."""
    db_path = tmp_path / "scoped_client_tokens_upgrade.db"
    config = _alembic_config(db_path)
    command.upgrade(config, "head")

    engine = create_engine(f"sqlite:///{db_path}")
    inspector = inspect(engine)
    assert "scoped_client_tokens" in inspector.get_table_names()

    columns = {col["name"] for col in inspector.get_columns("scoped_client_tokens")}
    assert {
        "id",
        "client_id",
        "token_digest",
        "scopes",
        "repo_keys",
        "expires_at",
        "revoked_at",
        "revoked_reason",
        "rotated_from_token_id",
        "created_at",
        "updated_at",
    } <= columns

    unique_names = {
        item["name"] for item in inspector.get_unique_constraints("scoped_client_tokens")
    }
    assert "uq_scoped_client_tokens_token_digest" in unique_names
    index_names = {item["name"] for item in inspector.get_indexes("scoped_client_tokens")}
    assert {
        "ix_scoped_client_tokens_client_id",
        "ix_scoped_client_tokens_expires_at",
        "ix_scoped_client_tokens_revoked_at",
        "ix_scoped_client_tokens_rotated_from_token_id",
    } <= index_names

    with engine.begin() as connection:
        _insert_token(connection, token_id="tok-1", client_id="hermes-assistant", digest="a" * 64)
        _insert_token(
            connection,
            token_id="tok-2",
            client_id="hermes-assistant",
            digest="b" * 64,
            rotated_from_token_id="tok-1",
        )

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            _insert_token(
                connection, token_id="tok-dup", client_id="hermes-assistant", digest="a" * 64
            )

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            _insert_token(connection, token_id="tok-empty", client_id="", digest="c" * 64)


def test_scoped_client_tokens_migration_downgrades_preserving_prior_tables(
    tmp_path: Path,
) -> None:
    """Downgrading removes only scoped_client_tokens while preserving earlier records."""
    db_path = tmp_path / "scoped_client_tokens_downgrade.db"
    config = _alembic_config(db_path)
    command.upgrade(config, "20261031_0055")

    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO readiness_alert_acknowledgments "
                "(id, reason, transition_number, acknowledged_at, acknowledged_by, "
                "created_at, updated_at) VALUES "
                "('ack-keep', 'temporal_unavailable', 1, CURRENT_TIMESTAMP, 'operator', "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )

    command.upgrade(config, "head")
    with engine.begin() as connection:
        _insert_token(connection, token_id="tok-1", client_id="hermes-assistant", digest="a" * 64)

    command.downgrade(config, "20261031_0055")
    assert "scoped_client_tokens" not in inspect(engine).get_table_names()
    with engine.connect() as connection:
        kept = connection.execute(
            text("SELECT id FROM readiness_alert_acknowledgments WHERE id = 'ack-keep'")
        ).scalar_one()
    assert kept == "ack-keep"

    command.upgrade(config, "head")
    assert "scoped_client_tokens" in inspect(engine).get_table_names()
