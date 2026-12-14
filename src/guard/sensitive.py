"""Sensitive content guard: word library + input/output trigger policies."""
from __future__ import annotations

import re
from src.engine.state import WorkflowState
from src.storage.models import get_db_session, ChatbotModel


def _resolve_collection_words(session, workspace_id: str, collection_ids: list[str]) -> list[str]:
    """Resolve referenced sensitive word collections into a flat word list."""
    if not collection_ids:
        return []
    from src.storage.models import SensitiveWordCollectionModel
    rows = (
        session.query(SensitiveWordCollectionModel)
        .filter(
            SensitiveWordCollectionModel.workspace_id == workspace_id,
            SensitiveWordCollectionModel.id.in_(collection_ids),
        )
        .all()
    )
    words: list[str] = []
    for row in rows:
        for w in row.words or []:
            w = str(w).strip()
            if w and w not in words:
                words.append(w)
    return words


def _get_words(chatbot_id: str | None) -> list[str]:
    """Get sensitive words: global defaults + referenced collections + bot override."""
    if chatbot_id:
        session = next(get_db_session())
        try:
            bot = session.query(ChatbotModel).filter_by(id=chatbot_id).first()
            if bot and bot.config:
                words: list[str] = []
                for w in _resolve_collection_words(
                    session, bot.workspace_id, bot.config.get("sensitive_word_collection_ids") or []
                ):
                    if w not in words:
                        words.append(w)
                for w in bot.config.get("sensitive_words", []):
                    w = str(w).strip()
                    if w and w not in words:
                        words.append(w)
                if words:
                    return words
        finally:
            session.close()
    return ["暴力", "色情", "赌博", "毒品"]  # global defaults


def _get_policy(state: WorkflowState, side: str) -> str:
    """Get policy for input or output side. Returns: block | mask | pass."""
    bot_id = state.get("bot_id")
    session = next(get_db_session())
    try:
        bot = session.query(ChatbotModel).filter_by(id=bot_id).first()
        if bot and bot.config:
            if side == "input":
                return bot.config.get("sensitive_input_policy", "block")
            else:
                return bot.config.get("sensitive_output_policy", "block")
    finally:
        session.close()
    return "block"


def check_input_sensitive(state: WorkflowState) -> dict:
    """Check input message for sensitive words. Returns {blocked, response, events}."""
    words = _get_words(state.get("bot_id"))
    policy = _get_policy(state, "input")
    msgs = state.get("messages", [])
    message = ""
    if msgs:
        last = msgs[-1]
        message = last.content if hasattr(last, "content") else str(last)

    matched = [w for w in words if w in message]
    if not matched:
        return {"blocked": False, "events": []}

    events = [{
        "type": "sensitive_input",
        "side": "input",
        "matched_words": matched,
        "policy": policy,
    }]

    if policy == "block":
        return {
            "blocked": True,
            "response": "您的消息包含敏感内容，已被拦截。",
            "events": events,
        }
    elif policy == "mask":
        masked = message
        for w in matched:
            masked = masked.replace(w, "***")
        return {"blocked": False, "response": masked, "events": events}
    else:  # pass
        return {"blocked": False, "events": events}


def check_output_sensitive(state: WorkflowState, output: str) -> dict:
    """Check LLM output for sensitive words. Returns {blocked, response, events}."""
    words = _get_words(state.get("bot_id"))
    policy = _get_policy(state, "output")

    matched = [w for w in words if w in output]
    if not matched:
        return {"blocked": False, "events": []}

    events = [{
        "type": "sensitive_output",
        "side": "output",
        "matched_words": matched,
        "policy": policy,
    }]

    if policy == "block":
        return {
            "blocked": True,
            "response": "抱歉，我无法回答这个问题。",
            "events": events,
        }
    elif policy == "mask":
        masked = output
        for w in matched:
            masked = masked.replace(w, "***")
        return {"blocked": False, "response": masked, "events": events}
    else:  # pass through with logging
        return {"blocked": False, "response": output, "events": events}