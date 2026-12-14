"""Idempotent migration: create tables, add columns, seed versions/releases."""
from __future__ import annotations

import uuid

from sqlalchemy import inspect, text

from src.storage.models import (
    init_db, get_engine, get_db_session,
    WorkspaceModel, UserModel, ChatbotModel, LLMModel, KnowledgeBaseModel,
    BotVersionModel, BotReleaseModel, RagDocumentModel,
)
from src.service.auth import hash_password


def _ensure_columns(engine):
    inspector = inspect(engine)
    existing = {c["name"] for c in inspector.get_columns("chatbots")}
    for name, ddl in {
        "draft_config_json": "TEXT",
        "published_version_id": "VARCHAR(32)",
        "current_release_id": "VARCHAR(32)",
    }.items():
        if name not in existing:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE chatbots ADD COLUMN {name} {ddl}"))
            print(f"Added chatbots.{name}")

    if "knowledge_bases" in inspector.get_table_names():
        kb_cols = {c["name"] for c in inspector.get_columns("knowledge_bases")}
        if "rag_config_json" not in kb_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE knowledge_bases ADD COLUMN rag_config_json TEXT"))
            print("Added knowledge_bases.rag_config_json")
        if "is_enabled" not in kb_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE knowledge_bases ADD COLUMN is_enabled BOOLEAN DEFAULT 1"))
            print("Added knowledge_bases.is_enabled")

    if "rag_documents" in inspector.get_table_names():
        doc_cols = {c["name"] for c in inspector.get_columns("rag_documents")}
        if "is_enabled" not in doc_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE rag_documents ADD COLUMN is_enabled BOOLEAN DEFAULT 1"))
            print("Added rag_documents.is_enabled")

    if "llm_models" in inspector.get_table_names():
        llm_cols = {c["name"] for c in inspector.get_columns("llm_models")}
        for name, ddl in {
            "model_type": "VARCHAR(20) DEFAULT 'llm'",
            "supports_vision": "BOOLEAN DEFAULT 0",
            "enabled": "BOOLEAN DEFAULT 1",
        }.items():
            if name not in llm_cols:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE llm_models ADD COLUMN {name} {ddl}"))
                print(f"Added llm_models.{name}")

    if "scenes" in inspector.get_table_names():
        scene_cols = {c["name"] for c in inspector.get_columns("scenes")}
        if "task_type" not in scene_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE scenes ADD COLUMN task_type VARCHAR(16) DEFAULT 'chat'"))
            print("Added scenes.task_type")
        if "keywords" in scene_cols:
            try:
                with engine.begin() as conn:
                    conn.execute(text("ALTER TABLE scenes DROP COLUMN keywords"))
                print("Dropped scenes.keywords")
            except Exception as exc:
                print(f"Could not drop scenes.keywords ({exc}); leaving column unused")

    if "request_logs" in inspector.get_table_names():
        req_cols = {c["name"] for c in inspector.get_columns("request_logs")}
        for name, ddl in {
            "version_id": "VARCHAR(32)",
            "experiment_id": "VARCHAR(32)",
            "model_id": "VARCHAR(32)",
            "tool_calls_json": "TEXT",
            "rag_sources_json": "TEXT",
        }.items():
            if name not in req_cols:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE request_logs ADD COLUMN {name} {ddl}"))
                print(f"Added request_logs.{name}")

def _runtime_table_names(engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def _add_missing_columns(engine, table: str, columns: dict[str, str]) -> None:
    if table not in _runtime_table_names(engine):
        return
    existing = {c["name"] for c in inspect(engine).get_columns(table)}
    for name, ddl in columns.items():
        if name in existing:
            continue
        with engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
        print(f"Added {table}.{name}")


def _rebuild_runtime_key_columns(engine) -> None:
    """Widen session keys on legacy SQLite schemas without losing messages."""
    if "sessions" not in _runtime_table_names(engine):
        return
    session_columns = {c["name"]: c for c in inspect(engine).get_columns("sessions")}
    message_columns = (
        {c["name"]: c for c in inspect(engine).get_columns("messages")}
        if "messages" in _runtime_table_names(engine) else {}
    )
    session_width = getattr(session_columns.get("id", {}).get("type"), "length", None)
    message_width = getattr(message_columns.get("session_key", {}).get("type"), "length", None)
    if (session_width or 0) >= 512 and (not message_columns or (message_width or 0) >= 512):
        return

    connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        connection.execute(text("PRAGMA foreign_keys=OFF"))
        connection.execute(text("PRAGMA legacy_alter_table=ON"))
        connection.commit()
        with connection.begin():
            connection.execute(text("ALTER TABLE sessions RENAME TO sessions_legacy_key"))
            connection.execute(text("""
                CREATE TABLE sessions (
                    id VARCHAR(512) NOT NULL PRIMARY KEY,
                    user_id VARCHAR(200) NOT NULL,
                    session_id TEXT NOT NULL,
                    chatbot_id VARCHAR(32) NOT NULL,
                    user_turn_count INTEGER NOT NULL DEFAULT 0,
                    last_extracted_turn INTEGER NOT NULL DEFAULT 0,
                    channel VARCHAR(20) NOT NULL DEFAULT 'web',
                    created_at DATETIME,
                    FOREIGN KEY(chatbot_id) REFERENCES chatbots (id)
                )
            """))
            connection.execute(text("""
                INSERT INTO sessions (
                    id, user_id, session_id, chatbot_id, created_at,
                    user_turn_count, last_extracted_turn, channel
                )
                SELECT id, user_id, session_id, chatbot_id, created_at,
                    user_turn_count, last_extracted_turn, channel
                FROM sessions_legacy_key
            """))

            if message_columns:
                connection.execute(text("ALTER TABLE messages RENAME TO messages_legacy_key"))
                connection.execute(text("""
                    CREATE TABLE messages (
                        id VARCHAR(32) NOT NULL PRIMARY KEY,
                        public_id VARCHAR(32),
                        bot_id VARCHAR(32),
                        session_key VARCHAR(512) NOT NULL,
                        role VARCHAR(20) NOT NULL,
                        sender_type VARCHAR(20) NOT NULL DEFAULT 'user',
                        sender_id VARCHAR(200),
                        channel VARCHAR(20) NOT NULL DEFAULT 'web',
                        request_id VARCHAR(32),
                        content TEXT NOT NULL,
                        matched_scene_id VARCHAR(32),
                        memory_eligible BOOLEAN NOT NULL DEFAULT 1,
                        created_at DATETIME,
                        FOREIGN KEY(session_key) REFERENCES sessions (id)
                    )
                """))
                connection.execute(text("""
                    INSERT INTO messages (
                        id, public_id, bot_id, session_key, role, sender_type, sender_id,
                        channel, request_id, content, matched_scene_id,
                        memory_eligible, created_at
                    )
                    SELECT m.id, m.public_id, s.chatbot_id, m.session_key, m.role,
                        m.sender_type,
                        CASE WHEN m.role = 'user' THEN s.user_id ELSE NULL END,
                        m.channel, m.request_id, m.content, m.matched_scene_id,
                        m.memory_eligible, m.created_at
                    FROM messages_legacy_key m
                    LEFT JOIN sessions s ON s.id = m.session_key
                """))
                connection.execute(text("DROP TABLE messages_legacy_key"))
            connection.execute(text("DROP TABLE sessions_legacy_key"))
            connection.execute(text(
                "CREATE INDEX ix_sessions_user_bot ON sessions (user_id, chatbot_id)"
            ))
        print("Rebuilt sessions/messages with 512-character session keys")
    finally:
        connection.execute(text("PRAGMA legacy_alter_table=OFF"))
        connection.execute(text("PRAGMA foreign_keys=ON"))
        connection.close()


def _widen_standalone_session_columns(engine) -> None:
    """SQLite cannot alter VARCHAR length; rebuild small dependent tables if needed."""
    targets = {
        "handoff_queue": ("session_id", """
            CREATE TABLE handoff_queue (
                id VARCHAR(32) NOT NULL PRIMARY KEY,
                bot_id VARCHAR(32) NOT NULL,
                workspace_id VARCHAR(32) NOT NULL,
                user_id VARCHAR(200) NOT NULL,
                session_id VARCHAR(200) NOT NULL,
                status VARCHAR(20), priority INTEGER,
                estimated_wait_seconds INTEGER, max_queue_seconds INTEGER,
                assigned_to VARCHAR(32), summary_json JSON, reason VARCHAR(50),
                created_at DATETIME, expires_at DATETIME, resolved_at DATETIME
            )
        """),
    }
    tables = _runtime_table_names(engine)
    for table, (column, create_sql) in targets.items():
        if table not in tables:
            continue
        columns = {c["name"]: c for c in inspect(engine).get_columns(table)}
        width = getattr(columns.get(column, {}).get("type"), "length", None)
        if (width or 0) >= 200:
            continue
        connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
        try:
            connection.execute(text("PRAGMA foreign_keys=OFF"))
            connection.execute(text("PRAGMA legacy_alter_table=ON"))
            connection.commit()
            with connection.begin():
                connection.execute(text(f"ALTER TABLE {table} RENAME TO {table}_narrow"))
                connection.execute(text(create_sql))
                names = ", ".join(columns)
                connection.execute(text(
                    f"INSERT INTO {table} ({names}) SELECT {names} FROM {table}_narrow"
                ))
                connection.execute(text(f"DROP TABLE {table}_narrow"))
                connection.execute(text(
                    f"CREATE INDEX ix_handoff_queue_status ON {table} (bot_id, status)"
                ))
            print(f"Widened {table}.{column}")
        finally:
            connection.execute(text("PRAGMA legacy_alter_table=OFF"))
            connection.execute(text("PRAGMA foreign_keys=ON"))
            connection.close()


def migrate_runtime_data(engine) -> None:
    """Idempotently evolve chat runtime tables and backfill stable identities."""
    _add_missing_columns(engine, "sessions", {
        "user_turn_count": "INTEGER NOT NULL DEFAULT 0",
        "last_extracted_turn": "INTEGER NOT NULL DEFAULT 0",
        "channel": "VARCHAR(20) NOT NULL DEFAULT 'web'",
    })
    _add_missing_columns(engine, "messages", {
        "public_id": "VARCHAR(32)",
        "bot_id": "VARCHAR(32)",
        "sender_type": "VARCHAR(20) NOT NULL DEFAULT 'user'",
        "sender_id": "VARCHAR(200)",
        "channel": "VARCHAR(20) NOT NULL DEFAULT 'web'",
        "request_id": "VARCHAR(32)",
        "memory_eligible": "BOOLEAN NOT NULL DEFAULT 1",
    })
    _rebuild_runtime_key_columns(engine)
    _widen_standalone_session_columns(engine)

    if "messages" in _runtime_table_names(engine):
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE messages SET sender_type='bot' "
                "WHERE role != 'user' AND sender_type='user'"
            ))
            rows = conn.execute(text(
                "SELECT id, public_id, session_key, role, sender_type FROM messages "
                "WHERE public_id IS NULL OR public_id = '' OR bot_id IS NULL "
                "OR sender_type IS NULL OR sender_type = ''"
            )).mappings().all()
            for row in rows:
                public_id = row["public_id"] or uuid.uuid4().hex
                sender_type = row["sender_type"] or ("user" if row["role"] == "user" else "bot")
                conn.execute(text("""
                    UPDATE messages
                    SET public_id=:public_id, sender_type=:sender_type,
                        bot_id=COALESCE(bot_id, (SELECT chatbot_id FROM sessions WHERE id=:session_key))
                    WHERE id=:id
                """), {
                    "id": row["id"], "public_id": public_id,
                    "sender_type": sender_type, "session_key": row["session_key"],
                })
            duplicate_ids = conn.execute(text(
                "SELECT public_id FROM messages GROUP BY public_id HAVING COUNT(*) > 1"
            )).mappings().all()
            for row in duplicate_ids:
                conn.execute(text(
                    "UPDATE messages SET public_id=:new WHERE public_id=:old AND id NOT IN "
                    "(SELECT MIN(id) FROM messages WHERE public_id=:old)"
                ), {"new": uuid.uuid4().hex, "old": row["public_id"]})
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_messages_public_id ON messages (public_id)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_messages_session_created "
                "ON messages (session_key, created_at)"
            ))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_messages_bot_id ON messages (bot_id)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_messages_request_id ON messages (request_id)"))

    _add_missing_columns(engine, "long_term_memory", {
        "fingerprint": "VARCHAR(64)",
        "source_request_id": "VARCHAR(32)",
    })
    if "long_term_memory" in _runtime_table_names(engine):
        from src.memory.long_term import normalize_fact

        with engine.begin() as conn:
            rows = conn.execute(text(
                "SELECT id, content FROM long_term_memory "
                "WHERE fingerprint IS NULL OR fingerprint = ''"
            )).mappings().all()
            for row in rows:
                conn.execute(text(
                    "UPDATE long_term_memory SET fingerprint=:fp WHERE id=:id"
                ), {"fp": normalize_fact(row["content"]), "id": row["id"]})
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_long_term_memory_user_bot "
                "ON long_term_memory (user_id, chatbot_id)"
            ))

    if "sessions" in _runtime_table_names(engine):
        with engine.begin() as conn:
            conn.execute(text("""
                UPDATE sessions SET user_turn_count = (
                    SELECT COUNT(*) FROM messages
                    WHERE messages.session_key = sessions.id AND messages.role = 'user'
                )
                WHERE user_turn_count = 0
            """))

    with engine.begin() as conn:
        for table in ("events", "request_logs"):
            if table in _runtime_table_names(engine):
                width = conn.execute(text(
                    "SELECT COUNT(*) FROM pragma_table_info(:table) "
                    "WHERE name='session_id' AND COALESCE(type, '') LIKE '%(64)%'"
                ), {"table": table}).scalar()
                if width:
                    print(f"Note: {table}.session_id remains a legacy narrow SQLite column; "
                          "SQLite does not enforce its length limit")


def run_migration():
    engine = init_db()
    _ensure_columns(engine)
    migrate_runtime_data(engine)
    session = next(get_db_session())
    try:
        ws = session.query(WorkspaceModel).first()
        if not ws:
            ws = WorkspaceModel(name="default")
            session.add(ws)
            session.flush()
            print(f"Created default workspace: {ws.id}")

        admin = session.query(UserModel).filter_by(email="admin@chatbot.local").first()
        if not admin:
            admin = UserModel(
                email="admin@chatbot.local",
                password_hash=hash_password("admin123"),
                workspace_id=ws.id,
                role="owner",
            )
            session.add(admin)
            print("Created default admin: admin@chatbot.local / admin123")

        for model in [ChatbotModel, LLMModel, KnowledgeBaseModel, RagDocumentModel]:
            for row in session.query(model).filter_by(workspace_id=None).all():
                row.workspace_id = ws.id
                print(f"Migrated {model.__tablename__} '{getattr(row, 'name', row.id)}'")

        for bot in session.query(ChatbotModel).all():
            if bot.draft_config_json is None:
                bot.draft_config_json = bot.config or {}
            version = None
            if not bot.published_version_id:
                version = BotVersionModel(
                    bot_id=bot.id,
                    workspace_id=bot.workspace_id,
                    version_no=1,
                    config_json=bot.config or {},
                    scenes_json=[
                        {
                            "id": s.id, "name": s.name, "description": s.description,
                            "system_prompt": s.system_prompt,
                            "task_type": s.task_type or "chat",
                            "llm_model_id": s.llm_model_id, "kb_id": s.kb_id,
                            "is_fallback": s.is_fallback,
                        }
                        for s in bot.scenes
                    ],
                    change_note="initial migration",
                    created_by=admin.id if admin else None,
                )
                session.add(version)
                session.flush()
                bot.published_version_id = version.id

            if bot.publish_status == "published" and not bot.current_release_id:
                release = BotReleaseModel(
                    bot_id=bot.id,
                    workspace_id=bot.workspace_id,
                    version_id=version.id if version else bot.published_version_id,
                    released_by=admin.id if admin else None,
                    is_current=True,
                    status="published",
                )
                session.add(release)
                session.flush()
                bot.current_release_id = release.id

        cleaned = 0
        for version in session.query(BotVersionModel).all():
            scenes = version.scenes_json or []
            if any(isinstance(s, dict) and "keywords" in s for s in scenes):
                version.scenes_json = [
                    {k: v for k, v in s.items() if k != "keywords"} if isinstance(s, dict) else s
                    for s in scenes
                ]
                cleaned += 1
        if cleaned:
            print(f"Removed keywords from {cleaned} version snapshots")

        session.commit()
        print("Migration complete.")
    finally:
        session.close()


if __name__ == "__main__":
    run_migration()
