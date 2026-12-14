"""Idempotent runtime migration against a legacy SQLite schema."""
from sqlalchemy import create_engine, inspect, text

from src.storage.migrate import migrate_runtime_data


def _legacy_engine(path):
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE sessions (
                id VARCHAR(64) PRIMARY KEY,
                user_id VARCHAR(200) NOT NULL,
                session_id VARCHAR(200) NOT NULL,
                chatbot_id VARCHAR(32) NOT NULL,
                created_at DATETIME
            )
        """))
        conn.execute(text("""
            CREATE TABLE messages (
                id VARCHAR(32) PRIMARY KEY,
                session_key VARCHAR(64) NOT NULL,
                role VARCHAR(20) NOT NULL,
                content TEXT NOT NULL,
                matched_scene_id VARCHAR(32),
                created_at DATETIME
            )
        """))
        long_key = "u." + "x" * 300
        conn.execute(text(
            "INSERT INTO sessions (id, user_id, session_id, chatbot_id) "
            "VALUES (:key, 'u', 's', 'bot1')"
        ), {"key": long_key})
        conn.execute(text(
            "INSERT INTO messages (id, session_key, role, content) VALUES "
            "('m1', :key, 'user', 'hello'), ('m2', :key, 'assistant', 'hi')"
        ), {"key": long_key})
    return engine, long_key


def test_legacy_messages_survive_and_migration_is_repeatable(tmp_path):
    engine, long_key = _legacy_engine(tmp_path / "legacy.db")

    migrate_runtime_data(engine)
    migrate_runtime_data(engine)

    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT content, public_id, bot_id, sender_type, channel, memory_eligible "
            "FROM messages ORDER BY id"
        )).mappings().all()
        assert [row["content"] for row in rows] == ["hello", "hi"]
        assert all(row["public_id"] for row in rows)
        assert all(row["bot_id"] == "bot1" for row in rows)
        assert [row["sender_type"] for row in rows] == ["user", "bot"]
        assert all(row["channel"] == "web" for row in rows)
        assert all(row["memory_eligible"] == 1 for row in rows)
        turns = conn.execute(text(
            "SELECT user_turn_count FROM sessions WHERE id=:key"
        ), {"key": long_key}).scalar()
        assert turns == 1

    columns = {c["name"]: c for c in inspect(engine).get_columns("sessions")}
    assert columns["id"]["type"].length == 512
    message_columns = {c["name"]: c for c in inspect(engine).get_columns("messages")}
    assert message_columns["session_key"]["type"].length == 512
