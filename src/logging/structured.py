"""Structured request logging: persist to log/ by date + DB."""
from __future__ import annotations

import json
import uuid
from datetime import datetime

from src.config.settings import LOG_DIR
from src.storage.models import get_db_session, RequestLogModel, EventModel


def log_request(
    chatbot_id: str,
    user_id: str,
    session_id: str,
    matched_scene_id: str | None,
    status: str,
    latency_ms: int,
    event_category: str | None = None,
    version_id: str | None = None,
    experiment_id: str | None = None,
    model_id: str | None = None,
    tool_calls: list | None = None,
    rag_sources: list | None = None,
    request_id: str | None = None,
) -> str:
    """Log a completed request. Returns request_id."""
    request_id = request_id or uuid.uuid4().hex
    now = datetime.utcnow()

    session = next(get_db_session())
    try:
        log = RequestLogModel(
            request_id=request_id,
            chatbot_id=chatbot_id,
            user_id=user_id,
            session_id=session_id,
            matched_scene_id=matched_scene_id,
            status=status,
            latency_ms=latency_ms,
            event_category=event_category,
            version_id=version_id,
            experiment_id=experiment_id,
            model_id=model_id,
            tool_calls_json=tool_calls or [],
            rag_sources_json=rag_sources or [],
        )
        session.add(log)
        session.commit()
    finally:
        session.close()

    _write_log_file(
        request_id, chatbot_id, user_id, session_id, matched_scene_id,
        status, latency_ms, event_category, now,
        version_id, experiment_id, model_id, tool_calls or [], rag_sources or [],
    )
    return request_id


def log_event(
    request_id: str | None,
    chatbot_id: str | None,
    user_id: str | None,
    session_id: str | None,
    event_type: str,
    detail: dict | None = None,
):
    session = next(get_db_session())
    try:
        evt = EventModel(
            request_id=request_id,
            chatbot_id=chatbot_id,
            user_id=user_id,
            session_id=session_id,
            event_type=event_type,
            detail=detail or {},
        )
        session.add(evt)
        session.commit()
    finally:
        session.close()


def _write_log_file(request_id, chatbot_id, user_id, session_id,
                     matched_scene_id, status, latency_ms, event_category, now,
                     version_id=None, experiment_id=None, model_id=None,
                     tool_calls=None, rag_sources=None):
    date_str = now.strftime("%Y-%m-%d")
    date_dir = LOG_DIR / date_str
    date_dir.mkdir(parents=True, exist_ok=True)
    file_path = date_dir / f"{request_id}.json"
    record = {
        "request_id": request_id,
        "timestamp": now.isoformat(),
        "chatbot_id": chatbot_id,
        "user_id": user_id,
        "session_id": session_id,
        "matched_scene_id": matched_scene_id,
        "status": status,
        "latency_ms": latency_ms,
        "event_category": event_category,
        "version_id": version_id,
        "experiment_id": experiment_id,
        "model_id": model_id,
        "tool_calls": tool_calls,
        "rag_sources": rag_sources,
    }
    file_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
