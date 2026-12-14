"""Long-term memory: periodic LLM fact extraction, deduplication and recall."""
from __future__ import annotations

import hashlib
import json
import re

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.storage.models import (
    MessageModel, SessionModel, get_db_session, LongTermMemoryModel,
)


def normalize_fact(content: str) -> str:
    text = re.sub(r"\s+", " ", (content or "").strip().lower())
    text = text.strip(" \t\r\n。.;；!！?？")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def get_long_term_memory(user_id: str, chatbot_id: str) -> str:
    """Load all long-term memory facts for a user in a chatbot context."""
    session = next(get_db_session())
    try:
        facts = (
            session.query(LongTermMemoryModel)
            .filter_by(user_id=user_id, chatbot_id=chatbot_id)
            .order_by(LongTermMemoryModel.created_at.desc())
            .limit(100)
            .all()
        )
        return "\n".join(f"- {fact.content}" for fact in reversed(facts))
    finally:
        session.close()


def parse_facts(content: str) -> list[str]:
    text = (content or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return []
    if isinstance(value, dict):
        value = value.get("facts", value.get("memories", []))
    if not isinstance(value, list):
        return []
    return [
        str(item).strip()[:500]
        for item in value
        if isinstance(item, str) and item.strip()
    ][:10]


def extract_and_save(
    user_id: str,
    chatbot_id: str,
    conversation_summary: str,
    *,
    state: dict | None = None,
    source_request_id: str | None = None,
) -> dict:
    """Extract durable user facts and insert unseen normalized fingerprints."""
    if not conversation_summary.strip():
        return {"status": "skipped", "added": 0}
    state = state or {}
    try:
        from src.engine.llm_caller import resolve_support_model

        client, model, model_id = resolve_support_model(state)
        if client is None:
            return {"status": "skipped", "reason": "no_model", "added": 0}
        prompt = (
            "Extract only durable facts or preferences about the user from this conversation. "
            "Do not store temporary requests, secrets, API keys or assistant speculation. "
            "Return a JSON array of short strings; return [] if there is nothing durable.\n\n"
            f"Conversation:\n{conversation_summary[:12000]}"
        )
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
            max_tokens=400,
        )
        facts = parse_facts(response.choices[0].message.content or "")
    except Exception as exc:
        return {"status": "failed", "error": str(exc)[:500], "added": 0}

    if not facts:
        return {"status": "success", "added": 0, "model_id": model_id}

    session = next(get_db_session())
    added = 0
    try:
        for content in facts:
            fingerprint = normalize_fact(content)
            exists = session.query(LongTermMemoryModel).filter_by(
                user_id=user_id, chatbot_id=chatbot_id, fingerprint=fingerprint,
            ).first()
            if exists:
                continue
            session.add(LongTermMemoryModel(
                user_id=user_id, chatbot_id=chatbot_id, content=content,
                fingerprint=fingerprint, source_request_id=source_request_id,
            ))
            try:
                session.commit()
                added += 1
            except IntegrityError:
                session.rollback()
        return {"status": "success", "added": added, "model_id": model_id}
    finally:
        session.close()


def maybe_extract_for_session(
    session_db: Session,
    sess: SessionModel,
    *,
    state: dict,
    user_id: str,
    chatbot_id: str,
    channel: str,
    request_id: str,
) -> dict | None:
    """Run at most once every N successful bot-handled user turns."""
    config = state.get("_runtime_config") or {}
    if not config.get("long_term_memory_enabled", True):
        return None
    if channel in ("trial", "preview"):
        return {"status": "skipped", "reason": channel}
    every_n = max(1, int(config.get("long_term_memory_every_turns") or 5))
    turn = int(sess.user_turn_count or 0)
    if turn % every_n != 0 or turn <= int(sess.last_extracted_turn or 0):
        return None

    rows = (
        session_db.query(MessageModel)
        .filter(
            MessageModel.session_key == sess.id,
            MessageModel.role.in_(("user", "assistant")),
            MessageModel.memory_eligible.is_(True),
        )
        .order_by(MessageModel.created_at.asc())
        .all()
    )
    start = max(0, int(sess.last_extracted_turn or 0)) * 2
    recent = rows[start:]
    conversation = "\n".join(
        f"{'User' if row.role == 'user' else 'Assistant'}: {row.content}"
        for row in recent[-20:]
    )
    result = extract_and_save(
        user_id, chatbot_id, conversation, state=state, source_request_id=request_id,
    )
    # A missing model or failed extraction leaves the watermark unchanged so a
    # later successful turn can retry the same range.
    if result.get("status") == "success":
        sess.last_extracted_turn = turn
    return result


def clear_user_memory(user_id: str, chatbot_id: str):
    """Delete all long-term memory for a user (privacy control)."""
    session = next(get_db_session())
    try:
        session.query(LongTermMemoryModel).filter_by(
            user_id=user_id, chatbot_id=chatbot_id
        ).delete()
        session.commit()
    finally:
        session.close()
