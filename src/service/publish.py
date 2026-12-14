"""Publishing management: publish/unpublish, slug generation, public access."""
from __future__ import annotations

import re
import uuid
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy.orm import Session

from src.storage.models import (
    get_db_session, ChatbotModel, SceneModel, ApiKeyModel, UserModel,
)


def _is_ascii_slug(slug: str | None) -> bool:
    """Slug must be pure ASCII words (URL-safe, no Chinese characters)."""
    return bool(slug) and all(ord(ch) < 128 for ch in slug)


def _generate_slug(name: str, bot_id: str) -> str:
    """Generate URL-friendly slug from chatbot name.

    Only ASCII word characters survive; pure-Chinese names yield nothing,
    so we fall back to the chatbot id for a stable, unique, URL-safe address.
    """
    slug = re.sub(r"[^a-z0-9-]", "-", name.strip().lower())
    slug = re.sub(r"-+", "-", slug).strip("-")
    return slug or bot_id


def publish_bot(bot_id: str, user_id: str) -> dict:
    """Publish a chatbot: set status to published, generate slug."""
    session = next(get_db_session())
    try:
        bot = session.query(ChatbotModel).filter_by(id=bot_id).first()
        if not bot:
            raise HTTPException(404, "Chatbot not found")
        if not bot.workspace_id:
            raise HTTPException(400, "Bot has no workspace")

        user = session.query(UserModel).filter_by(id=user_id).first()
        if not user or user.workspace_id != bot.workspace_id:
            raise HTTPException(403, "Not your workspace")

        if bot.publish_status == "draft" and not bot.slug:
            bot.slug = _generate_slug(bot.name, bot.id)
        elif not _is_ascii_slug(bot.slug):
            bot.slug = _generate_slug(bot.name, bot.id)  # 清理历史中文 slug

        bot.publish_status = "published"
        session.commit()
        return {"id": bot.id, "slug": bot.slug, "status": bot.publish_status}
    finally:
        session.close()


def unpublish_bot(bot_id: str, user_id: str) -> dict:
    """Unpublish a chatbot."""
    session = next(get_db_session())
    try:
        bot = session.query(ChatbotModel).filter_by(id=bot_id).first()
        if not bot:
            raise HTTPException(404, "Chatbot not found")
        user = session.query(UserModel).filter_by(id=user_id).first()
        if not user or user.workspace_id != bot.workspace_id:
            raise HTTPException(403, "Not your workspace")
        bot.publish_status = "offline"
        session.commit()
        return {"id": bot.id, "status": bot.publish_status}
    finally:
        session.close()


def get_published_by_slug(slug: str) -> ChatbotModel | None:
    """Find a published chatbot by slug."""
    session = next(get_db_session())
    try:
        bot = (
            session.query(ChatbotModel)
            .filter_by(slug=slug, publish_status="published")
            .first()
        )
        return bot
    finally:
        session.close()


def get_published_by_id(bot_id: str) -> ChatbotModel | None:
    """Find a published chatbot by its id (used when slug == bot id)."""
    session = next(get_db_session())
    try:
        bot = (
            session.query(ChatbotModel)
            .filter_by(id=bot_id, publish_status="published")
            .first()
        )
        return bot
    finally:
        session.close()


def get_bot_or_404(bot_id: str) -> ChatbotModel:
    session = next(get_db_session())
    try:
        bot = session.query(ChatbotModel).filter_by(id=bot_id).first()
        if not bot:
            raise HTTPException(404, "Chatbot not found")
        return bot
    finally:
        session.close()


# ---- API Key management ----

import hashlib


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()


def generate_api_key(bot_id: str, user_id: str, name: str = "default") -> str:
    """Generate a new API key for a bot. Returns the raw key (shown once)."""
    session = next(get_db_session())
    try:
        bot = session.query(ChatbotModel).filter_by(id=bot_id).first()
        if not bot:
            raise HTTPException(404, "Chatbot not found")
        user = session.query(UserModel).filter_by(id=user_id).first()
        if not user or user.workspace_id != bot.workspace_id:
            raise HTTPException(403, "Not your workspace")
        if bot.publish_status != "published":
            raise HTTPException(400, "Bot must be published to generate API key")

        raw_key = f"cbk_{uuid.uuid4().hex}"
        key_record = ApiKeyModel(
            bot_id=bot_id, key_hash=_hash_key(raw_key), name=name,
        )
        session.add(key_record)
        session.commit()
        return raw_key
    finally:
        session.close()


def verify_api_key(raw_key: str, bot_id: str) -> bool:
    """Verify an API key matches a bot."""
    session = next(get_db_session())
    try:
        key_hash = _hash_key(raw_key)
        record = (
            session.query(ApiKeyModel)
            .filter_by(bot_id=bot_id, key_hash=key_hash)
            .first()
        )
        if record:
            record.last_used_at = datetime.utcnow()
            session.commit()
        return record is not None
    finally:
        session.close()


def list_api_keys(bot_id: str, user_id: str) -> list[dict]:
    """List API keys for a bot (without showing raw keys)."""
    session = next(get_db_session())
    try:
        bot = session.query(ChatbotModel).filter_by(id=bot_id).first()
        if not bot:
            raise HTTPException(404, "Chatbot not found")
        user = session.query(UserModel).filter_by(id=user_id).first()
        if not user or user.workspace_id != bot.workspace_id:
            raise HTTPException(403, "Not your workspace")
        keys = session.query(ApiKeyModel).filter_by(bot_id=bot_id).all()
        return [{"id": k.id, "name": k.name, "created_at": str(k.created_at),
                 "last_used_at": str(k.last_used_at) if k.last_used_at else None}
                for k in keys]
    finally:
        session.close()


def revoke_api_key(key_id: str, user_id: str) -> dict:
    """Revoke (delete) an API key."""
    session = next(get_db_session())
    try:
        key = session.query(ApiKeyModel).filter_by(id=key_id).first()
        if not key:
            raise HTTPException(404, "API key not found")
        bot = session.query(ChatbotModel).filter_by(id=key.bot_id).first()
        if not bot:
            raise HTTPException(404, "Bot not found")
        user = session.query(UserModel).filter_by(id=user_id).first()
        if not user or user.workspace_id != bot.workspace_id:
            raise HTTPException(403, "Not your workspace")
        session.delete(key)
        session.commit()
        return {"ok": True}
    finally:
        session.close()