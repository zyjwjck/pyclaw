"""Conversation persistence and bounded short-term model history."""
from __future__ import annotations

from langchain_core.messages import HumanMessage, AIMessage, BaseMessage
from sqlalchemy import text
from sqlalchemy.orm import Session

from src.config.settings import SHORT_TERM_WINDOW
from src.storage.models import get_db_session, SessionModel, MessageModel


def legacy_session_key(user_id: str, session_id: str) -> str:
    return f"{user_id}.{session_id}"


def session_key(bot_id: str, user_id: str, session_id: str) -> str:
    return f"{bot_id}:{legacy_session_key(user_id, session_id)}"


def ensure_session(
    db: Session,
    user_id: str,
    session_id: str,
    chatbot_id: str,
    channel: str = "web",
) -> SessionModel:
    """Get or create a Bot-isolated session while preserving legacy keys."""
    canonical = session_key(chatbot_id, user_id, session_id)
    sess = db.query(SessionModel).filter_by(id=canonical).first()
    if sess:
        if channel:
            sess.channel = channel
        return sess

    legacy = legacy_session_key(user_id, session_id)
    sess = db.query(SessionModel).filter_by(id=legacy).first()
    if sess and sess.chatbot_id == chatbot_id:
        return sess

    sess = SessionModel(
        id=canonical,
        user_id=user_id,
        session_id=session_id,
        chatbot_id=chatbot_id,
        channel=channel,
        user_turn_count=0,
        last_extracted_turn=0,
    )
    db.add(sess)
    db.flush()
    return sess


def add_message(
    db: Session,
    sess: SessionModel,
    role: str,
    content: str,
    matched_scene_id: str | None = None,
    *,
    sender_type: str | None = None,
    sender_id: str | None = None,
    channel: str | None = None,
    request_id: str | None = None,
    memory_eligible: bool = True,
) -> MessageModel:
    message = MessageModel(
        session_key=sess.id,
        bot_id=sess.chatbot_id,
        role=role,
        content=content,
        matched_scene_id=matched_scene_id,
        sender_type=sender_type or ("user" if role == "user" else "bot"),
        sender_id=sender_id,
        channel=channel or sess.channel or "web",
        request_id=request_id,
        memory_eligible=memory_eligible,
    )
    db.add(message)
    db.flush()
    return message


def get_session_messages(
    user_id: str,
    session_id: str,
    chatbot_id: str,
    *,
    enabled: bool = True,
    exclude_public_id: str | None = None,
) -> list[BaseMessage]:
    """Load eligible history only for this Bot, user and session."""
    if not enabled:
        return []
    canonical = session_key(chatbot_id, user_id, session_id)
    legacy = legacy_session_key(user_id, session_id)
    db = next(get_db_session())
    try:
        sess = db.query(SessionModel).filter(
            SessionModel.id.in_([canonical, legacy]),
            SessionModel.chatbot_id == chatbot_id,
        ).order_by(SessionModel.id.desc()).first()
        if not sess:
            return []
        query = db.query(MessageModel).filter_by(
            session_key=sess.id, memory_eligible=True
        )
        if exclude_public_id:
            query = query.filter(MessageModel.public_id != exclude_public_id)
        rows = (
            query.order_by(MessageModel.created_at.desc(), text("rowid DESC"))
            .limit(SHORT_TERM_WINDOW)
            .all()
        )
        rows.reverse()
        result: list[BaseMessage] = []
        for message in rows:
            if message.sender_type == "agent":
                content = f"[人工客服]\n{message.content}"
            else:
                content = message.content
            if message.role == "user":
                result.append(HumanMessage(content=content))
            else:
                result.append(AIMessage(content=content))
        return result
    finally:
        db.close()


def save_message(
    user_id: str,
    session_id: str,
    chatbot_id: str,
    role: str,
    content: str,
    matched_scene_id: str | None = None,
    **kwargs,
) -> str:
    """Persist one message in an independent transaction; return public ID."""
    db = next(get_db_session())
    try:
        sess = ensure_session(
            db, user_id, session_id, chatbot_id,
            channel=kwargs.get("channel", "web"),
        )
        message = add_message(
            db, sess, role, content, matched_scene_id,
            sender_type=kwargs.get("sender_type"),
            sender_id=kwargs.get("sender_id"),
            channel=kwargs.get("channel"),
            request_id=kwargs.get("request_id"),
            memory_eligible=kwargs.get("memory_eligible", True),
        )
        db.commit()
        return message.public_id or message.id
    finally:
        db.close()
