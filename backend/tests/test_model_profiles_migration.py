"""SQLite and MySQL upgrade/resume using only a dedicated synthetic test database."""

import os
import subprocess
import sys
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text

from app.core.crypto import encrypt_secret

BACKEND = Path(__file__).resolve().parents[1]


def _alembic(*args, database_url=None):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "alembic", *args],
        cwd=BACKEND, env={**os.environ, "DATABASE_URL": database_url or os.environ["DATABASE_URL"]},
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_legacy_ciphertext_migrates_and_resume_is_idempotent(seeded_user, second_user):
    engine = create_engine(os.environ["DATABASE_URL"])
    _alembic("downgrade", "0008_agent_usage_budget")
    try:
        ciphertext = encrypt_secret("sk-synthetic-migrated")
        with engine.begin() as db:
            db.execute(text("""
                INSERT INTO user_settings (user_id, llm_base_url, llm_model, llm_api_key_enc)
                VALUES (:id, 'https://example.invalid/v1', 'test-migrated', :ciphertext)
            """), {"id": seeded_user.id, "ciphertext": ciphertext})
            db.execute(text("INSERT INTO user_settings (user_id) VALUES (:id)"), {"id": second_user.id})
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        cfg = Config(str(BACKEND / "alembic.ini"))
        migration = ScriptDirectory.from_config(cfg).get_revision("0009_model_profiles").module
        # Run one interrupted step. MySQL preserves DDL on failure while SQLite rolls it back.
        with engine.connect() as db, Operations.context(MigrationContext.configure(db)):
            migration.upgrade()
            db.rollback()
        _alembic("upgrade", "head")
        with engine.begin() as db:
            [(profile_id, owner, secret)] = db.execute(text("SELECT id, user_id, api_key_enc FROM model_profiles"))
            assert owner == seeded_user.id
            assert bytes(secret) == ciphertext
            assert db.execute(text("SELECT profile_id FROM model_routes")).scalar_one() == profile_id
            assert bytes(db.execute(text("SELECT llm_api_key_enc FROM user_settings WHERE user_id=:id"),
                                    {"id": seeded_user.id}).scalar_one()) == ciphertext
        _alembic("upgrade", "head")
    finally:
        _alembic("upgrade", "head")
        engine.dispose()



def test_upgrade_from_installation_revision_with_unreadable_ciphertext(tmp_path):
    from uuid import uuid4
    from sqlalchemy.engine import make_url

    original = make_url(os.environ["DATABASE_URL"])
    if original.get_backend_name() == "sqlite":
        url = original.set(database=(tmp_path / "installed-0003.db").as_posix())
    else:
        source = create_engine(original)
        name = f"runnerdata_test_legacy_{uuid4().hex[:12]}"
        try:
            with source.begin() as conn:
                conn.exec_driver_sql(f"CREATE DATABASE {name} CHARACTER SET utf8mb4")
        finally:
            source.dispose()
        url = original.set(database=name)
    uri = url.render_as_string(hide_password=False)
    _alembic("upgrade", "0003_phase1_core_schema", database_url=uri)
    engine = create_engine(url)
    try:
        invalid = b"\x01" + bytes(32)
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO users (id, username, is_active) VALUES (1, 'synthetic-legacy', 1)"))
            conn.execute(text(
                "INSERT INTO user_settings (user_id, llm_base_url, llm_model, llm_api_key_enc) "
                "VALUES (1, 'https://example.invalid/v1', 'legacy-model', :credential)"
            ), {"credential": invalid})
        _alembic("upgrade", "head", database_url=uri)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0012_agent_currencies"
            assert bytes(conn.execute(text("SELECT api_key_enc FROM model_profiles")).scalar_one()) == invalid
            assert conn.execute(text("SELECT COUNT(*) FROM model_routes")).scalar_one() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM agent_usage")).scalar_one() == 0
        from sqlalchemy.orm import Session
        from app.agent.llm import LlmNotConfiguredError, load_llm_config
        import pytest
        with Session(engine) as db, pytest.raises(LlmNotConfiguredError, match="无法解密"):
            load_llm_config(1, db)
    finally:
        engine.dispose()



def test_live_schema_profile_identity_route_ownership_and_ledger():
    from sqlalchemy import inspect

    engine = create_engine(os.environ["DATABASE_URL"])
    try:
        live = inspect(engine)
        assert {column["name"] for column in live.get_columns("model_profiles")} == {
            "id", "user_id", "name", "provider_key", "base_url", "model", "api_key_enc",
            "temperature", "max_tokens", "enabled", "legacy_imported", "revision",
            "connection_status", "tested_at", "created_at", "updated_at",
        }
        assert {column["name"] for column in live.get_columns("model_routes")} == {
            "id", "user_id", "scope", "agent_key", "task_key", "profile_id",
        }
        owner_links = live.get_foreign_keys("model_routes")
        assert [(key["constrained_columns"], key["referred_table"], key["referred_columns"]) for key in owner_links] == [
            (["user_id", "profile_id"], "model_profiles", ["user_id", "id"])
        ]
        route_keys = {tuple(key["column_names"]) for key in live.get_unique_constraints("model_routes")}
        assert ("user_id", "scope", "agent_key", "task_key") in route_keys
        optional = {column["name"]: column["nullable"] for column in live.get_columns("agent_usage")}
        assert all(optional[name] is True for name in (
            "model_profile_id", "agent_key", "task_key", "route_scope", "pricing_snapshot_json",
        ))
        assert not any(key["referred_table"] == "model_profiles" for key in live.get_foreign_keys("agent_usage"))
        indexes = {key["name"] for key in live.get_indexes("agent_usage")}
        assert {"ix_usage_profile_day", "ix_usage_task_day", "uk_usage_attempt"} <= indexes
    finally:
        engine.dispose()


def test_currency_migration_keeps_old_cny_and_resumes_after_partial_ddl(tmp_path):
    from uuid import uuid4
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import inspect
    from sqlalchemy.engine import make_url

    engine_url = make_url(os.environ["DATABASE_URL"])
    if engine_url.get_backend_name() == "sqlite":
        target = engine_url.set(database=(tmp_path / "currency-upgrade.db").as_posix())
    else:
        name = f"runnerdata_test_currency_{uuid4().hex[:12]}"
        server = create_engine(engine_url)
        try:
            with server.begin() as conn:
                conn.exec_driver_sql(f"CREATE DATABASE {name} CHARACTER SET utf8mb4")
        finally:
            server.dispose()
        target = engine_url.set(database=name)
    uri = target.render_as_string(hide_password=False)
    _alembic("upgrade", "0011_model_pricing", database_url=uri)
    engine = create_engine(target)
    try:
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO users (id, username) VALUES (1, 'currency-old')"))
            conn.execute(text("INSERT INTO user_settings (user_id) VALUES (1)"))
            conn.execute(text(
                "INSERT INTO agent_budget_counters (user_id, period_type, period_key, limit_units, spent_units, reserved_units, updated_at) "
                "VALUES (1, 'day', '2026-11-25', 10000, 3571, 22, CURRENT_TIMESTAMP)"
            ))
        migration = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini"))).get_revision(
            "0012_agent_currencies"
        ).module
        with engine.connect() as conn, Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            conn.rollback()
        _alembic("upgrade", "head", database_url=uri)
        _alembic("upgrade", "head", database_url=uri)
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0012_agent_currencies"
            assert conn.execute(text(
                "SELECT spent_units, reserved_units, budget_currency FROM agent_budget_counters"
            )).one() == (3571, 22, "CNY")
            assert conn.scalar(text("SELECT agent_currency_json FROM user_settings")) is None
            cols = {column["name"]: column["nullable"] for column in inspect(conn).get_columns("agent_usage")}
            assert {name: cols[name] for name in (
                "budget_currency", "display_currency", "cost_display_units",
            )} == {"budget_currency": False, "display_currency": True, "cost_display_units": True}
    finally:
        engine.dispose()
