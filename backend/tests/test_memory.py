from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.agents.registry import AgentRegistry, get_agent_registry
from app.core.database import create_db_engine, init_db
from app.memory.service import MemoryService
from app.models.entities import AgentMemoryShareGrant, AgentTask, Memory, ToolExecution
from app.schemas.schemas import AgentMemoryShareCreate, MemoryCreate


def _session_maker(tmp_path: Path, filename: str):
    engine = create_db_engine(f"sqlite:///{tmp_path / filename}")
    init_db(target_engine=engine)
    return engine, sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def test_explicit_extraction_is_private_idempotent_and_correctable(tmp_path: Path) -> None:
    engine, session_maker = _session_maker(tmp_path, "memory_extract.db")
    try:
        with session_maker() as db:
            service = MemoryService(db)
            extracted = service.extract_from_user_message(
                "Please remember that I prefer concise answers.",
                private_conversation=False,
                include_memory=True,
                source_conversation_id="conversation-1",
                source_message_id="message-1",
            )
            assert extracted is not None and extracted.created
            original = extracted.memory
            original.updated_at = datetime(2020, 1, 1)
            db.commit()
            previous_updated_at = original.updated_at

            corrected = service.extract_from_user_message(
                "Actually, remember that I prefer detailed answers.",
                private_conversation=False,
                include_memory=True,
                source_conversation_id="conversation-1",
                source_message_id="message-2",
            )
            assert corrected is not None
            assert not corrected.created and corrected.changed
            assert corrected.memory.id == original.id
            assert corrected.memory.content == "I prefer detailed answers"
            assert corrected.memory.memory_key == "response_style"
            assert corrected.memory.source_message_id == "message-2"
            assert corrected.memory.is_private is True
            assert corrected.memory.updated_at > previous_updated_at

            duplicate = service.upsert_memory(
                MemoryCreate(memory_type="fact", content="ORBIT keeps my language preference local.", tags="privacy"),
            )
            repeated = service.upsert_memory(
                MemoryCreate(memory_type="fact", content="orbit keeps my language preference local", tags="local"),
            )
            assert duplicate.created
            assert not repeated.created and not repeated.changed
            assert repeated.memory.id == duplicate.memory.id
            assert "privacy" in repeated.memory.tags and "local" in repeated.memory.tags

            count = db.scalar(select(func.count(Memory.id)))
            assert count == 2
    finally:
        engine.dispose()


def test_private_chat_and_disabled_memory_never_extract(tmp_path: Path) -> None:
    engine, session_maker = _session_maker(tmp_path, "memory_privacy.db")
    try:
        with session_maker() as db:
            service = MemoryService(db)
            assert service.extract_from_user_message(
                "Remember that my name is Asha.",
                private_conversation=True,
                include_memory=True,
                source_conversation_id="private-conv",
                source_message_id="private-msg",
            ) is None
            assert service.extract_from_user_message(
                "Remember that my name is Asha.",
                private_conversation=False,
                include_memory=False,
                source_conversation_id="disabled-conv",
                source_message_id="disabled-msg",
            ) is None
            assert db.scalar(select(func.count(Memory.id))) == 0
    finally:
        engine.dispose()


def test_credentials_are_rejected_and_hindi_retrieval_is_unicode_safe(tmp_path: Path) -> None:
    engine, session_maker = _session_maker(tmp_path, "memory_unicode_secret.db")
    try:
        with session_maker() as db:
            service = MemoryService(db)
            hindi = service.create_memory(
                MemoryCreate(memory_type="fact", content="मेरी पसंदीदा भाषा हिंदी है", is_private=True)
            )
            assert service.retrieve_relevant("मेरी पसंदीदा भाषा हिंदी", include_private=True)[0].id == hindi.id
            try:
                service.create_memory(
                    MemoryCreate(memory_type="note", content="API_KEY: sk-example-credential-value")
                )
            except PermissionError:
                pass
            else:
                raise AssertionError("credential-like text must not be stored in memory")
            with pytest.raises(PermissionError, match="Credential material"):
                service.create_memory(
                    MemoryCreate(
                        memory_type="note",
                        content="Safe note",
                        tags="API_KEY: sk-example-credential-value",
                    )
                )
            assert db.scalar(select(func.count(Memory.id))) == 1
    finally:
        engine.dispose()


def test_retrieval_ranks_matching_records_and_respects_private_boundary(tmp_path: Path) -> None:
    engine, session_maker = _session_maker(tmp_path, "memory_rank.db")
    try:
        with session_maker() as db:
            service = MemoryService(db)
            public_project = service.create_memory(
                MemoryCreate(
                    memory_type="project",
                    content="Build a React dashboard for the ORBIT client.",
                    tags="frontend, dashboard",
                    importance=2,
                    is_private=False,
                )
            )
            private_preference = service.create_memory(
                MemoryCreate(
                    memory_type="preference",
                    content="I prefer concise answers in Hindi.",
                    tags="response style",
                    importance=5,
                    is_private=True,
                )
            )
            service.create_memory(
                MemoryCreate(
                    memory_type="fact",
                    content="My old laptop is silver.",
                    importance=5,
                    is_private=True,
                )
            )

            public_results = service.retrieve_relevant("React dashboard ORBIT", include_private=False)
            assert [item.id for item in public_results] == [public_project.id]
            assert service.retrieve_relevant("concise Hindi answers", include_private=False) == []
            private_results = service.retrieve_relevant("concise Hindi answers", include_private=True)
            assert private_results[0].id == private_preference.id
            assert all("laptop" not in item.content for item in private_results)
            assert service.retrieve_relevant("a completely unrelated question") == []
    finally:
        engine.dispose()


def test_memory_persists_after_sqlite_engine_restart(tmp_path: Path) -> None:
    database_path = tmp_path / "memory_restart.db"
    engine = create_db_engine(f"sqlite:///{database_path}")
    init_db(target_engine=engine)
    session_maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with session_maker() as db:
        saved = MemoryService(db).create_memory(
            MemoryCreate(memory_type="fact", content="मेरी भाषा हिंदी है", is_private=True)
        )
        saved_id = saved.id
    engine.dispose()

    restarted_engine = create_db_engine(f"sqlite:///{database_path}")
    try:
        with sessionmaker(bind=restarted_engine, expire_on_commit=False)() as db:
            loaded = db.get(Memory, saved_id)
            assert loaded is not None
            assert loaded.content == "मेरी भाषा हिंदी है"
            assert loaded.updated_at is not None
    finally:
        restarted_engine.dispose()


def test_agent_context_enforces_owner_agent_privacy_expiry_and_revocation(tmp_path: Path) -> None:
    engine, session_maker = _session_maker(tmp_path, "agent_memory_scope.db")
    try:
        with session_maker() as db:
            owner_memory = MemoryService(db, owner_id="owner").create_memory(
                MemoryCreate(
                    memory_type="project",
                    memory_scope="project",
                    content="ORBIT coding dashboard uses local SQLite context retrieval.",
                    is_private=False,
                )
            )
            private_memory = MemoryService(db, owner_id="owner").create_memory(
                MemoryCreate(
                    memory_type="preference",
                    content="For ORBIT coding tasks, prefer a concise local implementation.",
                    is_private=True,
                )
            )
            agent_memory = MemoryService(db, owner_id="owner").create_memory(
                MemoryCreate(
                    memory_type="note",
                    memory_scope="agent",
                    agent_id="orbit.developer",
                    content="ORBIT coding tasks use the developer agent's local checklist.",
                    is_private=False,
                )
            )
            other_agent_memory = MemoryService(db, owner_id="owner").create_memory(
                MemoryCreate(
                    memory_type="note",
                    memory_scope="agent",
                    agent_id="orbit.researcher",
                    content="ORBIT coding research checklist for another agent.",
                    is_private=False,
                )
            )
            other_owner_memory = MemoryService(db, owner_id="other-owner").create_memory(
                MemoryCreate(
                    memory_type="fact",
                    content="ORBIT coding context belonging to another owner.",
                    is_private=False,
                )
            )
            expired_memory = MemoryService(db, owner_id="owner").create_memory(
                MemoryCreate(
                    memory_type="note",
                    content="ORBIT coding expired context.",
                    is_private=False,
                )
            )
            expired_memory.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()

            service = MemoryService(db, owner_id="owner")
            retrieved = service.retrieve_agent_context(
                "ORBIT coding dashboard local",
                agent_id="orbit.developer",
                specialization="software development coding",
                privacy_ceiling="local_only",
                memory_access="owner_memory",
            )
            ids = {item.memory.id for item in retrieved}
            assert {owner_memory.id, private_memory.id, agent_memory.id} <= ids
            assert other_agent_memory.id not in ids
            assert other_owner_memory.id not in ids
            assert expired_memory.id not in ids
            assert all(item.relevance_explanation for item in retrieved)

            cloud_context = service.retrieve_agent_context(
                "ORBIT coding dashboard local",
                agent_id="orbit.developer",
                specialization="coding",
                privacy_ceiling="cloud_allowed",
                memory_access="owner_memory",
            )
            assert private_memory.id not in {item.memory.id for item in cloud_context}
            assert service.retrieve_agent_context(
                "ORBIT coding dashboard local",
                agent_id="orbit.developer",
                specialization="coding",
                privacy_ceiling="local_only",
                memory_access="none",
            ) == []

            manifest = service.context_manifest(retrieved)
            displayed = service.context_for_display(
                manifest,
                agent_id="orbit.developer",
                privacy_ceiling="local_only",
                memory_access="owner_memory",
            )
            assert all(item["available"] and item["content_preview"] for item in displayed)
            stale_manifest = service.context_manifest([
                next(item for item in retrieved if item.memory.id == owner_memory.id)
            ])
            owner_memory.content += " corrected"
            db.commit()
            with pytest.raises(PermissionError, match="changed or is no longer authorized"):
                service.assert_context_current(
                    stale_manifest,
                    agent_id="orbit.developer",
                    privacy_ceiling="local_only",
                    memory_access="owner_memory",
                )
            agent_manifest = service.context_manifest([
                next(item for item in retrieved if item.memory.id == agent_memory.id)
            ])
            service.revoke_memory(agent_memory.id)
            with pytest.raises(PermissionError, match="changed or is no longer authorized"):
                service.assert_context_current(
                    agent_manifest,
                    agent_id="orbit.developer",
                    privacy_ceiling="local_only",
                    memory_access="owner_memory",
                )
            revoked_display = service.context_for_display(
                manifest,
                agent_id="orbit.developer",
                privacy_ceiling="local_only",
                memory_access="owner_memory",
            )
            agent_entry = next(item for item in revoked_display if item["memory_id"] == agent_memory.id)
            assert agent_entry["available"] is False
            assert agent_entry["content_preview"] is None
    finally:
        engine.dispose()


def test_scoped_memory_keys_and_context_size_limits(tmp_path: Path) -> None:
    engine, session_maker = _session_maker(tmp_path, "memory_scope_keys.db")
    try:
        with session_maker() as db:
            service = MemoryService(db)
            user_memory = service.upsert_memory(
                MemoryCreate(memory_type="preference", content="ORBIT coding editor setting."),
                memory_key="editor",
            ).memory
            project_memory = service.upsert_memory(
                MemoryCreate(
                    memory_type="preference",
                    memory_scope="project",
                    content="ORBIT coding project editor setting.",
                ),
                memory_key="editor",
            ).memory
            assert user_memory.memory_key != project_memory.memory_key

            long_memory = service.create_memory(
                MemoryCreate(
                    memory_type="note",
                    content=("ORBIT coding context " * 150),
                    is_private=False,
                )
            )
            retrieved = service.retrieve_agent_context(
                "ORBIT coding context",
                agent_id="orbit.developer",
                specialization="coding",
                privacy_ceiling="cloud_allowed",
                memory_access="owner_memory",
            )
            assert len(retrieved) <= 5
            assert sum(len(item.context_text) for item in retrieved) <= 5000
            assert len(next(item for item in retrieved if item.memory.id == long_memory.id).context_text) <= 1600
            with pytest.raises(PermissionError, match="size limit"):
                service.context_for_display(
                    " " * 16001,
                    agent_id="orbit.developer",
                    privacy_ceiling="local_only",
                    memory_access="owner_memory",
                )
    finally:
        engine.dispose()


def test_agent_memory_share_grant_is_explicit_owner_scoped_and_provenanced(tmp_path: Path) -> None:
    engine, session_maker = _session_maker(tmp_path, "agent_memory_shares.db")
    try:
        with session_maker() as db:
            owner_service = MemoryService(db, owner_id="owner")
            source_memory = owner_service.create_memory(MemoryCreate(
                memory_type="note",
                memory_scope="agent",
                agent_id="orbit.developer",
                content="ORBIT developer tasks use a local Python review checklist.",
                is_private=True,
            ))
            payload = AgentMemoryShareCreate(
                memory_id=source_memory.id,
                recipient_agent_id="orbit.researcher",
                expires_at=datetime.now(timezone.utc) + timedelta(days=14),
            )
            grant = owner_service.create_agent_share_grant(payload)
            duplicate = owner_service.create_agent_share_grant(payload)
            assert duplicate.id == grant.id
            assert grant.owner_id == "owner"
            assert grant.source_agent_id == "orbit.developer"
            assert grant.recipient_agent_id == "orbit.researcher"
            assert grant.permitted_scope == "planning_context"

            retrieved = owner_service.retrieve_agent_context(
                "ORBIT Python review checklist",
                agent_id="orbit.researcher",
                specialization="research",
                privacy_ceiling="local_only",
                memory_access="owner_memory",
            )
            shared = next(item for item in retrieved if item.memory.id == source_memory.id)
            assert shared.shared_from_agent_id == "orbit.developer"
            assert shared.share_grant_id == grant.id

            manifest = owner_service.context_manifest([shared])
            owner_service.assert_context_current(
                manifest,
                agent_id="orbit.researcher",
                privacy_ceiling="local_only",
                memory_access="owner_memory",
                provider_dispatch=True,
            )
            displayed = owner_service.context_for_display(
                manifest,
                agent_id="orbit.researcher",
                privacy_ceiling="local_only",
                memory_access="owner_memory",
            )
            assert displayed[0]["available"] is True
            assert displayed[0]["shared_from_agent_id"] == "orbit.developer"
            assert displayed[0]["share_grant_id"] == grant.id

            wrong_recipient = owner_service.retrieve_agent_context(
                "ORBIT Python review checklist",
                agent_id="orbit.desktop",
                specialization="desktop",
                privacy_ceiling="local_only",
                memory_access="owner_memory",
            )
            assert source_memory.id not in {item.memory.id for item in wrong_recipient}
            with pytest.raises(LookupError, match="Memory not found"):
                MemoryService(db, owner_id="different-owner").create_agent_share_grant(payload)

            audits = db.scalars(select(ToolExecution).where(
                ToolExecution.tool_name.like("memory_share:%")
            )).all()
            assert any(row.tool_name == "memory_share:granted" for row in audits)
            assert all(source_memory.content not in row.input_json + row.output_json for row in audits)
            assert all(grant.memory_content_sha256 not in row.input_json + row.output_json for row in audits)
            read_audits = db.scalars(select(ToolExecution).where(
                ToolExecution.tool_name == "policy:memory_read"
            )).all()
            assert any(grant.id in row.input_json for row in read_audits)
            assert all(source_memory.content not in row.input_json + row.output_json for row in read_audits)
    finally:
        engine.dispose()


def test_agent_memory_share_expiry_revocation_and_memory_revoke(tmp_path: Path) -> None:
    engine, session_maker = _session_maker(tmp_path, "agent_memory_share_lifecycle.db")
    try:
        with session_maker() as db:
            service = MemoryService(db, owner_id="owner")
            memory = service.create_memory(MemoryCreate(
                memory_type="note",
                memory_scope="agent",
                agent_id="orbit.developer",
                content="ORBIT source agent checklist for Python review.",
                is_private=True,
            ))
            payload = AgentMemoryShareCreate(
                memory_id=memory.id,
                recipient_agent_id="orbit.researcher",
                expires_at=datetime.now(timezone.utc) + timedelta(days=10),
            )
            expired_grant = service.create_agent_share_grant(payload)
            retrieved = service.retrieve_agent_context(
                "ORBIT Python review checklist",
                agent_id="orbit.researcher",
                specialization="research",
                privacy_ceiling="local_only",
                memory_access="owner_memory",
            )
            manifest = service.context_manifest(retrieved)
            expired_grant.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()
            assert memory.id not in {
                item.memory.id for item in service.retrieve_agent_context(
                    "ORBIT Python review checklist",
                    agent_id="orbit.researcher",
                    specialization="research",
                    privacy_ceiling="local_only",
                    memory_access="owner_memory",
                )
            }
            with pytest.raises(PermissionError, match="grant expired"):
                service.assert_context_current(
                    manifest,
                    agent_id="orbit.researcher",
                    privacy_ceiling="local_only",
                    memory_access="owner_memory",
                )

            active_grant = service.create_agent_share_grant(payload)
            assert active_grant.id != expired_grant.id
            service.revoke_agent_share_grant(active_grant.id)
            assert service.revoke_agent_share_grant(active_grant.id).revoked_at is not None
            assert memory.id not in {
                item.memory.id for item in service.retrieve_agent_context(
                    "ORBIT Python review checklist",
                    agent_id="orbit.researcher",
                    specialization="research",
                    privacy_ceiling="local_only",
                    memory_access="owner_memory",
                )
            }
            memory_revoke_grant = service.create_agent_share_grant(payload)
            service.revoke_memory(memory.id)
            assert db.get(AgentMemoryShareGrant, memory_revoke_grant.id).revoked_at is not None
            assert next(
                item for item in service.list_agent_share_grants()
                if item["id"] == memory_revoke_grant.id
            )["status"] == "revoked"
    finally:
        engine.dispose()


def test_agent_memory_sharing_revalidates_registry_privacy_and_credentials(tmp_path: Path) -> None:
    engine, session_maker = _session_maker(tmp_path, "agent_memory_share_revalidate.db")
    try:
        with session_maker() as db:
            service = MemoryService(db, owner_id="owner")
            memory = service.create_memory(MemoryCreate(
                memory_type="note",
                memory_scope="agent",
                agent_id="orbit.developer",
                content="ORBIT developer local checklist for coding reviews.",
                is_private=True,
            ))
            grant = service.create_agent_share_grant(AgentMemoryShareCreate(
                memory_id=memory.id,
                recipient_agent_id="orbit.researcher",
                expires_at=datetime.now(timezone.utc) + timedelta(days=10),
            ))
            local = service.retrieve_agent_context(
                "ORBIT local coding review checklist",
                agent_id="orbit.researcher",
                specialization="research",
                privacy_ceiling="local_only",
                memory_access="owner_memory",
            )
            assert memory.id in {item.memory.id for item in local}
            manifest = service.context_manifest(local)
            cloud = service.retrieve_agent_context(
                "ORBIT local coding review checklist",
                agent_id="orbit.researcher",
                specialization="research",
                privacy_ceiling="cloud_allowed",
                memory_access="owner_memory",
            )
            assert memory.id not in {item.memory.id for item in cloud}

            base_registry = get_agent_registry()
            source_definition = base_registry.resolve("orbit.developer")
            changed_source = replace(
                source_definition,
                version=source_definition.version + 1,
                description=source_definition.description + " revised",
            )
            stale_registry = AgentRegistry(tuple(
                item for item in base_registry.list_current()
                if item.agent_id != changed_source.agent_id
            ) + (changed_source,))
            assert service.retrieve_agent_context(
                "ORBIT local coding review checklist",
                agent_id="orbit.researcher",
                specialization="research",
                privacy_ceiling="local_only",
                memory_access="owner_memory",
                registry=stale_registry,
            ) == []
            with pytest.raises(PermissionError, match="grant expired"):
                service.assert_context_current(
                    manifest,
                    agent_id="orbit.researcher",
                    privacy_ceiling="local_only",
                    memory_access="owner_memory",
                    registry=stale_registry,
                )
            assert next(
                item for item in service.list_agent_share_grants(registry=stale_registry)
                if item["id"] == grant.id
            )["status"] == "stale"

            recipient_definition = base_registry.resolve("orbit.researcher")
            no_memory_recipient = replace(
                recipient_definition,
                version=recipient_definition.version + 1,
                memory_access="none",
            )
            no_access_registry = AgentRegistry(tuple(
                item for item in base_registry.list_current()
                if item.agent_id != no_memory_recipient.agent_id
            ) + (no_memory_recipient,))
            with pytest.raises(PermissionError, match="authorized for owner-memory"):
                service.create_agent_share_grant(
                    AgentMemoryShareCreate(
                        memory_id=memory.id,
                        recipient_agent_id="orbit.researcher",
                        expires_at=datetime.now(timezone.utc) + timedelta(days=10),
                    ),
                    registry=no_access_registry,
                )
            assert service.retrieve_agent_context(
                "ORBIT local coding review checklist",
                agent_id="orbit.researcher",
                specialization="research",
                privacy_ceiling="local_only",
                memory_access="none",
            ) == []

            memory.is_private = False
            db.commit()
            assert memory.id not in {
                item.memory.id for item in service.retrieve_agent_context(
                    "ORBIT local coding review checklist",
                    agent_id="orbit.researcher",
                    specialization="research",
                    privacy_ceiling="cloud_allowed",
                    memory_access="owner_memory",
                )
            }
            memory.is_private = True
            db.commit()
            memory.content = "API_KEY: sk-example-credential-value"
            db.commit()
            assert memory.id not in {
                item.memory.id for item in service.retrieve_agent_context(
                    "ORBIT local coding review checklist",
                    agent_id="orbit.researcher",
                    specialization="research",
                    privacy_ceiling="local_only",
                    memory_access="owner_memory",
                )
            }
            with pytest.raises(PermissionError):
                service.assert_context_current(
                    manifest,
                    agent_id="orbit.researcher",
                    privacy_ceiling="local_only",
                    memory_access="owner_memory",
                )
    finally:
        engine.dispose()


def test_agent_memory_share_revocation_race_and_emergency_stop_block_dispatch(tmp_path: Path) -> None:
    from app.security.emergency_stop import trigger_emergency_stop

    engine, session_maker = _session_maker(tmp_path, "agent_memory_share_dispatch.db")
    try:
        with session_maker() as db:
            service = MemoryService(db, owner_id="owner")
            memory = service.create_memory(MemoryCreate(
                memory_type="note",
                memory_scope="agent",
                agent_id="orbit.developer",
                content="ORBIT developer local checklist for secure Python code.",
                is_private=True,
            ))
            grant = service.create_agent_share_grant(AgentMemoryShareCreate(
                memory_id=memory.id,
                recipient_agent_id="orbit.researcher",
                expires_at=datetime.now(timezone.utc) + timedelta(days=10),
            ))
            retrieved = service.retrieve_agent_context(
                "ORBIT secure Python checklist",
                agent_id="orbit.researcher",
                specialization="research",
                privacy_ceiling="local_only",
                memory_access="owner_memory",
            )
            manifest = service.context_manifest(retrieved)

            def revoke_concurrently() -> None:
                with session_maker() as concurrent_db:
                    MemoryService(concurrent_db, owner_id="owner").revoke_agent_share_grant(grant.id)

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(revoke_concurrently).result()
            with pytest.raises(PermissionError, match="grant expired"):
                service.assert_context_current(
                    manifest,
                    agent_id="orbit.researcher",
                    privacy_ceiling="local_only",
                    memory_access="owner_memory",
                    provider_dispatch=True,
                )

            second_grant = service.create_agent_share_grant(AgentMemoryShareCreate(
                memory_id=memory.id,
                recipient_agent_id="orbit.researcher",
                expires_at=datetime.now(timezone.utc) + timedelta(days=10),
            ))
            second_retrieval = service.retrieve_agent_context(
                "ORBIT secure Python checklist",
                agent_id="orbit.researcher",
                specialization="research",
                privacy_ceiling="local_only",
                memory_access="owner_memory",
            )
            second_manifest = service.context_manifest(second_retrieval)
            trigger_emergency_stop(db, reason="Stop before shared-memory dispatch")
            with pytest.raises(PermissionError, match="Emergency Stop is active"):
                service.retrieve_agent_context(
                    "ORBIT secure Python checklist",
                    agent_id="orbit.researcher",
                    specialization="research",
                    privacy_ceiling="local_only",
                    memory_access="owner_memory",
                )
            with pytest.raises(PermissionError, match="Emergency Stop is active"):
                service.assert_context_current(
                    second_manifest,
                    agent_id="orbit.researcher",
                    privacy_ceiling="local_only",
                    memory_access="owner_memory",
                    provider_dispatch=True,
                )
            assert db.get(AgentMemoryShareGrant, second_grant.id).revoked_at is None
    finally:
        engine.dispose()


def test_task_history_memory_requires_owned_source_and_preserves_task_privacy(tmp_path: Path) -> None:
    engine, session_maker = _session_maker(tmp_path, "memory_task_provenance.db")
    try:
        with session_maker() as db:
            cloud_task = AgentTask(
                owner_id="owner",
                privacy_ceiling="cloud_allowed",
                objective="Reviewed a cloud-eligible dashboard task",
                status="completed",
                steps_json="[]",
            )
            local_task = AgentTask(
                owner_id="owner",
                privacy_ceiling="local_only",
                objective="Reviewed a local-only task",
                status="completed",
                steps_json="[]",
            )
            foreign_task = AgentTask(
                owner_id="other-owner",
                privacy_ceiling="cloud_allowed",
                objective="Task belonging to another owner",
                status="completed",
                steps_json="[]",
            )
            db.add_all([cloud_task, local_task, foreign_task])
            db.commit()
            service = MemoryService(db, owner_id="owner")
            task_memory = service.create_memory(
                MemoryCreate(
                    memory_type="note",
                    memory_scope="task",
                    source_task_id=cloud_task.id,
                    content="Dashboard task completed with a local SQLite check.",
                    is_private=False,
                )
            )
            assert task_memory.source_task_id == cloud_task.id
            assert task_memory.expires_at is not None
            expiration = (
                task_memory.expires_at.replace(tzinfo=timezone.utc)
                if task_memory.expires_at.tzinfo is None
                else task_memory.expires_at
            )
            assert expiration > datetime.now(timezone.utc)

            with pytest.raises(PermissionError, match="Local-only task provenance"):
                service.create_memory(
                    MemoryCreate(
                        memory_type="note",
                        memory_scope="task",
                        source_task_id=local_task.id,
                        content="Local task output must stay private.",
                        is_private=False,
                    )
                )
            with pytest.raises(PermissionError, match="not owned"):
                service.create_memory(
                    MemoryCreate(
                        memory_type="note",
                        memory_scope="task",
                        source_task_id=foreign_task.id,
                        content="Foreign provenance is invalid.",
                        is_private=False,
                    )
                )
    finally:
        engine.dispose()


def test_legacy_memory_and_conversation_tables_get_additive_privacy_and_provenance_columns(
    tmp_path: Path,
) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'legacy_memory.db'}")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE TABLE conversations (
                id VARCHAR(36) PRIMARY KEY,
                title VARCHAR(200) NOT NULL,
                language VARCHAR(20) NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """
        )
        connection.exec_driver_sql(
            """
            CREATE TABLE memories (
                id VARCHAR(36) PRIMARY KEY,
                memory_type VARCHAR(40) NOT NULL,
                content TEXT NOT NULL,
                tags VARCHAR(300) NOT NULL,
                importance INTEGER NOT NULL,
                is_private BOOLEAN NOT NULL,
                created_at DATETIME NOT NULL,
                expires_at DATETIME
            )
            """
        )
        connection.exec_driver_sql(
            "INSERT INTO conversations VALUES ('legacy-conv', 'Old', 'en', '2020-01-01', '2020-01-01')"
        )
        connection.exec_driver_sql(
            "INSERT INTO memories VALUES ('legacy-memory', 'fact', 'Old fact', '', 3, 1, '2020-01-01', NULL)"
        )

    try:
        init_db(target_engine=engine)
        with engine.connect() as connection:
            conversation_columns = {
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(conversations)").all()
            }
            memory_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(memories)").all()}
            old_updated_at = connection.exec_driver_sql(
                "SELECT updated_at FROM memories WHERE id = 'legacy-memory'"
            ).scalar_one()
        assert "is_private" in conversation_columns
        assert {
            "memory_key", "memory_scope", "agent_id", "source_conversation_id",
            "source_message_id", "source_task_id", "updated_at", "revoked_at",
        } <= memory_columns
        assert old_updated_at.startswith("2020-01-01")
    finally:
        engine.dispose()
