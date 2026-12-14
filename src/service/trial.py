"""Trial chat: execute draft config without changing the published version."""
from __future__ import annotations

import uuid

from fastapi import HTTPException

from src.storage.models import ChatbotModel, SceneModel, get_db_session


def run_trial(
    bot_id: str,
    user_id: str,
    message: str,
    user_role: str = "member",
    draft_config: dict | None = None,
    draft_scenes: list[dict] | None = None,
    session_id: str | None = None,
) -> dict:
    # Import lazily: app imports this module only inside the trial endpoint.
    from src.service.app import _execute_chat

    session = next(get_db_session())
    try:
        bot = session.query(ChatbotModel).filter_by(id=bot_id).first()
        if not bot:
            raise HTTPException(404, "Chatbot not found")

        config = dict(bot.draft_config_json or bot.config or {})
        if draft_config:
            config.update(draft_config)

        if draft_scenes:
            scenes = list(draft_scenes)
        else:
            scenes = [
                {
                    "id": s.id, "scene_id": s.id, "name": s.name,
                    "description": s.description, "system_prompt": s.system_prompt,
                    "llm_model_id": s.llm_model_id, "kb_id": s.kb_id,
                    "is_fallback": s.is_fallback,
                }
                for s in session.query(SceneModel).filter_by(chatbot_id=bot_id).all()
            ]
        normalized_scenes = []
        for scene in scenes:
            item = dict(scene)
            item.setdefault("scene_id", item.get("id"))
            normalized_scenes.append(item)
        if not normalized_scenes:
            raise HTTPException(400, "No scenes configured")

        return _execute_chat(
            session, bot, config, normalized_scenes,
            f"trial:{user_id}", message, session_id or uuid.uuid4().hex,
            user_role, channel="trial",
        )
    finally:
        session.close()
