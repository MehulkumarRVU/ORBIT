from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    """Base declarative class for all ORBIT SQLAlchemy models."""


def _ensure_sqlite_dir(database_url: str) -> None:
    if database_url.startswith("sqlite:///"):
        raw_path = database_url.replace("sqlite:///", "", 1)
        if raw_path and raw_path != ":memory:":
            Path(raw_path).resolve().parent.mkdir(parents=True, exist_ok=True)


def create_db_engine(database_url: str):
    _ensure_sqlite_dir(database_url)
    connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    engine = create_engine(database_url, connect_args=connect_args, future=True)

    if database_url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    return engine


settings = get_settings()
engine = create_db_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db(target_engine: Engine | None = None) -> None:
    # Ensure all ORM entities are registered on Base.metadata
    from app.models import entities  # noqa: F401

    db_engine = target_engine or engine
    Base.metadata.create_all(bind=db_engine)
    if db_engine.dialect.name == "sqlite":
        with db_engine.begin() as connection:
            paired_device_columns = {
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(paired_devices)").all()
            }
            if "token_hash" not in paired_device_columns:
                connection.exec_driver_sql("ALTER TABLE paired_devices ADD COLUMN token_hash VARCHAR(64)")
            memory_columns = {
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(memories)").all()
            }
            additive_memory_columns = {
                "owner_id": "VARCHAR(80) NOT NULL DEFAULT 'owner'",
                "memory_scope": "VARCHAR(20) NOT NULL DEFAULT 'user'",
                "agent_id": "VARCHAR(100)",
                "memory_key": "VARCHAR(120)",
                "source_conversation_id": "VARCHAR(36)",
                "source_message_id": "VARCHAR(36)",
                "source_task_id": "VARCHAR(36)",
                "updated_at": "DATETIME",
                "revoked_at": "DATETIME",
            }
            for column_name, column_type in additive_memory_columns.items():
                if column_name not in memory_columns:
                    connection.exec_driver_sql(f"ALTER TABLE memories ADD COLUMN {column_name} {column_type}")
            connection.exec_driver_sql("UPDATE memories SET owner_id = 'owner' WHERE owner_id IS NULL OR trim(owner_id) = ''")
            connection.exec_driver_sql(
                "UPDATE memories SET memory_scope = 'user' WHERE memory_scope IS NULL OR trim(memory_scope) = ''"
            )
            connection.exec_driver_sql("UPDATE memories SET updated_at = created_at WHERE updated_at IS NULL")
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_memories_owner_scope_agent_active "
                "ON memories (owner_id, memory_scope, agent_id, revoked_at, expires_at)"
            )
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_memories_source_task_id ON memories (source_task_id)"
            )
            conversation_columns = {
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(conversations)").all()
            }
            if "owner_id" not in conversation_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE conversations ADD COLUMN owner_id VARCHAR(80) NOT NULL DEFAULT 'owner'"
                )
            connection.exec_driver_sql("UPDATE conversations SET owner_id = 'owner' WHERE owner_id IS NULL OR trim(owner_id) = ''")
            if "is_private" not in conversation_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE conversations ADD COLUMN is_private BOOLEAN NOT NULL DEFAULT 0"
                )
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_conversations_is_private ON conversations (is_private)"
            )
            connection.exec_driver_sql(
                "DROP INDEX IF EXISTS uq_memories_type_key_private"
            )
            connection.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_memories_owner_type_key_private "
                "ON memories (owner_id, memory_type, memory_key, is_private)"
            )
            connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_memories_owner_id ON memories (owner_id)")
            connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_conversations_owner_id ON conversations (owner_id)")
            connection.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_paired_devices_token_hash "
                "ON paired_devices (token_hash)"
            )
            agent_task_columns = {
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(agent_tasks)").all()
            }
            for column_name, column_type in {
                "owner_id": "VARCHAR(80) NOT NULL DEFAULT 'owner'",
                "agent_id": "VARCHAR(100) NOT NULL DEFAULT 'orbit.generalist'",
                "registry_version": "INTEGER NOT NULL DEFAULT 1",
                "definition_fingerprint": "VARCHAR(64) NOT NULL DEFAULT ''",
                "privacy_ceiling": "VARCHAR(20) NOT NULL DEFAULT 'local_only'",
                "routing_task_type": "VARCHAR(40) NOT NULL DEFAULT 'legacy'",
                "routing_explanation": "TEXT NOT NULL DEFAULT ''",
                "routing_rejections_json": "TEXT NOT NULL DEFAULT '[]'",
                "decomposition_status": "VARCHAR(30) NOT NULL DEFAULT 'not_required'",
                "decomposition_json": "TEXT NOT NULL DEFAULT '[]'",
                "decomposition_fingerprint": "VARCHAR(64) NOT NULL DEFAULT ''",
                "memory_context_json": "TEXT NOT NULL DEFAULT '[]'",
                "execution_owner_id": "VARCHAR(80)",
                "execution_token": "VARCHAR(80)",
                "execution_generation": "INTEGER NOT NULL DEFAULT 0",
                "execution_lease_expires_at": "DATETIME",
                "last_execution_id": "VARCHAR(36)",
            }.items():
                if column_name not in agent_task_columns:
                    connection.exec_driver_sql(f"ALTER TABLE agent_tasks ADD COLUMN {column_name} {column_type}")
            connection.exec_driver_sql("UPDATE agent_tasks SET owner_id = 'owner' WHERE owner_id IS NULL OR trim(owner_id) = ''")
            connection.exec_driver_sql("UPDATE agent_tasks SET agent_id = 'orbit.generalist' WHERE agent_id IS NULL OR trim(agent_id) = ''")
            connection.exec_driver_sql("UPDATE agent_tasks SET registry_version = 1 WHERE registry_version IS NULL OR registry_version < 1")
            connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_agent_tasks_owner_id ON agent_tasks (owner_id)")
            connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_agent_tasks_agent_id ON agent_tasks (agent_id)")
            connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_agent_tasks_last_execution_id ON agent_tasks (last_execution_id)")
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_agent_tasks_execution_owner_id ON agent_tasks (execution_owner_id)"
            )
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_agent_tasks_execution_token ON agent_tasks (execution_token)"
            )

            execution_columns = {
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(agent_executions)").all()
            }
            if "definition_fingerprint" not in execution_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE agent_executions ADD COLUMN definition_fingerprint VARCHAR(64) NOT NULL DEFAULT ''"
                )
            if "privacy_ceiling" not in execution_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE agent_executions ADD COLUMN privacy_ceiling VARCHAR(20) NOT NULL DEFAULT 'local_only'"
                )
            if "checkpoint_version" not in execution_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE agent_executions ADD COLUMN checkpoint_version INTEGER NOT NULL DEFAULT 0"
                )
            if "ownership_generation" not in execution_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE agent_executions ADD COLUMN ownership_generation INTEGER NOT NULL DEFAULT 0"
                )
            if "root_execution_id" not in execution_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE agent_executions ADD COLUMN root_execution_id VARCHAR(36)"
                )
            if "delegation_depth" not in execution_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE agent_executions ADD COLUMN delegation_depth INTEGER NOT NULL DEFAULT 0"
                )
            connection.exec_driver_sql(
                "UPDATE agent_executions SET root_execution_id = id "
                "WHERE root_execution_id IS NULL AND parent_execution_id IS NULL"
            )
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_agent_executions_root_execution_id "
                "ON agent_executions (root_execution_id)"
            )
            checkpoint_columns = {
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(agent_execution_checkpoints)").all()
            }
            if "delegation_request_id" not in checkpoint_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE agent_execution_checkpoints ADD COLUMN delegation_request_id VARCHAR(36) "
                    "REFERENCES agent_delegation_requests(id) ON DELETE RESTRICT"
                )
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_agent_execution_checkpoints_delegation_request_id "
                "ON agent_execution_checkpoints (delegation_request_id)"
            )
            tool_execution_columns = {
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(tool_executions)").all()
            }
            if "agent_execution_id" not in tool_execution_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE tool_executions ADD COLUMN agent_execution_id VARCHAR(36) "
                    "REFERENCES agent_executions(id) ON DELETE SET NULL"
                )
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_tool_executions_agent_execution_id "
                "ON tool_executions (agent_execution_id)"
            )
            connection.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_execution_checkpoint_version "
                "ON agent_execution_checkpoints (execution_id, version)"
            )
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_agent_execution_checkpoint_owner_job "
                "ON agent_execution_checkpoints (owner_id, job_id, execution_id)"
            )
            connection.exec_driver_sql(
                "CREATE TRIGGER IF NOT EXISTS agent_execution_checkpoints_no_update "
                "BEFORE UPDATE ON agent_execution_checkpoints BEGIN "
                "SELECT RAISE(ABORT, 'agent_execution_checkpoints is append-only'); END"
            )
            connection.exec_driver_sql(
                "CREATE TRIGGER IF NOT EXISTS agent_execution_checkpoints_no_delete "
                "BEFORE DELETE ON agent_execution_checkpoints BEGIN "
                "SELECT RAISE(ABORT, 'agent_execution_checkpoints is append-only'); END"
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS agent_definition_versions_no_update
                BEFORE UPDATE ON agent_definition_versions
                BEGIN
                    SELECT RAISE(ABORT, 'agent_definition_versions is immutable');
                END
                """
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS agent_definition_versions_no_delete
                BEFORE DELETE ON agent_definition_versions
                BEGIN
                    SELECT RAISE(ABORT, 'agent_definition_versions is immutable');
                END
                """
            )

            approval_columns = {
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(approval_requests)").all()
            }
            for column_name, column_type in {
                "owner_id": "VARCHAR(80) NOT NULL DEFAULT 'owner'",
                "agent_task_id": "VARCHAR(36)",
                "agent_step_id": "INTEGER",
            }.items():
                if column_name not in approval_columns:
                    connection.exec_driver_sql(f"ALTER TABLE approval_requests ADD COLUMN {column_name} {column_type}")
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_approval_requests_owner_id ON approval_requests (owner_id)"
            )
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_approval_requests_agent_task_id ON approval_requests (agent_task_id)"
            )

            job_columns = {
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(background_jobs)").all()
            }
            if "ownership_generation" not in job_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE background_jobs ADD COLUMN ownership_generation INTEGER NOT NULL DEFAULT 0"
                )
            if "cancellation_requested_at" not in job_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE background_jobs ADD COLUMN cancellation_requested_at DATETIME"
                )
            connection.exec_driver_sql("DROP INDEX IF EXISTS uq_background_jobs_active_resource")
            connection.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_background_jobs_active_resource "
                "ON background_jobs (owner_id, job_type, resource_key) "
                "WHERE state IN ('queued', 'running', 'retry_wait', 'waiting_children') AND resource_key <> ''"
            )
            delegation_request_columns = {
                row[1] for row in connection.exec_driver_sql(
                    "PRAGMA table_info(agent_delegation_requests)"
                ).all()
            }
            if "child_manifest_json" not in delegation_request_columns:
                # Existing M1 request rows cannot prove original generated child IDs.
                # Keep them NULL and let admission/replay fail closed; never infer or
                # rewrite historical identities during startup.
                connection.exec_driver_sql(
                    "ALTER TABLE agent_delegation_requests ADD COLUMN child_manifest_json TEXT"
                )
            child_claim_columns = {
                row[1] for row in connection.exec_driver_sql(
                    "PRAGMA table_info(agent_delegation_job_claims)"
                ).all()
            }
            if "authorized_at" not in child_claim_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE agent_delegation_job_claims ADD COLUMN authorized_at DATETIME"
                )
            if "authorized_claim_token" not in child_claim_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE agent_delegation_job_claims ADD COLUMN authorized_claim_token VARCHAR(36)"
                )
            if "authorized_claim_generation" not in child_claim_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE agent_delegation_job_claims ADD COLUMN authorized_claim_generation INTEGER"
                )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS tool_executions_no_update
                BEFORE UPDATE ON tool_executions
                BEGIN
                    SELECT RAISE(ABORT, 'tool_executions is append-only');
                END
                """
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS tool_executions_no_delete
                BEFORE DELETE ON tool_executions
                BEGIN
                    SELECT RAISE(ABORT, 'tool_executions is append-only');
                END
                """
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS background_job_events_no_update
                BEFORE UPDATE ON background_job_events
                BEGIN
                    SELECT RAISE(ABORT, 'background_job_events is append-only');
                END
                """
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS background_job_events_no_delete
                BEFORE DELETE ON background_job_events
                BEGIN
                    SELECT RAISE(ABORT, 'background_job_events is append-only');
                END
                """
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS agent_plan_events_no_update
                BEFORE UPDATE ON agent_plan_events
                BEGIN
                    SELECT RAISE(ABORT, 'agent_plan_events is append-only');
                END
                """
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS agent_plan_events_no_delete
                BEFORE DELETE ON agent_plan_events
                BEGIN
                    SELECT RAISE(ABORT, 'agent_plan_events is append-only');
                END
                """
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS agent_failure_recovery_events_no_update
                BEFORE UPDATE ON agent_failure_recovery_events
                BEGIN
                    SELECT RAISE(ABORT, 'agent_failure_recovery_events is append-only');
                END
                """
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS agent_failure_recovery_events_no_delete
                BEFORE DELETE ON agent_failure_recovery_events
                BEGIN
                    SELECT RAISE(ABORT, 'agent_failure_recovery_events is append-only');
                END
                """
            )
            connection.exec_driver_sql("DROP TRIGGER IF EXISTS background_jobs_valid_state_transition")
            connection.exec_driver_sql(
                """
                CREATE TRIGGER background_jobs_valid_state_transition
                BEFORE UPDATE OF state ON background_jobs
                WHEN OLD.state <> NEW.state AND NOT (
                    (OLD.state = 'queued' AND NEW.state IN ('running', 'cancelled')) OR
                    (OLD.state = 'running' AND NEW.state IN ('retry_wait', 'waiting_children', 'succeeded', 'failed', 'cancelled')) OR
                    (OLD.state = 'retry_wait' AND NEW.state IN ('running', 'failed', 'cancelled')) OR
                    (OLD.state = 'waiting_children' AND NEW.state IN ('queued', 'cancelled', 'failed'))
                )
                BEGIN
                    SELECT RAISE(ABORT, 'invalid background job state transition');
                END
                """
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS agent_delegation_requests_no_update
                BEFORE UPDATE ON agent_delegation_requests
                BEGIN
                    SELECT RAISE(ABORT, 'agent_delegation_requests are immutable');
                END
                """
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS agent_delegation_requests_no_delete
                BEFORE DELETE ON agent_delegation_requests
                BEGIN
                    SELECT RAISE(ABORT, 'agent_delegation_requests are immutable');
                END
                """
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS agent_parent_resumes_immutable_update
                BEFORE UPDATE OF id, owner_id, request_id, parent_execution_id,
                    parent_task_id, parent_job_id, yield_checkpoint_version,
                    result_manifest_json, result_digest, created_at
                ON agent_parent_resumes
                BEGIN
                    SELECT RAISE(ABORT, 'agent_parent_resume identity and result manifest are immutable');
                END
                """
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS agent_parent_resumes_no_delete
                BEFORE DELETE ON agent_parent_resumes
                BEGIN
                    SELECT RAISE(ABORT, 'agent_parent_resume history is retained');
                END
                """
            )


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
