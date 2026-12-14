"""Human handoff queue operations."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy.orm import Session

from src.storage.models import (
    HandoffQueueModel, ChatbotModel, UserModel,
)


def enqueue_handoff(
    session: Session,
    bot_id: str,
    user_id: str,
    session_id: str,
    reason: str,
    config: dict,
    summary: dict,
) -> dict:
    existing = (
        session.query(HandoffQueueModel)
        .filter_by(bot_id=bot_id, user_id=user_id, session_id=session_id, status="pending")
        .first()
    )
    if existing:
        return {"id": existing.id, "status": existing.status, "queue": existing}

    bot = session.query(ChatbotModel).filter_by(id=bot_id).first()
    wait = int(config.get("handoff_wait_time", 60) or 60)
    max_wait = int(config.get("max_queue_seconds", wait * 5) or wait * 5)
    record = HandoffQueueModel(
        id=uuid.uuid4().hex,
        bot_id=bot_id,
        workspace_id=bot.workspace_id if bot else None,
        user_id=user_id,
        session_id=session_id,
        status="pending",
        priority=int(config.get("handoff_priority", 0) or 0),
        estimated_wait_seconds=wait,
        max_queue_seconds=max_wait,
        reason=reason,
        summary_json=summary or {},
        expires_at=datetime.utcnow() + timedelta(seconds=max_wait),
    )
    session.add(record)
    session.flush()
    return {"id": record.id, "status": record.status, "queue": record}


def get_active_queue_for_session(
    session: Session,
    bot_id: str,
    user_id: str,
    session_id: str,
) -> tuple[HandoffQueueModel | None, HandoffQueueModel | None]:
    """Return (active queue, just-expired queue) for one conversation.

    Pending expiry is lazy. Assigned conversations are deliberately not expired
    by the pending queue timeout.
    """
    item = (
        session.query(HandoffQueueModel)
        .filter(
            HandoffQueueModel.bot_id == bot_id,
            HandoffQueueModel.user_id == user_id,
            HandoffQueueModel.session_id == session_id,
            HandoffQueueModel.status.in_(("pending", "assigned")),
        )
        .order_by(HandoffQueueModel.created_at.desc())
        .first()
    )
    if item and item.status == "pending" and item.expires_at and item.expires_at < datetime.utcnow():
        item.status = "expired"
        item.resolved_at = datetime.utcnow()
        session.commit()
        return None, item
    return item, None


def list_queue(session: Session, bot_id: str | None, workspace_id: str, status: str | None = None) -> list[dict]:
    q = session.query(HandoffQueueModel).filter_by(workspace_id=workspace_id)
    if bot_id:
        q = q.filter_by(bot_id=bot_id)
    if status:
        q = q.filter_by(status=status)
    rows = q.order_by(HandoffQueueModel.created_at.asc()).all()
    return [serialize_queue(r) for r in rows]


def serialize_queue(r: HandoffQueueModel) -> dict:
    return {
        "id": r.id,
        "bot_id": r.bot_id,
        "user_id": r.user_id,
        "session_id": r.session_id,
        "status": r.status,
        "priority": r.priority,
        "estimated_wait_seconds": r.estimated_wait_seconds,
        "max_queue_seconds": r.max_queue_seconds,
        "assigned_to": r.assigned_to,
        "reason": r.reason,
        "summary": r.summary_json or {},
        "created_at": str(r.created_at),
        "expires_at": str(r.expires_at) if r.expires_at else None,
    }


def take_queue_item(session: Session, queue_id: str, user: UserModel) -> dict:
    item = session.query(HandoffQueueModel).filter_by(id=queue_id).first()
    if not item:
        raise HTTPException(404, "Handoff item not found")
    if item.workspace_id != user.workspace_id:
        raise HTTPException(403, "Not your workspace")
    if item.status not in ("pending", "assigned"):
        raise HTTPException(400, f"Cannot take over item in status {item.status}")
    item.status = "assigned"
    item.assigned_to = user.id
    session.commit()
    return serialize_queue(item)


def resolve_queue_item(session: Session, queue_id: str, user: UserModel) -> dict:
    item = session.query(HandoffQueueModel).filter_by(id=queue_id).first()
    if not item:
        raise HTTPException(404, "Handoff item not found")
    if item.workspace_id != user.workspace_id:
        raise HTTPException(403, "Not your workspace")
    item.status = "resolved"
    item.resolved_at = datetime.utcnow()
    session.commit()
    return serialize_queue(item)


def expire_stale(session: Session) -> int:
    now = datetime.utcnow()
    stale = (
        session.query(HandoffQueueModel)
        .filter(HandoffQueueModel.status == "pending", HandoffQueueModel.expires_at < now)
        .all()
    )
    for item in stale:
        item.status = "expired"
    session.commit()
    return len(stale)
