"""SQLAlchemy ORM models for all metadata tables (multi-tenant + release layer)."""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Column, String, Text, Integer, Boolean, DateTime, ForeignKey, JSON,
    create_engine, Index, inspect, text,
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

from src.config.settings import DB_PATH

Base = declarative_base()


def _uuid() -> str:
    return uuid.uuid4().hex


# ---- Multi-tenant tables ----

class WorkspaceModel(Base):
    __tablename__ = "workspaces"
    id = Column(String(32), primary_key=True, default=_uuid)
    name = Column(String(200), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    users = relationship("UserModel", back_populates="workspace")


class UserModel(Base):
    __tablename__ = "users"
    id = Column(String(32), primary_key=True, default=_uuid)
    email = Column(String(200), unique=True, nullable=False)
    password_hash = Column(String(500), nullable=False)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    role = Column(String(20), default="member")  # owner | admin | member
    created_at = Column(DateTime, default=datetime.utcnow)

    workspace = relationship("WorkspaceModel", back_populates="users")


class ApiKeyModel(Base):
    __tablename__ = "api_keys"
    id = Column(String(32), primary_key=True, default=_uuid)
    bot_id = Column(String(32), ForeignKey("chatbots.id", ondelete="CASCADE"), nullable=False)
    key_hash = Column(String(500), nullable=False, unique=True)
    name = Column(String(200), default="default")
    created_at = Column(DateTime, default=datetime.utcnow)
    last_used_at = Column(DateTime, nullable=True)


# ---- Bot management ----

class ChatbotModel(Base):
    __tablename__ = "chatbots"
    id = Column(String(32), primary_key=True, default=_uuid)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    name = Column(String(200), nullable=False)
    slug = Column(String(200), nullable=True)
    description = Column(Text, default="")
    publish_status = Column(String(20), default="draft")  # draft | published | offline
    config = Column(JSON, default=dict)  # published configuration
    draft_config_json = Column(JSON, default=dict)
    published_version_id = Column(String(32), nullable=True)
    current_release_id = Column(String(32), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    config_version = Column(Integer, default=1)  # legacy cache key

    scenes = relationship("SceneModel", back_populates="chatbot", cascade="all, delete-orphan")


class SceneModel(Base):
    __tablename__ = "scenes"
    id = Column(String(32), primary_key=True, default=_uuid)
    chatbot_id = Column(String(32), ForeignKey("chatbots.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(200), nullable=False)
    description = Column(Text, default="")
    system_prompt = Column(Text, default="")
    task_type = Column(String(16), default="chat", nullable=False)  # chat | rag
    llm_model_id = Column(String(32), ForeignKey("llm_models.id"), nullable=True)
    kb_id = Column(String(32), ForeignKey("knowledge_bases.id"), nullable=True)
    is_fallback = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    chatbot = relationship("ChatbotModel", back_populates="scenes")


class LLMModel(Base):
    __tablename__ = "llm_models"
    id = Column(String(32), primary_key=True, default=_uuid)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    name = Column(String(200), nullable=False)
    model_type = Column(String(20), default="llm", nullable=False)  # llm | embedding | rerank
    supports_vision = Column(Boolean, default=False, nullable=False)  # only meaningful for llm
    enabled = Column(Boolean, default=True, nullable=False)
    base_url = Column(String(500), nullable=False)
    model_name = Column(String(200), nullable=False)
    api_key_encrypted = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (Index("ix_llm_models_ws_name", "workspace_id", "name"),)


class KnowledgeBaseModel(Base):
    __tablename__ = "knowledge_bases"
    id = Column(String(32), primary_key=True, default=_uuid)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    name = Column(String(200), nullable=False)
    description = Column(Text, default="")
    access_scope = Column(JSON, default=lambda: {"type": "all", "values": []})
    rag_config_json = Column(JSON, default=lambda: {
        "preset": "standard",
        "chunk_size": 500,
        "chunk_overlap": 50,
        "top_k": 5,
    })
    is_enabled = Column(Boolean, default=True, nullable=False)  # 停用后索引保留但召回不可用
    created_at = Column(DateTime, default=datetime.utcnow)


# ---- Version / release / AB ----

class BotVersionModel(Base):
    __tablename__ = "bot_versions"
    id = Column(String(32), primary_key=True, default=_uuid)
    bot_id = Column(String(32), ForeignKey("chatbots.id", ondelete="CASCADE"), nullable=False)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    version_no = Column(Integer, nullable=False)
    config_json = Column(JSON, default=dict)
    scenes_json = Column(JSON, default=list)
    change_note = Column(Text, default="")
    created_by = Column(String(32), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (Index("ix_bot_versions_bot_no", "bot_id", "version_no"),)


class BotReleaseModel(Base):
    __tablename__ = "bot_releases"
    id = Column(String(32), primary_key=True, default=_uuid)
    bot_id = Column(String(32), ForeignKey("chatbots.id", ondelete="CASCADE"), nullable=False)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    version_id = Column(String(32), ForeignKey("bot_versions.id"), nullable=False)
    status = Column(String(20), default="published")  # published | offline | rolled_back
    released_by = Column(String(32), nullable=True)
    published_at = Column(DateTime, default=datetime.utcnow)
    is_current = Column(Boolean, default=True)
    __table_args__ = (Index("ix_bot_releases_bot_status", "bot_id", "status"),)


class AbExperimentModel(Base):
    __tablename__ = "ab_experiments"
    id = Column(String(32), primary_key=True, default=_uuid)
    bot_id = Column(String(32), ForeignKey("chatbots.id", ondelete="CASCADE"), nullable=False)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    name = Column(String(200), default="default")
    version_a_id = Column(String(32), ForeignKey("bot_versions.id"), nullable=False)
    version_b_id = Column(String(32), ForeignKey("bot_versions.id"), nullable=False)
    traffic_a = Column(Integer, default=90)
    split_by = Column(String(30), default="user_id")
    status = Column(String(20), default="draft")  # draft | running | paused | stopped
    winner_version_id = Column(String(32), nullable=True)
    created_by = Column(String(32), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    started_at = Column(DateTime, nullable=True)
    stopped_at = Column(DateTime, nullable=True)


# ---- Tools ----

class ToolModel(Base):
    __tablename__ = "tools"
    id = Column(String(32), primary_key=True, default=_uuid)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    name = Column(String(200), nullable=False)
    description = Column(Text, default="")
    tool_type = Column(String(30), default="http")  # http | builtin | custom
    endpoint = Column(String(500), nullable=True)
    method = Column(String(10), default="GET")
    headers_json = Column(JSON, default=dict)
    params_schema_json = Column(JSON, default=dict)
    created_by = Column(String(32), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (Index("ix_tools_ws_name", "workspace_id", "name"),)


class MCPServerModel(Base):
    __tablename__ = "mcp_servers"
    id = Column(String(32), primary_key=True, default=_uuid)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    name = Column(String(200), nullable=False)
    transport = Column(String(20), default="sse")  # sse | http | stdio
    endpoint = Column(String(500), nullable=True)
    command = Column(String(500), nullable=True)
    headers_json = Column(JSON, default=dict)
    enabled = Column(Boolean, default=True)
    description = Column(Text, default="")
    created_by = Column(String(32), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class SceneToolModel(Base):
    __tablename__ = "scene_tools"
    id = Column(String(32), primary_key=True, default=_uuid)
    scene_id = Column(String(32), ForeignKey("scenes.id", ondelete="CASCADE"), nullable=False)
    tool_id = Column(String(32), ForeignKey("tools.id", ondelete="CASCADE"), nullable=False)
    enabled = Column(Boolean, default=True)
    params_json = Column(JSON, default=dict)
    permission_scope_json = Column(JSON, default=lambda: {"type": "all", "values": []})
    failure_policy_json = Column(JSON, default=dict)
    __table_args__ = (Index("ix_scene_tools_scene", "scene_id"),)


# ---- Handoff queue ----

class HandoffQueueModel(Base):
    __tablename__ = "handoff_queue"
    id = Column(String(32), primary_key=True, default=_uuid)
    bot_id = Column(String(32), ForeignKey("chatbots.id", ondelete="CASCADE"), nullable=False)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    user_id = Column(String(200), nullable=False)
    session_id = Column(String(200), nullable=False)
    status = Column(String(20), default="pending")  # pending | assigned | resolved | expired
    priority = Column(Integer, default=0)
    estimated_wait_seconds = Column(Integer, default=60)
    max_queue_seconds = Column(Integer, default=300)
    assigned_to = Column(String(32), nullable=True)
    summary_json = Column(JSON, default=dict)
    reason = Column(String(50), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=True)
    resolved_at = Column(DateTime, nullable=True)
    __table_args__ = (Index("ix_handoff_queue_status", "bot_id", "status"),)


# ---- RAG operations ----

class RagDocumentModel(Base):
    __tablename__ = "rag_documents"
    id = Column(String(32), primary_key=True, default=_uuid)
    kb_id = Column(String(32), ForeignKey("knowledge_bases.id", ondelete="CASCADE"), nullable=False)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    name = Column(String(300), nullable=False)
    file_path = Column(String(500), nullable=False)
    format = Column(String(20), nullable=False)
    size = Column(Integer, default=0)
    status = Column(String(20), default="queued")  # queued|parsing|embedding|indexing|completed|failed
    chunk_count = Column(Integer, default=0)
    preset = Column(String(30), default="standard")
    error = Column(Text, nullable=True)
    is_enabled = Column(Boolean, default=True, nullable=False)  # 停用后索引保留但召回不纳入
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    __table_args__ = (Index("ix_rag_documents_kb", "kb_id", "status"),)


class SensitiveWordCollectionModel(Base):
    __tablename__ = "sensitive_word_collections"
    id = Column(String(32), primary_key=True, default=_uuid)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    name = Column(String(100), nullable=False)
    words = Column(JSON, default=list)  # list[str], managed in workspace settings
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class RagIndexJobModel(Base):
    __tablename__ = "rag_index_jobs"
    id = Column(String(32), primary_key=True, default=_uuid)
    kb_id = Column(String(32), ForeignKey("knowledge_bases.id", ondelete="CASCADE"), nullable=False)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    doc_id = Column(String(32), nullable=True)
    action = Column(String(30), default="import")
    status = Column(String(20), default="queued")
    progress = Column(Integer, default=0)
    preset = Column(String(30), default="standard")
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ---- Governance ----

class AuditLogModel(Base):
    __tablename__ = "audit_logs"
    id = Column(String(32), primary_key=True, default=_uuid)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    actor_id = Column(String(32), nullable=True)
    action = Column(String(80), nullable=False)
    resource_type = Column(String(50), nullable=False)
    resource_id = Column(String(32), nullable=True)
    detail_json = Column(JSON, default=dict)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class TestCaseModel(Base):
    __tablename__ = "test_cases"
    id = Column(String(32), primary_key=True, default=_uuid)
    bot_id = Column(String(32), ForeignKey("chatbots.id", ondelete="CASCADE"), nullable=False)
    workspace_id = Column(String(32), ForeignKey("workspaces.id"), nullable=False)
    name = Column(String(200), nullable=False)
    message = Column(Text, nullable=False)
    expected_scene = Column(String(200), nullable=True)
    enabled = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)


# ---- Runtime data ----

class SessionModel(Base):
    __tablename__ = "sessions"
    id = Column(String(512), primary_key=True)
    user_id = Column(String(200), nullable=False)
    session_id = Column(Text, nullable=False)
    chatbot_id = Column(String(32), ForeignKey("chatbots.id"), nullable=False)
    user_turn_count = Column(Integer, default=0, nullable=False)
    last_extracted_turn = Column(Integer, default=0, nullable=False)
    channel = Column(String(20), default="web", nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (Index("ix_sessions_user_bot", "user_id", "chatbot_id"),)


class MessageModel(Base):
    __tablename__ = "messages"
    id = Column(String(32), primary_key=True, default=_uuid)
    public_id = Column(String(32), unique=True, default=_uuid, nullable=False)
    bot_id = Column(String(32), nullable=True, index=True)
    session_key = Column(String(512), ForeignKey("sessions.id"), nullable=False)
    role = Column(String(20), nullable=False)
    sender_type = Column(String(20), default="user", nullable=False)  # user | bot | agent | system
    sender_id = Column(String(200), nullable=True)
    channel = Column(String(20), default="web", nullable=False)
    request_id = Column(String(32), nullable=True, index=True)
    content = Column(Text, nullable=False)
    matched_scene_id = Column(String(32), nullable=True)
    memory_eligible = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (Index("ix_messages_session_created", "session_key", "created_at"),)


class LongTermMemoryModel(Base):
    __tablename__ = "long_term_memory"
    id = Column(String(32), primary_key=True, default=_uuid)
    user_id = Column(String(200), nullable=False, index=True)
    chatbot_id = Column(String(32), nullable=False)
    content = Column(Text, nullable=False)
    fingerprint = Column(String(64), nullable=True)
    source_request_id = Column(String(32), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (
        Index("ix_long_term_memory_user_bot", "user_id", "chatbot_id"),
        Index("uq_long_term_memory_fingerprint", "user_id", "chatbot_id", "fingerprint", unique=True),
    )


class FeedbackModel(Base):
    __tablename__ = "feedback"
    id = Column(String(32), primary_key=True, default=_uuid)
    message_id = Column(String(32), nullable=False, index=True)
    user_id = Column(String(200), nullable=False)
    session_key = Column(String(512), nullable=False)
    rating = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class EventModel(Base):
    __tablename__ = "events"
    id = Column(String(32), primary_key=True, default=_uuid)
    request_id = Column(String(32), nullable=True, index=True)
    chatbot_id = Column(String(32), nullable=True)
    user_id = Column(String(200), nullable=True)
    session_id = Column(String(512), nullable=True)
    event_type = Column(String(50), nullable=False)
    detail = Column(JSON, default=dict)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    __table_args__ = (Index("ix_events_bot_type", "chatbot_id", "event_type"),)


class RequestLogModel(Base):
    __tablename__ = "request_logs"
    id = Column(String(32), primary_key=True, default=_uuid)
    request_id = Column(String(32), unique=True, nullable=False)
    chatbot_id = Column(String(32), nullable=False)
    user_id = Column(String(200), nullable=False)
    session_id = Column(String(512), nullable=False)
    matched_scene_id = Column(String(32), nullable=True)
    status = Column(String(30), nullable=False)
    latency_ms = Column(Integer, default=0)
    event_category = Column(String(50), nullable=True)
    version_id = Column(String(32), nullable=True, index=True)
    experiment_id = Column(String(32), nullable=True)
    model_id = Column(String(32), nullable=True)
    tool_calls_json = Column(JSON, default=list)
    rag_sources_json = Column(JSON, default=list)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


# ---- Database setup ----

_engine = None
_SessionLocal = None


def get_engine():
    global _engine
    if _engine is None:
        _engine = create_engine(
            f"sqlite:///{DB_PATH}",
            echo=False,
            connect_args={"check_same_thread": False},
        )
    return _engine


def _ensure_runtime_columns(engine):
    """Add columns introduced by newer releases to an existing SQLite database."""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    if "chatbots" in tables:
        existing = {c["name"] for c in inspector.get_columns("chatbots")}
        for name, ddl in {
            "draft_config_json": "TEXT",
            "published_version_id": "VARCHAR(32)",
            "current_release_id": "VARCHAR(32)",
        }.items():
            if name not in existing:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE chatbots ADD COLUMN {name} {ddl}"))

    if "request_logs" in tables:
        existing = {c["name"] for c in inspector.get_columns("request_logs")}
        for name, ddl in {
            "version_id": "VARCHAR(32)",
            "experiment_id": "VARCHAR(32)",
            "model_id": "VARCHAR(32)",
            "tool_calls_json": "TEXT",
            "rag_sources_json": "TEXT",
        }.items():
            if name not in existing:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE request_logs ADD COLUMN {name} {ddl}"))

    if "sessions" in tables:
        existing = {c["name"] for c in inspector.get_columns("sessions")}
        for name, ddl in {
            "user_turn_count": "INTEGER NOT NULL DEFAULT 0",
            "last_extracted_turn": "INTEGER NOT NULL DEFAULT 0",
            "channel": "VARCHAR(20) NOT NULL DEFAULT 'web'",
        }.items():
            if name not in existing:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE sessions ADD COLUMN {name} {ddl}"))

    if "messages" in tables:
        existing = {c["name"] for c in inspector.get_columns("messages")}
        for name, ddl in {
            "public_id": "VARCHAR(32)",
            "bot_id": "VARCHAR(32)",
            "sender_type": "VARCHAR(20) NOT NULL DEFAULT 'user'",
            "sender_id": "VARCHAR(200)",
            "channel": "VARCHAR(20) NOT NULL DEFAULT 'web'",
            "request_id": "VARCHAR(32)",
            "memory_eligible": "BOOLEAN NOT NULL DEFAULT 1",
        }.items():
            if name not in existing:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE messages ADD COLUMN {name} {ddl}"))

    if "long_term_memory" in tables:
        existing = {c["name"] for c in inspector.get_columns("long_term_memory")}
        for name, ddl in {
            "fingerprint": "VARCHAR(64)",
            "source_request_id": "VARCHAR(32)",
        }.items():
            if name not in existing:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE long_term_memory ADD COLUMN {name} {ddl}"))

    if "knowledge_bases" in tables:
        existing = {c["name"] for c in inspector.get_columns("knowledge_bases")}
        if "is_enabled" not in existing:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE knowledge_bases ADD COLUMN is_enabled BOOLEAN DEFAULT 1"))

    if "rag_documents" in tables:
        existing = {c["name"] for c in inspector.get_columns("rag_documents")}
        if "is_enabled" not in existing:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE rag_documents ADD COLUMN is_enabled BOOLEAN DEFAULT 1"))


def init_db():
    """Create all tables and add newly introduced columns. Idempotent."""
    engine = get_engine()
    Base.metadata.create_all(engine)
    _ensure_runtime_columns(engine)
    return engine


def get_session_factory():
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(bind=get_engine(), expire_on_commit=False)
    return _SessionLocal


def get_db_session():
    """Context-managed session for use in services."""
    factory = get_session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
