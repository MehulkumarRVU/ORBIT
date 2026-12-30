from __future__ import annotations

from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.core.database import create_db_engine, init_db
from app.memory.service import MemoryService
from app.models.entities import Memory
from app.schemas.schemas import MemoryCreate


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
        assert {"memory_key", "source_conversation_id", "source_message_id", "updated_at"} <= memory_columns
        assert old_updated_at.startswith("2020-01-01")
    finally:
        engine.dispose()
