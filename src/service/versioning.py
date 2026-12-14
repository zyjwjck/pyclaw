"""Bot configuration validation, version snapshots, release and rollback."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session

from src.service.configuration import validate_runtime_config
from src.storage.models import (
    AbExperimentModel, BotVersionModel, BotReleaseModel, SceneModel,
    LLMModel, KnowledgeBaseModel,
)


def serialize_scenes(session: Session, bot_id: str) -> list[dict]:
    rows = session.query(SceneModel).filter_by(chatbot_id=bot_id).all()
    return [
        {
            "id": s.id,
            "scene_id": s.id,
            "name": s.name,
            "description": s.description,
            "system_prompt": s.system_prompt,
            "task_type": s.task_type or "chat",
            "llm_model_id": s.llm_model_id,
            "kb_id": s.kb_id,
            "is_fallback": s.is_fallback,
        }
        for s in rows
    ]


def _normalize_snapshot(config: dict | None, scenes: list[dict] | None) -> dict:
    """Normalize a snapshot for equality checks (ignore scene ids/order)."""
    normalized_scenes = sorted(
        [
            {k: v for k, v in s.items() if k not in ("id", "scene_id")}
            for s in (scenes or [])
            if isinstance(s, dict)
        ],
        key=lambda s: str(s.get("name", "")),
    )
    return {"config": config or {}, "scenes": normalized_scenes}


def snapshot_fingerprint(config: dict | None, scenes: list[dict] | None) -> str:
    """Stable hash of a config+scenes snapshot; used to avoid duplicate versions."""
    payload = json.dumps(
        _normalize_snapshot(config, scenes),
        sort_keys=True, ensure_ascii=False, default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def find_duplicate_version(
    session: Session, bot_id: str, config: dict | None, scenes: list[dict] | None
) -> BotVersionModel | None:
    fp = snapshot_fingerprint(config, scenes)
    for v in session.query(BotVersionModel).filter_by(bot_id=bot_id).all():
        if snapshot_fingerprint(v.config_json, v.scenes_json) == fp:
            return v
    return None


def archive_version(session: Session, bot, user_id: str, change_note: str = "") -> dict:
    """Manually archive current draft as a version; skip if content is identical."""
    config = dict(bot.draft_config_json or bot.config or {})
    scenes = serialize_scenes(session, bot.id)
    duplicate = find_duplicate_version(session, bot.id, config, scenes)
    if duplicate:
        return {"version": duplicate, "duplicate": True, "duplicate_no": duplicate.version_no}
    version = create_version(
        session, bot, user_id, change_note or "手动归档",
        config=config, scenes=scenes,
    )
    return {"version": version, "duplicate": False, "duplicate_no": None}


def _version_is_published(session: Session, bot, version_id: str) -> bool:
    if bot.published_version_id == version_id:
        return True
    if bot.current_release_id:
        release = session.query(BotReleaseModel).filter_by(id=bot.current_release_id).first()
        if release and release.version_id == version_id:
            return True
    return False


def update_version_record(
    session: Session, bot, version_id: str,
    change_note: str | None = None,
    config: dict | None = None,
    scenes: list[dict] | None = None,
) -> BotVersionModel:
    """二次编辑一个历史版本（已发布版本不允许修改）。"""
    version = get_version(session, version_id)
    if version.bot_id != bot.id:
        raise HTTPException(400, "Version does not belong to this bot")
    if _version_is_published(session, bot, version_id):
        raise HTTPException(400, "Published version cannot be edited")
    cfg = version.config_json if config is None else config
    sc = version.scenes_json if scenes is None else scenes
    errors = validate_config(cfg or {}, sc or [], session, bot.workspace_id)
    if errors:
        raise HTTPException(400, "; ".join(errors))
    if change_note is not None:
        version.change_note = change_note
    version.config_json = cfg
    version.scenes_json = sc
    return version


def delete_version_record(session: Session, bot, version_id: str) -> dict:
    """删除历史版本；已发布或被 AB 实验/发布记录引用的版本不可删除。"""
    version = get_version(session, version_id)
    if version.bot_id != bot.id:
        raise HTTPException(400, "Version does not belong to this bot")
    if _version_is_published(session, bot, version_id):
        raise HTTPException(400, "Published version cannot be deleted")
    if session.query(AbExperimentModel).filter(
        or_(
            AbExperimentModel.version_a_id == version_id,
            AbExperimentModel.version_b_id == version_id,
        )
    ).first():
        raise HTTPException(400, "Version is referenced by an AB experiment")
    if session.query(BotReleaseModel).filter_by(version_id=version_id).first():
        raise HTTPException(400, "Version has a release record")
    session.delete(version)
    return {"ok": True}


def validate_config(config: dict, scenes: list[dict], session: Session, workspace_id: str) -> list[str]:
    errors: list[str] = []
    if not scenes:
        errors.append("At least one intent is required")
    elif len(scenes) > 10:
        errors.append("At most 10 intents are allowed")
    names = [s.get("name", "").strip() for s in scenes]
    if len(names) != len(set(names)):
        errors.append("Scene names must be unique")
    if config.get("intent_recognition_mode") not in (None, "single", "multi"):
        errors.append("intent_recognition_mode must be 'single' or 'multi'")
    if config.get("aggregation_mode") not in (
        None, "primary_with_supplement", "concatenate", "summarize"
    ):
        errors.append(
            "aggregation_mode must be one of primary_with_supplement, concatenate, summarize"
        )
    if config.get("sensitive_input_policy") not in (None, "block", "mask", "pass"):
        errors.append("Invalid sensitive_input_policy")
    if config.get("sensitive_output_policy") not in (None, "block", "mask", "pass"):
        errors.append("Invalid sensitive_output_policy")
    errors.extend(validate_runtime_config(config))
    for scene in scenes:
        task_type = scene.get("task_type", "chat")
        if task_type not in ("chat", "rag", "agent_rag"):
            errors.append(f"Invalid task_type for intent {scene.get('name', '')}")
        if task_type in ("rag", "agent_rag") and not scene.get("kb_id"):
            errors.append(f"RAG/Agent-RAG intent {scene.get('name', '')} requires a knowledge base")
        mid = scene.get("llm_model_id")
        if mid:
            model = session.query(LLMModel).filter_by(id=mid, workspace_id=workspace_id).first()
            if not model:
                errors.append(f"LLM model {mid} not found in workspace")
        kid = scene.get("kb_id")
        if kid:
            kb = session.query(KnowledgeBaseModel).filter_by(id=kid, workspace_id=workspace_id).first()
            if not kb:
                errors.append(f"Knowledge base {kid} not found in workspace")
    return errors


def create_version(
    session: Session,
    bot,
    user_id: str | None,
    change_note: str = "",
    scenes: list[dict] | None = None,
    config: dict | None = None,
) -> BotVersionModel:
    latest_no = (
        session.query(BotVersionModel)
        .filter_by(bot_id=bot.id)
        .order_by(BotVersionModel.version_no.desc())
        .first()
    )
    version_no = (latest_no.version_no if latest_no else 0) + 1
    version = BotVersionModel(
        id=uuid.uuid4().hex,
        bot_id=bot.id,
        workspace_id=bot.workspace_id,
        version_no=version_no,
        config_json=config if config is not None else dict(bot.config or {}),
        scenes_json=scenes if scenes is not None else serialize_scenes(session, bot.id),
        change_note=change_note or "",
        created_by=user_id,
    )
    session.add(version)
    session.flush()
    bot.config_version = version_no
    return version


def list_versions(session: Session, bot_id: str) -> list[dict]:
    rows = (
        session.query(BotVersionModel)
        .filter_by(bot_id=bot_id)
        .order_by(BotVersionModel.version_no.desc())
        .all()
    )
    return [
        {
            "id": v.id,
            "version_no": v.version_no,
            "change_note": v.change_note,
            "created_by": v.created_by,
            "created_at": str(v.created_at),
            "config": v.config_json,
            "scenes": v.scenes_json,
        }
        for v in rows
    ]


def get_version(session: Session, version_id: str) -> BotVersionModel:
    version = session.query(BotVersionModel).filter_by(id=version_id).first()
    if not version:
        raise HTTPException(404, "Version not found")
    return version


def compare_versions(session: Session, a_id: str, b_id: str) -> dict:
    a = get_version(session, a_id)
    b = get_version(session, b_id)
    config_changed = []
    keys = set((a.config_json or {}).keys()) | set((b.config_json or {}).keys())
    for key in sorted(keys):
        av = (a.config_json or {}).get(key)
        bv = (b.config_json or {}).get(key)
        if av != bv:
            config_changed.append({"field": key, "a": av, "b": bv})
    a_scenes = {s["id"]: s for s in (a.scenes_json or [])}
    b_scenes = {s["id"]: s for s in (b.scenes_json or [])}
    scene_changed = []
    for sid in set(a_scenes) | set(b_scenes):
        if a_scenes.get(sid) != b_scenes.get(sid):
            scene_changed.append({"scene_id": sid, "a": a_scenes.get(sid), "b": b_scenes.get(sid)})
    return {"a": {"id": a.id, "version_no": a.version_no},
            "b": {"id": b.id, "version_no": b.version_no},
            "config_changed": config_changed,
            "scenes_changed": scene_changed}


def publish_version(session: Session, bot, version: BotVersionModel, user_id: str) -> BotReleaseModel:
    errors = validate_config(version.config_json or {}, version.scenes_json or [], session, bot.workspace_id)
    if errors:
        raise HTTPException(400, "; ".join(errors))

    session.query(BotReleaseModel).filter_by(bot_id=bot.id, is_current=True).update({"is_current": False})
    release = BotReleaseModel(
        bot_id=bot.id,
        workspace_id=bot.workspace_id,
        version_id=version.id,
        released_by=user_id,
        status="published",
        is_current=True,
        published_at=datetime.utcnow(),
    )
    session.add(release)
    session.flush()
    bot.config = dict(version.config_json or {})
    bot.published_version_id = version.id
    bot.current_release_id = release.id
    bot.publish_status = "published"
    return release


def rollback_version(session: Session, bot, target_version_id: str, user_id: str) -> dict:
    version = get_version(session, target_version_id)
    if version.bot_id != bot.id:
        raise HTTPException(400, "Version does not belong to this bot")
    new_version = create_version(
        session,
        bot,
        user_id,
        change_note=f"Rollback to version {version.version_no}",
        scenes=list(version.scenes_json or []),
        config=dict(version.config_json or {}),
    )
    publish_version(session, bot, new_version, user_id)
    return {"version_id": new_version.id, "version_no": new_version.version_no}
