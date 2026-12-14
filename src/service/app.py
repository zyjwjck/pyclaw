"""FastAPI application: auth, RBAC, versions, publish, tools, analytics."""
from __future__ import annotations

import hashlib
import time
import uuid
from datetime import datetime
from typing import Any

from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel as PydanticModel, field_validator

from src.config.settings import DEMO_DIR, resolve_intent_recognition_mode
from src.engine.compiler import get_or_compile_graph, invalidate_graph_cache
from src.engine.state import WorkflowState
from src.logging.structured import log_event, log_request
from src.memory.short_term import (
    add_message, ensure_session, legacy_session_key, session_key,
)
from src.rag.presets import RAG_PRESETS, resolve_rag_config
from src.service.analytics import (
    export_csv, get_bot_list_for_user, get_dashboard, get_event_breakdown,
    get_replay, get_request_details, get_scene_distribution, get_trend,
)
from src.service.audit import log_audit
from src.service.auth import (
    create_access_token, create_invite_token, decode_invite_token,
    get_current_user, hash_password, require_manager, require_owner,
    verify_password,
)
from src.service.configuration import (
    WIZARD_STEPS, MAX_INTENTS_PER_BOT, TASK_TYPES,
    get_template, list_templates, get_app_template, list_app_templates,
    normalize_runtime_config, validate_runtime_config,
)
from src.service.handoff_service import (
    expire_stale, get_active_queue_for_session, list_queue, resolve_queue_item,
    serialize_queue, take_queue_item,
)
from src.service.publish import (
    _generate_slug, _is_ascii_slug, generate_api_key, get_published_by_id,
    get_published_by_slug, list_api_keys, revoke_api_key,
)
from src.service.release_resolver import resolve_runtime_version
from src.service.versioning import (
    archive_version, compare_versions, create_version, delete_version_record,
    find_duplicate_version, list_versions, publish_version, rollback_version,
    serialize_scenes, update_version_record, validate_config,
)
from src.storage.models import (
    AbExperimentModel, ApiKeyModel, AuditLogModel, BotReleaseModel,
    BotVersionModel, ChatbotModel, EventModel, FeedbackModel,
    HandoffQueueModel, KnowledgeBaseModel, LLMModel, MessageModel,
    RagDocumentModel, RagIndexJobModel, RequestLogModel, SceneModel,
    MCPServerModel, SceneToolModel, SessionModel, SensitiveWordCollectionModel,
    TestCaseModel, ToolModel, UserModel,
    WorkspaceModel, get_db_session, init_db,
)

app = FastAPI(title="ChatBotCreater", version="3.0.0")


@app.on_event("startup")
def startup():
    init_db()


# ---------------- helpers ----------------

def _session_scope():
    return next(get_db_session())


def _bot_for_user(session, bot_id: str, user: UserModel) -> ChatbotModel:
    bot = session.query(ChatbotModel).filter_by(id=bot_id).first()
    if not bot:
        raise HTTPException(404, "Chatbot not found")
    if bot.workspace_id != user.workspace_id:
        raise HTTPException(403, "Not your workspace")
    return bot


def _scene_map(scenes: list[dict]) -> dict[str, dict]:
    return {s.get("scene_id") or s.get("id"): s for s in scenes}


def _parse_start_end(time_range: str, start_date: str | None, end_date: str | None):
    return time_range, start_date, end_date


def _verify_api_key(session, raw_key: str, bot_id: str) -> bool:
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
    record = session.query(ApiKeyModel).filter_by(bot_id=bot_id, key_hash=key_hash).first()
    if record:
        record.last_used_at = datetime.utcnow()
        session.commit()
    return bool(record)


# ---------------- Auth ----------------

class AuthRegister(PydanticModel):
    email: str
    password: str
    invite_token: str | None = None


class AuthLogin(PydanticModel):
    email: str
    password: str


@app.post("/api/auth/register")
def register(body: AuthRegister):
    session = _session_scope()
    try:
        if session.query(UserModel).filter_by(email=body.email).first():
            raise HTTPException(400, "Email already registered")

        if body.invite_token:
            invite = decode_invite_token(body.invite_token)
            if invite.get("email") != body.email:
                raise HTTPException(400, "Invitation email mismatch")
            ws = session.query(WorkspaceModel).filter_by(id=invite["workspace_id"]).first()
            if not ws:
                raise HTTPException(400, "Invitation workspace not found")
            role = invite.get("role", "member")
        else:
            ws = WorkspaceModel(name=f"{body.email}'s workspace")
            session.add(ws)
            session.flush()
            role = "owner"

        user = UserModel(
            email=body.email,
            password_hash=hash_password(body.password),
            workspace_id=ws.id,
            role=role,
        )
        session.add(user)
        session.commit()
        token = create_access_token({
            "user_id": user.id, "workspace_id": user.workspace_id, "role": user.role
        })
        return {"token": token, "email": user.email, "role": user.role}
    finally:
        session.close()


@app.post("/api/auth/login")
def login(body: AuthLogin):
    session = _session_scope()
    try:
        user = session.query(UserModel).filter_by(email=body.email).first()
        if not user or not verify_password(body.password, user.password_hash):
            raise HTTPException(401, "Invalid credentials")
        token = create_access_token({
            "user_id": user.id, "workspace_id": user.workspace_id, "role": user.role
        })
        return {"token": token, "email": user.email, "role": user.role}
    finally:
        session.close()


@app.get("/api/workspace/members")
def list_members(user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        rows = session.query(UserModel).filter_by(workspace_id=user.workspace_id).all()
        return [{"id": u.id, "email": u.email, "role": u.role} for u in rows]
    finally:
        session.close()


class InviteRequest(PydanticModel):
    email: str
    role: str = "member"


@app.post("/api/workspace/invite")
def invite_member(body: InviteRequest, user: UserModel = Depends(require_owner)):
    if body.role not in ("owner", "admin", "member"):
        raise HTTPException(400, "Invalid role")
    token = create_invite_token(body.email, user.workspace_id, body.role)
    log_audit(user.workspace_id, user.id, "invite_member", "workspace", user.workspace_id,
              {"email": body.email, "role": body.role})
    return {"invite_token": token, "email": body.email, "role": body.role}


class RoleUpdate(PydanticModel):
    role: str


@app.put("/api/workspace/members/{user_id}/role")
def update_member_role(user_id: str, body: RoleUpdate, user: UserModel = Depends(require_owner)):
    if body.role not in ("owner", "admin", "member"):
        raise HTTPException(400, "Invalid role")
    session = _session_scope()
    try:
        target = session.query(UserModel).filter_by(id=user_id).first()
        if not target or target.workspace_id != user.workspace_id:
            raise HTTPException(404, "Member not found")
        target.role = body.role
        session.commit()
        log_audit(user.workspace_id, user.id, "update_role", "user", user_id, {"role": body.role})
        return {"ok": True}
    finally:
        session.close()


# ---------------- Sensitive word collections ----------------

class CollectionCreate(PydanticModel):
    name: str
    words: list[str] = []


@app.get("/api/sensitive-word-collections")
def list_collections(user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        rows = (
            session.query(SensitiveWordCollectionModel)
            .filter_by(workspace_id=user.workspace_id)
            .order_by(SensitiveWordCollectionModel.created_at)
            .all()
        )
        return [
            {
                "id": c.id, "name": c.name,
                "words": c.words or [], "word_count": len(c.words or []),
                "created_at": str(c.created_at),
            }
            for c in rows
        ]
    finally:
        session.close()


@app.post("/api/sensitive-word-collections")
def create_collection(body: CollectionCreate, user: UserModel = Depends(require_manager)):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "集合名称不能为空")
    words = [w.strip() for w in body.words if w and w.strip()]
    session = _session_scope()
    try:
        collection = SensitiveWordCollectionModel(
            workspace_id=user.workspace_id, name=name, words=words,
        )
        session.add(collection)
        session.commit()
        log_audit(user.workspace_id, user.id, "create_collection", "sensitive_word_collection",
                  collection.id, {"name": name, "word_count": len(words)})
        return {"id": collection.id, "name": name, "words": words}
    finally:
        session.close()


@app.put("/api/sensitive-word-collections/{collection_id}")
def update_collection(collection_id: str, body: CollectionCreate,
                      user: UserModel = Depends(require_manager)):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "集合名称不能为空")
    words = [w.strip() for w in body.words if w and w.strip()]
    session = _session_scope()
    try:
        collection = (
            session.query(SensitiveWordCollectionModel)
            .filter_by(id=collection_id, workspace_id=user.workspace_id)
            .first()
        )
        if not collection:
            raise HTTPException(404, "Collection not found")
        collection.name = name
        collection.words = words
        session.commit()
        log_audit(user.workspace_id, user.id, "update_collection", "sensitive_word_collection",
                  collection.id, {"name": name, "word_count": len(words)})
        return {"id": collection.id, "name": name, "words": words}
    finally:
        session.close()


@app.delete("/api/sensitive-word-collections/{collection_id}")
def delete_collection(collection_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        collection = (
            session.query(SensitiveWordCollectionModel)
            .filter_by(id=collection_id, workspace_id=user.workspace_id)
            .first()
        )
        if not collection:
            raise HTTPException(404, "Collection not found")
        session.delete(collection)
        session.commit()
        log_audit(user.workspace_id, user.id, "delete_collection", "sensitive_word_collection",
                  collection_id, {})
        return {"ok": True}
    finally:
        session.close()


# ---------------- Bot management ----------------

class BotCreate(PydanticModel):
    name: str
    description: str = ""
    config: dict = {}


class BotUpdate(PydanticModel):
    name: str | None = None
    description: str | None = None
    config: dict | None = None


@app.get("/api/chatbots")
def list_chatbots(user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bots = session.query(ChatbotModel).filter_by(workspace_id=user.workspace_id).all()
        return [{
            "id": b.id, "name": b.name, "description": b.description,
            "config": normalize_runtime_config(b.config),
            "draft_config": normalize_runtime_config(b.draft_config_json),
            "config_version": b.config_version,
            "publish_status": b.publish_status, "slug": b.slug,
            "published_version_id": b.published_version_id,
        } for b in bots]
    finally:
        session.close()


@app.post("/api/chatbots")
def create_chatbot(body: BotCreate, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        if session.query(ChatbotModel).filter_by(workspace_id=user.workspace_id, name=body.name).first():
            raise HTTPException(400, f"Chatbot name '{body.name}' already exists")
        config_errors = validate_runtime_config(body.config)
        if config_errors:
            raise HTTPException(400, "; ".join(config_errors))
        bot = ChatbotModel(
            workspace_id=user.workspace_id, name=body.name,
            description=body.description, config=dict(body.config),
            draft_config_json=dict(body.config),
        )
        session.add(bot)
        session.flush()
        session.commit()
        log_audit(user.workspace_id, user.id, "create_bot", "chatbot", bot.id, {"name": bot.name})
        return {"id": bot.id, "name": bot.name}
    finally:
        session.close()


@app.get("/api/chatbots/{bot_id}")
def get_chatbot(bot_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        return {
            "id": bot.id, "name": bot.name, "description": bot.description,
            "config": normalize_runtime_config(bot.config),
            "draft_config": normalize_runtime_config(bot.draft_config_json),
            "publish_status": bot.publish_status, "slug": bot.slug,
            "published_version_id": bot.published_version_id,
            "config_version": bot.config_version,
        }
    finally:
        session.close()


@app.put("/api/chatbots/{bot_id}")
def update_chatbot(bot_id: str, body: BotUpdate, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        if body.name:
            bot.name = body.name
        if body.description is not None:
            bot.description = body.description
        if body.config is not None:
            bot.draft_config_json = dict(body.config)
        scenes = serialize_scenes(session, bot.id)
        errors = validate_config(bot.draft_config_json or {}, scenes, session, bot.workspace_id)
        if errors:
            raise HTTPException(400, "; ".join(errors))
        session.commit()
        invalidate_graph_cache(bot.id)
        log_audit(user.workspace_id, user.id, "save_draft", "chatbot", bot.id, {})
        return {"id": bot.id, "config_version": bot.config_version}
    finally:
        session.close()


@app.delete("/api/chatbots/{bot_id}")
def delete_chatbot(bot_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        session.delete(bot)
        session.commit()
        log_audit(user.workspace_id, user.id, "delete_bot", "chatbot", bot_id)
        return {"ok": True}
    finally:
        session.close()


# ---------------- Scene management ----------------

class SceneCreate(PydanticModel):
    name: str
    description: str = ""
    system_prompt: str = ""
    task_type: str = "chat"
    llm_model_id: str | None = None
    kb_id: str | None = None
    is_fallback: bool = False


@app.get("/api/chatbots/{bot_id}/scenes")
def list_scenes(bot_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        return serialize_scenes(session, bot.id)
    finally:
        session.close()


@app.post("/api/chatbots/{bot_id}/scenes")
def create_scene(bot_id: str, body: SceneCreate, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        if session.query(SceneModel).filter_by(chatbot_id=bot.id).count() >= MAX_INTENTS_PER_BOT:
            raise HTTPException(400, f"At most {MAX_INTENTS_PER_BOT} intents are allowed")
        if body.task_type not in TASK_TYPES:
            raise HTTPException(400, "task_type must be 'chat', 'rag', or 'agent_rag'")
        if session.query(SceneModel).filter_by(chatbot_id=bot.id, name=body.name).first():
            raise HTTPException(400, f"Scene name '{body.name}' already exists")
        if body.llm_model_id and not session.query(LLMModel).filter_by(
            id=body.llm_model_id, workspace_id=user.workspace_id
        ).first():
            raise HTTPException(400, "LLM model not found")
        if body.kb_id and not session.query(KnowledgeBaseModel).filter_by(
            id=body.kb_id, workspace_id=user.workspace_id
        ).first():
            raise HTTPException(400, "Knowledge base not found")
        scene = SceneModel(
            chatbot_id=bot.id, name=body.name, description=body.description,
            system_prompt=body.system_prompt, task_type=body.task_type,
            llm_model_id=body.llm_model_id, kb_id=body.kb_id,
            is_fallback=body.is_fallback,
        )
        session.add(scene)
        session.flush()
        session.commit()
        invalidate_graph_cache(bot.id)
        return {"id": scene.id, "name": scene.name}
    finally:
        session.close()


class SceneUpdate(PydanticModel):
    name: str | None = None
    description: str | None = None
    system_prompt: str | None = None
    task_type: str | None = None
    llm_model_id: str | None = None
    kb_id: str | None = None
    is_fallback: bool | None = None


@app.put("/api/scenes/{scene_id}")
def update_scene(scene_id: str, body: SceneUpdate, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        scene = session.query(SceneModel).filter_by(id=scene_id).first()
        if not scene:
            raise HTTPException(404, "Scene not found")
        bot = _bot_for_user(session, scene.chatbot_id, user)
        updates = body.model_dump(exclude_unset=True)
        if "task_type" in updates and updates["task_type"] not in TASK_TYPES:
            raise HTTPException(400, "task_type must be 'chat' or 'rag'")
        if "name" in updates and updates["name"] and updates["name"] != scene.name:
            if session.query(SceneModel).filter_by(
                chatbot_id=bot.id, name=updates["name"]
            ).first():
                raise HTTPException(400, f"Scene name '{updates['name']}' already exists")
        for field, value in updates.items():
            setattr(scene, field, value)
        session.flush()
        session.commit()
        invalidate_graph_cache(bot.id)
        return {"id": scene.id, "name": scene.name}
    finally:
        session.close()


@app.delete("/api/scenes/{scene_id}")
def delete_scene(scene_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        scene = session.query(SceneModel).filter_by(id=scene_id).first()
        if not scene:
            raise HTTPException(404, "Scene not found")
        bot = _bot_for_user(session, scene.chatbot_id, user)
        session.delete(scene)
        session.flush()
        session.commit()
        invalidate_graph_cache(bot.id)
        return {"ok": True}
    finally:
        session.close()


# ---------------- Models / KB / templates ----------------

class ModelCreate(PydanticModel):
    name: str
    base_url: str
    model_name: str
    api_key: str
    model_type: str = "llm"  # llm | embedding | rerank
    supports_vision: bool = False


class ModelUpdate(PydanticModel):
    name: str | None = None
    base_url: str | None = None
    model_name: str | None = None
    api_key: str | None = None
    model_type: str | None = None
    supports_vision: bool | None = None
    enabled: bool | None = None


@app.get("/api/models")
def list_models(type: str | None = None, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        q = session.query(LLMModel).filter_by(workspace_id=user.workspace_id)
        if type:
            q = q.filter_by(model_type=type)
        models = q.all()
        return [{"id": m.id, "name": m.name, "base_url": m.base_url,
                 "model_name": m.model_name, "model_type": m.model_type,
                 "supports_vision": m.supports_vision, "enabled": m.enabled} for m in models]
    finally:
        session.close()


@app.post("/api/models")
def create_model(body: ModelCreate, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        if session.query(LLMModel).filter_by(workspace_id=user.workspace_id, name=body.name).first():
            raise HTTPException(400, f"Model name '{body.name}' already exists")
        model = LLMModel(
            workspace_id=user.workspace_id, name=body.name,
            model_type=body.model_type, supports_vision=body.supports_vision,
            base_url=body.base_url, model_name=body.model_name,
            api_key_encrypted=body.api_key,
        )
        session.add(model)
        session.commit()
        log_audit(user.workspace_id, user.id, "create_model", "model", model.id)
        return {"id": model.id, "name": model.name}
    finally:
        session.close()


@app.delete("/api/models/{model_id}")
def delete_model(model_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        model = session.query(LLMModel).filter_by(id=model_id, workspace_id=user.workspace_id).first()
        if not model:
            raise HTTPException(404, "Model not found")
        session.delete(model)
        session.commit()
        return {"ok": True}
    finally:
        session.close()


@app.put("/api/models/{model_id}")
def update_model(model_id: str, body: ModelUpdate, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        model = session.query(LLMModel).filter_by(id=model_id, workspace_id=user.workspace_id).first()
        if not model:
            raise HTTPException(404, "Model not found")
        existing = session.query(LLMModel).filter_by(workspace_id=user.workspace_id, name=body.name).first()
        if body.name and existing and existing.id != model.id:
            raise HTTPException(400, f"Model name '{body.name}' already exists")
        update_data = body.model_dump(exclude_unset=True)
        for key, value in update_data.items():
            if key == "api_key" and value:
                setattr(model, "api_key_encrypted", value)
            else:
                setattr(model, key, value)
        session.commit()
        log_audit(user.workspace_id, user.id, "update_model", "model", model.id)
        return {"id": model.id, "ok": True}
    finally:
        session.close()


@app.post("/api/models/{model_id}/test")
def test_model(model_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        model = session.query(LLMModel).filter_by(id=model_id, workspace_id=user.workspace_id).first()
        if not model:
            raise HTTPException(404, "Model not found")
        from openai import OpenAI
        client = OpenAI(base_url=model.base_url, api_key=model.api_key_encrypted)
        started = time.time()
        try:
            if model.model_type == "embedding":
                client.embeddings.create(input="ping", model=model.model_name)
            elif model.model_type == "rerank":
                import httpx
                base = model.base_url.rstrip("/")
                # Try standard /rerank endpoint first (Cohere/Jina format)
                try:
                    resp = httpx.post(
                        f"{base}/rerank",
                        headers={"Authorization": f"Bearer {model.api_key_encrypted}"},
                        json={
                            "model": model.model_name,
                            "query": "test query",
                            "documents": ["relevant document", "irrelevant document"],
                        },
                        timeout=15,
                    )
                    resp.raise_for_status()
                except Exception:
                    # Fallback: some providers expose rerank via chat.completions
                    client.chat.completions.create(
                        model=model.model_name,
                        messages=[{"role": "user", "content": "ping"}],
                    )
            else:
                client.chat.completions.create(
                    model=model.model_name,
                    messages=[{"role": "user", "content": "ping"}],
                    max_tokens=5,
                )
            latency = int((time.time() - started) * 1000)
            return {"ok": True, "latency_ms": latency}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
    finally:
        session.close()


class KBCreate(PydanticModel):
    name: str
    description: str = ""
    access_scope: dict | str = {"type": "all", "values": []}

    @field_validator("access_scope", mode="before")
    @classmethod
    def _coerce_scope(cls, value):
        if isinstance(value, str):
            return {"type": value, "values": []}
        return value


def _normalize_kb_scope(scope: dict, user: UserModel) -> dict:
    kind = scope.get("type", "all")
    if kind == "admin":
        return {"type": "roles", "values": ["admin", "owner"]}
    if kind == "private":
        return {"type": "user_ids", "values": [user.id]}
    if kind not in ("all", "user_ids", "roles"):
        raise HTTPException(400, "Invalid access_scope type")
    return {"type": kind, "values": scope.get("values", []) or []}


@app.get("/api/knowledge-bases")
def list_kbs(user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        kbs = session.query(KnowledgeBaseModel).filter_by(workspace_id=user.workspace_id).all()
        return [{"id": k.id, "name": k.name, "description": k.description,
                 "access_scope": k.access_scope, "is_enabled": bool(k.is_enabled)} for k in kbs]
    finally:
        session.close()


@app.post("/api/knowledge-bases")
def create_kb(body: KBCreate, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        kb = KnowledgeBaseModel(
            workspace_id=user.workspace_id, name=body.name,
            description=body.description,
            access_scope=_normalize_kb_scope(body.access_scope, user),
        )
        session.add(kb)
        session.commit()
        return {"id": kb.id, "name": kb.name}
    finally:
        session.close()


@app.get("/api/config-templates")
def config_templates(user: UserModel = Depends(require_manager)):
    return {
        "templates": list_templates(),
        "app_templates": list_app_templates(),
        "wizard_steps": WIZARD_STEPS,
        "max_intents": MAX_INTENTS_PER_BOT,
        "task_types": list(TASK_TYPES),
    }


@app.get("/api/app-templates")
def app_templates(user: UserModel = Depends(require_manager)):
    return list_app_templates()


@app.post("/api/app-templates/{template_id}/apply")
def apply_app_template(template_id: str, name: str | None = None,
                       user: UserModel = Depends(require_manager)):
    template = get_app_template(template_id)
    if not template:
        raise HTTPException(404, "App template not found")
    session = _session_scope()
    try:
        bot = ChatbotModel(
            workspace_id=user.workspace_id,
            name=name or template["name"],
            description=template["description"],
            config=dict(template.get("config") or {}),
            draft_config_json=dict(template.get("config") or {}),
        )
        session.add(bot)
        session.flush()
        for scene in template.get("scenes", []):
            item = SceneModel(
                chatbot_id=bot.id,
                name=scene["name"],
                description=scene.get("description", ""),
                system_prompt=scene.get("system_prompt", ""),
                task_type=scene.get("task_type", "chat"),
                is_fallback=False,
            )
            session.add(item)
        session.flush()
        session.commit()
        return {"id": bot.id, "name": bot.name}
    finally:
        session.close()


# ---------------- RAG presets / documents ----------------

@app.get("/api/rag-presets")
def rag_presets(user: UserModel = Depends(require_manager)):
    return RAG_PRESETS


@app.get("/api/rag-documents/{kb_id}")
def rag_documents(kb_id: str, user: UserModel = Depends(require_manager)):
    from src.rag.import_pipeline import list_documents, list_jobs
    session = _session_scope()
    try:
        kb = session.query(KnowledgeBaseModel).filter_by(id=kb_id, workspace_id=user.workspace_id).first()
        if not kb:
            raise HTTPException(404, "Knowledge base not found")
    finally:
        session.close()
    return {"documents": list_documents(kb_id), "jobs": list_jobs(kb_id)}


@app.post("/api/knowledge-bases/{kb_id}/import")
async def import_to_kb(kb_id: str, files: list[UploadFile] = File(...), preset: str = "standard",
                       user: UserModel = Depends(require_manager)):
    from pathlib import Path
    from src.rag.extractors import SUPPORTED_FORMATS
    from src.rag.import_pipeline import import_document
    session = _session_scope()
    try:
        kb = session.query(KnowledgeBaseModel).filter_by(id=kb_id, workspace_id=user.workspace_id).first()
        if not kb:
            raise HTTPException(404, "Knowledge base not found")
    finally:
        session.close()
    if not files:
        raise HTTPException(400, "No files uploaded")
    results: list[dict] = []
    for file in files:
        safe_name = Path(file.filename or "document").name
        ext = "." + safe_name.rsplit(".", 1)[-1].lower() if "." in safe_name else ""
        if ext not in SUPPORTED_FORMATS:
            results.append({"name": safe_name, "ok": False, "error": f"Unsupported format {ext}"})
            continue
        doc_id = uuid.uuid4().hex
        job_id = uuid.uuid4().hex
        file_path = f"data/upload_{doc_id}_{safe_name}"
        content = await file.read()
        with open(file_path, "wb") as f:
            f.write(content)
        session = _session_scope()
        try:
            session.add(RagDocumentModel(
                id=doc_id, kb_id=kb_id, workspace_id=user.workspace_id,
                name=safe_name, file_path=file_path,
                format=ext.lstrip("."),
                size=len(content), status="queued", preset=preset,
            ))
            session.add(RagIndexJobModel(
                id=job_id, kb_id=kb_id, workspace_id=user.workspace_id,
                doc_id=doc_id, action="import", status="queued", preset=preset,
            ))
            session.commit()
        finally:
            session.close()
        result = import_document(kb_id, file_path, preset=preset, doc_id=doc_id, job_id=job_id)
        if result.get("status") == "error":
            results.append({"name": safe_name, "ok": False, "error": result.get("error", "Import failed")})
        else:
            results.append({"name": safe_name, "ok": True, "doc_id": doc_id})
    failed = [r for r in results if not r["ok"]]
    ok = [r for r in results if r["ok"]]
    return {"ok_count": len(ok), "fail_count": len(failed), "results": results}


@app.put("/api/knowledge-bases/{kb_id}")
def update_kb(kb_id: str, body: dict, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        kb = session.query(KnowledgeBaseModel).filter_by(id=kb_id, workspace_id=user.workspace_id).first()
        if not kb:
            raise HTTPException(404, "Knowledge base not found")
        for field in ("name", "description", "rag_config_json"):
            if field in body and body[field] is not None:
                setattr(kb, field, body[field])
        if "is_enabled" in body and body["is_enabled"] is not None:
            kb.is_enabled = bool(body["is_enabled"])
        session.commit()
        return {"id": kb.id, "is_enabled": kb.is_enabled, "ok": True}
    finally:
        session.close()


@app.post("/api/knowledge-bases/{kb_id}/toggle")
def toggle_kb(kb_id: str, user: UserModel = Depends(require_manager)):
    """启用/停用知识库：停用后索引保留但不参与召回，不删除任何数据。"""
    session = _session_scope()
    try:
        kb = session.query(KnowledgeBaseModel).filter_by(id=kb_id, workspace_id=user.workspace_id).first()
        if not kb:
            raise HTTPException(404, "Knowledge base not found")
        kb.is_enabled = not kb.is_enabled
        session.commit()
        action = "已启用" if kb.is_enabled else "已停用"
        return {"id": kb.id, "is_enabled": kb.is_enabled, "msg": action}
    finally:
        session.close()


@app.post("/api/rag-documents/{doc_id}/toggle")
def toggle_document(doc_id: str, user: UserModel = Depends(require_manager)):
    """启用/停用文档：停用后该文档的索引保留但不参与召回。"""
    session = _session_scope()
    try:
        doc = session.query(RagDocumentModel).filter_by(id=doc_id, workspace_id=user.workspace_id).first()
        if not doc:
            raise HTTPException(404, "Document not found")
        doc.is_enabled = not doc.is_enabled
        session.commit()
        return {"id": doc.id, "is_enabled": doc.is_enabled}
    finally:
        session.close()


@app.put("/api/rag-documents/{doc_id}")
def update_document(doc_id: str, body: dict, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        doc = session.query(RagDocumentModel).filter_by(id=doc_id, workspace_id=user.workspace_id).first()
        if not doc:
            raise HTTPException(404, "Document not found")
        if "name" in body and body["name"]:
            doc.name = body["name"]
        session.commit()
        return {"id": doc.id, "ok": True}
    finally:
        session.close()


@app.post("/api/rag-documents/{doc_id}/reindex")
def reindex(doc_id: str, preset: str = "standard", user: UserModel = Depends(require_manager)):
    from src.rag.import_pipeline import reindex_document
    session = _session_scope()
    try:
        doc = session.query(RagDocumentModel).filter_by(id=doc_id, workspace_id=user.workspace_id).first()
        if not doc:
            raise HTTPException(404, "Document not found")
        kb_id = doc.kb_id
    finally:
        session.close()
    result = reindex_document(kb_id, doc_id, preset)
    if result.get("status") == "error":
        raise HTTPException(400, result.get("error", "Reindex failed"))
    return result


@app.delete("/api/rag-documents/{doc_id}")
def delete_document(doc_id: str, user: UserModel = Depends(require_manager)):
    from src.rag.bm25_index import get_bm25_index
    from src.storage.faiss_store import get_vector_store
    session = _session_scope()
    try:
        doc = session.query(RagDocumentModel).filter_by(id=doc_id, workspace_id=user.workspace_id).first()
        if not doc:
            raise HTTPException(404, "Document not found")
        kb_id = doc.kb_id
        session.query(RagIndexJobModel).filter_by(doc_id=doc_id).delete()
        session.delete(doc)
        session.commit()
    finally:
        session.close()
    try:
        get_vector_store(kb_id).remove_doc(doc_id)
    except Exception:
        pass
    try:
        get_bm25_index(kb_id).remove_doc(doc_id)
    except Exception:
        pass
    try:
        import os
        if doc.file_path and os.path.exists(doc.file_path):
            os.remove(doc.file_path)
    except Exception:
        pass
    return {"ok": True}


@app.get("/api/rag-documents/{doc_id}/chunks")
def chunk_preview(doc_id: str, user: UserModel = Depends(require_manager)):
    from src.rag.extractors import extract_text
    from src.rag.import_pipeline import _chunk_text
    from src.rag.presets import get_preset
    session = _session_scope()
    try:
        doc = session.query(RagDocumentModel).filter_by(id=doc_id, workspace_id=user.workspace_id).first()
        if not doc:
            raise HTTPException(404, "Document not found")
        text = extract_text(doc.file_path, "." + doc.format)
        cfg = get_preset(doc.preset)
        chunks = _chunk_text(text, cfg["chunk_size"], cfg["chunk_overlap"])
        return [{"index": i, "length": len(c), "text": c[:500]} for i, c in enumerate(chunks[:50])]
    finally:
        session.close()


class RagDebugRequest(PydanticModel):
    bot_id: str
    message: str
    kb_id: str | None = None
    draft_config: dict | None = None


@app.post("/api/rag/debug")
def rag_debug(body: RagDebugRequest, user: UserModel = Depends(require_manager)):
    from src.engine.rag_retriever import retrieve_debug
    session = _session_scope()
    try:
        bot = _bot_for_user(session, body.bot_id, user)
        kb_id = body.kb_id or (bot.draft_config_json or {}).get("default_kb_id")
        if not kb_id:
            raise HTTPException(400, "No knowledge base specified")
        from langchain_core.messages import HumanMessage
        state: WorkflowState = {
            "user_id": user.id, "session_id": uuid.uuid4().hex, "bot_id": bot.id,
            "messages": [HumanMessage(content=body.message)],
            "_user_role": user.role,
            "_rag_config": body.draft_config or bot.draft_config_json or {},
        }
        return retrieve_debug(state, kb_id)
    finally:
        session.close()


# ---------------- Chat execution ----------------

class ChatRequest(PydanticModel):
    chatbot_id: str
    user_id: str
    message: str
    session_id: str | None = None


def _execute_chat(session, bot: ChatbotModel, config: dict, scenes: list[dict],
                  user_id: str, message: str, session_id: str, user_role: str,
                  version_id: str | None = None, experiment_id: str | None = None,
                  channel: str = "web") -> dict:
    from langchain_core.messages import HumanMessage

    config = normalize_runtime_config(config)
    request_id = uuid.uuid4().hex
    memory_eligible = bool(config["short_term_memory_enabled"])
    sess = ensure_session(session, user_id, session_id, bot.id, channel=channel)
    user_message = add_message(
        session, sess, "user", message, sender_type="user", sender_id=user_id,
        channel=channel, request_id=request_id, memory_eligible=memory_eligible,
    )
    session.flush()
    user_message_id = user_message.public_id
    session_key_value = sess.id

    active_queue, expired_queue = get_active_queue_for_session(
        session, bot.id, user_id, session_id
    )
    if active_queue or expired_queue:
        handoff_status = active_queue.status if active_queue else "expired"
        assistant_message_id = None
        if active_queue:
            response = ""
        else:
            response = (
                config["handoff_timeout_message"]
                or "人工客服暂时无法接入，已结束本次排队。请重新发送消息，由机器人为您处理。"
            )
            timeout_message = add_message(
                session, sess, "assistant", response, sender_type="system",
                channel=channel, request_id=request_id, memory_eligible=memory_eligible,
            )
            assistant_message_id = timeout_message.public_id
        session.commit()
        log_request(
            bot.id, user_id, session_key_value, None, f"handoff_{handoff_status}",
            0, version_id=version_id, experiment_id=experiment_id, request_id=request_id,
        )
        log_event(request_id, bot.id, user_id, session_key_value, "handoff_message_held", {
            "queue_id": active_queue.id if active_queue else expired_queue.id,
            "status": handoff_status, "channel": channel,
        })
        return {
            "request_id": request_id,
            "session_id": session_id,
            "session_key": session_key_value,
            "response": response,
            "user_message_id": user_message_id,
            "assistant_message_id": assistant_message_id,
            "channel": channel,
            "handoff_status": handoff_status,
            "status": f"handoff_{handoff_status}",
            "suggestions": [],
            "events": [],
            "version_id": version_id,
            "experiment_id": experiment_id,
        }

    sess.user_turn_count = int(sess.user_turn_count or 0) + 1
    session.commit()

    normalized_scenes = []
    for scene in scenes:
        item = dict(scene)
        item.setdefault("scene_id", item.get("id"))
        normalized_scenes.append(item)
    scenes = normalized_scenes

    models = session.query(LLMModel).filter_by(
        workspace_id=bot.workspace_id, model_type="llm", enabled=True
    ).all()
    llm_models = {
        m.id: {"name": m.name, "base_url": m.base_url,
               "model_name": m.model_name, "api_key": m.api_key_encrypted}
        for m in models
    }
    rag_config = resolve_rag_config(config)
    config_version = int(bot.config_version or 1)
    state: WorkflowState = {
        "user_id": user_id,
        "session_id": session_id,
        "bot_id": bot.id,
        "messages": [HumanMessage(content=message)],
        "matched_scenes": [],
        "primary_scene": None,
        "classification_scores": {},
        "intent_recognition_mode": resolve_intent_recognition_mode(config),
        "allow_multi_intent": bool(config.get("allow_multi_intent", False)),
        "allow_multi_scene": bool(config.get("allow_multi_scene", False)),
        "allow_multi_task": bool(config.get("allow_multi_task", False)),
        "aggregation_mode": config.get("aggregation_mode", "primary_with_supplement"),
        "model_strategy": config.get("model_strategy", "fixed"),
        "model_pool": config.get("model_pool", []),
        "_runtime_config": config,
        "_user_turn_count": sess.user_turn_count,
        "rag_context": "",
        "rag_sources": [],
        "rag_trace": [],
        "tool_calls": [],
        "final_response": "",
        "suggestions": [],
        "status": "ok",
        "failure_reason": None,
        "events": [],
        "_all_scenes": scenes,
        "_llm_models": llm_models,
        "_workspace_id": bot.workspace_id,
        "_rag_config": rag_config,
        "_suggestion_enabled": config["suggestion_enabled"],
        "_short_term_memory_enabled": config["short_term_memory_enabled"],
        "_long_term_memory_enabled": config["long_term_memory_enabled"],
        "_user_message_public_id": user_message_id,
        "_channel": channel,
        "_request_id": request_id,
        "_intent_instructions": config.get("intent_instructions", ""),
        "_handoff_keywords": config["handoff_keywords"],
        "_handoff_scene_ids": config["handoff_scene_ids"],
        "_handoff_low_confidence_enabled": config["handoff_low_confidence_enabled"],
        "_handoff_confidence_threshold": config["handoff_confidence_threshold"],
        "_handoff_enabled": config["handoff_enabled"],
        "_handoff_config": config,
        "_handoff_wait_time": config["handoff_wait_time"],
        "_working_hours": config["working_hours"],
        "_failure_policy": config["failure_policy"],
        "_user_role": user_role,
        "_version_id": version_id,
        "_experiment_id": experiment_id,
    }
    bot_config = {
        "bot_id": bot.id,
        "default_llm_model_id": config.get("default_llm_model_id"),
        "default_kb_id": config.get("default_kb_id"),
        "intent_recognition_mode": state["intent_recognition_mode"],
        "allow_multi_intent": state["allow_multi_intent"],
        "allow_multi_scene": state["allow_multi_scene"],
        "allow_multi_task": state["allow_multi_task"],
        "aggregation_mode": state["aggregation_mode"],
        "model_strategy": state["model_strategy"],
        "model_pool": state["model_pool"],
    }
    graph = get_or_compile_graph(
        bot.id, config_version, bot_config, llm_models, scenes, version_id=version_id
    )
    started = time.time()
    try:
        result = graph.invoke(state)
    except Exception as e:
        session.rollback()
        latency = int((time.time() - started) * 1000)
        log_request(
            bot.id, user_id, session_key_value, None, "failure", latency,
            version_id=version_id, experiment_id=experiment_id, request_id=request_id,
        )
        log_event(request_id, bot.id, user_id, session_key_value, "failure", {"error": str(e)})
        raise HTTPException(500, f"Engine error: {e}")

    latency = int((time.time() - started) * 1000)
    result = result if isinstance(result, dict) else {}
    response = result.get("final_response", "")
    primary = result.get("primary_scene") or {}
    scene_id = primary.get("scene_id") or primary.get("id") if isinstance(primary, dict) else None
    events = result.get("events", [])
    status = result.get("status", "ok")
    log_request(
        bot.id, user_id, session_key_value, scene_id, status, latency,
        version_id=version_id, experiment_id=experiment_id,
        model_id=result.get("_model_id"),
        tool_calls=result.get("tool_calls", []),
        rag_sources=result.get("rag_sources", []), request_id=request_id,
    )
    for evt in events:
        log_event(request_id, bot.id, user_id, session_key_value, evt.get("type", "unknown"), evt)

    assistant_message_id = None
    if response:
        assistant_message = add_message(
            session, sess, "assistant", response, scene_id,
            sender_type="bot" if status != "handoff" else "system",
            channel=channel, request_id=request_id, memory_eligible=memory_eligible,
        )
        assistant_message_id = assistant_message.public_id
    if status == "handoff":
        queue_id = next(
            (evt.get("queue_id") for evt in events if evt.get("type") == "handoff_queued"),
            None,
        )
        handoff_status = "pending" if queue_id else "bot_continues"
    else:
        handoff_status = None
    session.commit()

    # Long-term memory extraction runs after the successful assistant message is
    # persisted. Trial/preview channels and handoff/failed statuses skip it;
    # extraction failures do not block the response.
    memory_events = []
    if status in ("ok", "partial") and assistant_message_id:
        try:
            from src.memory.long_term import maybe_extract_for_session
            memory_result = maybe_extract_for_session(
                session, sess, state=state, user_id=user_id, chatbot_id=bot.id,
                channel=channel, request_id=request_id,
            )
            if memory_result and memory_result.get("status") == "success":
                memory_events.append({
                    "type": "memory_extract_success", "added": memory_result["added"],
                    "model_id": memory_result.get("model_id"),
                })
                session.commit()
            elif memory_result:
                memory_events.append({"type": "memory_extract_skipped", **memory_result})
        except Exception as exc:
            memory_events.append({
                "type": "memory_extract_failed", "error": str(exc)[:500],
            })
            session.rollback()

    return {
        "request_id": request_id,
        "session_id": session_id,
        "session_key": session_key_value,
        "user_message_id": user_message_id,
        "assistant_message_id": assistant_message_id,
        "channel": channel,
        "handoff_status": handoff_status,
        "response": response,
        "matched_scene": primary.get("name") if isinstance(primary, dict) else None,
        "matched_scenes": [
            s["name"] for s in result.get("matched_scenes", [])
            if isinstance(s, dict) and s.get("name")
        ],
        "intent_recognition_mode": state["intent_recognition_mode"],
        "scores": result.get("classification_scores", {}),
        "aggregation_mode": state.get("aggregation_mode"),
        "selected_model": result.get("_model_id"),
        "rag_sources": result.get("rag_sources", []),
        "rag_trace": result.get("rag_trace", []),
        "tool_calls": result.get("tool_calls", []),
        "status": result.get("status", "ok"),
        "suggestions": result.get("suggestions", []),
        "events": list(events) + memory_events,
        "version_id": version_id,
        "experiment_id": experiment_id,
    }


@app.post("/api/chat")
def chat(body: ChatRequest, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, body.chatbot_id, user)
        scenes = serialize_scenes(session, bot.id)
        if not scenes:
            raise HTTPException(400, "Chatbot has no scenes configured")
        config = dict(bot.draft_config_json or bot.config or {})
        return _execute_chat(
            session, bot, config, scenes, body.user_id, body.message,
            body.session_id or uuid.uuid4().hex, user.role, channel="console",
        )
    finally:
        session.close()


# ---------------- Trial ----------------

class TrialRequest(PydanticModel):
    message: str
    session_id: str | None = None
    draft_config: dict | None = None
    draft_scenes: list[dict] | None = None


@app.post("/api/trial/{bot_id}")
def trial_chat(bot_id: str, body: TrialRequest, user: UserModel = Depends(require_manager)):
    from src.service.trial import run_trial
    return run_trial(
        bot_id, user.id, body.message, user.role,
        draft_config=body.draft_config, draft_scenes=body.draft_scenes,
        session_id=body.session_id,
    )


# ---------------- Publishing ----------------

@app.post("/api/publish/{bot_id}")
def publish(bot_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        config = dict(bot.draft_config_json or bot.config or {})
        scenes = serialize_scenes(session, bot.id)
        errors = validate_config(config, scenes, session, bot.workspace_id)
        if errors:
            raise HTTPException(400, "; ".join(errors))

        from src.engine.classifier import classify_intent
        failed_cases = []
        for case in session.query(TestCaseModel).filter_by(bot_id=bot.id, enabled=True).all():
            result = classify_intent(case.message, scenes, {})
            primary = result.get("primary") or {}
            actual = primary.get("name") if isinstance(primary, dict) else None
            if case.expected_scene and actual != case.expected_scene:
                failed_cases.append(f"{case.name}: expected {case.expected_scene}, got {actual}")
        if failed_cases:
            raise HTTPException(400, "Publish blocked by test cases: " + "; ".join(failed_cases))

        if not bot.slug or not _is_ascii_slug(bot.slug):
            bot.slug = _generate_slug(bot.name, bot.id)  # 清理历史中文 slug
        version = find_duplicate_version(session, bot.id, config, scenes)
        if version is None:
            version = create_version(
                session, bot, user.id, "publish", config=config, scenes=scenes
            )
        else:
            bot.config_version = version.version_no  # 复用内容完全相同的历史版本
        publish_version(session, bot, version, user.id)
        session.commit()
        log_audit(user.workspace_id, user.id, "publish_bot", "chatbot", bot.id,
                  {"version_id": version.id})
        return {"id": bot.id, "slug": bot.slug, "status": "published",
                "version_id": version.id}
    finally:
        session.close()


@app.post("/api/unpublish/{bot_id}")
def unpublish(bot_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        bot.publish_status = "offline"
        session.query(BotReleaseModel).filter_by(bot_id=bot.id, is_current=True).update({"is_current": False})
        session.query(AbExperimentModel).filter_by(bot_id=bot.id, status="running").update({"status": "stopped"})
        session.commit()
        log_audit(user.workspace_id, user.id, "unpublish_bot", "chatbot", bot.id)
        return {"id": bot.id, "status": "offline"}
    finally:
        session.close()


@app.get("/api/publish/{bot_id}/info")
def publish_info(bot_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        version = session.query(BotVersionModel).filter_by(id=bot.published_version_id).first() if bot.published_version_id else None
        ab = session.query(AbExperimentModel).filter_by(bot_id=bot.id, status="running").first()
        embed_url = f"/embed/{bot.id}" if bot.publish_status == "published" else ""
        keys = list_api_keys(bot.id, user.id)
        # URL 标识只允许 ASCII；历史中文 slug 展示时回退为 bot id（重新发布后会永久修正）
        url_slug = bot.slug if _is_ascii_slug(bot.slug) else bot.id
        return {
            "bot_id": bot.id, "slug": url_slug, "status": bot.publish_status,
            "version_id": bot.published_version_id,
            "version_no": version.version_no if version else None,
            "chat_url": f"/chat/{url_slug}" if bot.publish_status == "published" else "",
            "embed_url": embed_url,
            "embed_code": f'<iframe src="{embed_url}" width="400" height="600" frameborder="0"></iframe>' if embed_url else "",
            "api_keys": keys,
            "ab_test": {"id": ab.id, "traffic_a": ab.traffic_a, "split_by": ab.split_by} if ab else None,
        }
    finally:
        session.close()


# ---------------- Versions / AB / test cases ----------------

@app.get("/api/chatbots/{bot_id}/versions")
def versions(bot_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        return list_versions(session, bot.id)
    finally:
        session.close()


class ArchiveVersionRequest(PydanticModel):
    change_note: str = ""


class VersionEditRequest(PydanticModel):
    change_note: str | None = None
    config: dict | None = None
    scenes: list[dict] | None = None


@app.post("/api/chatbots/{bot_id}/versions/archive")
def archive_bot_version(bot_id: str, body: ArchiveVersionRequest,
                       user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        result = archive_version(session, bot, user.id, body.change_note)
        session.commit()
        version = result["version"]
        if not result["duplicate"]:
            log_audit(user.workspace_id, user.id, "archive_version", "chatbot", bot.id,
                      {"version_no": version.version_no})
        return {
            "id": version.id, "version_no": version.version_no,
            "duplicate": result["duplicate"], "duplicate_no": result["duplicate_no"],
        }
    finally:
        session.close()


@app.put("/api/chatbots/{bot_id}/versions/{version_id}")
def edit_bot_version(bot_id: str, version_id: str, body: VersionEditRequest,
                     user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        version = update_version_record(
            session, bot, version_id,
            change_note=body.change_note, config=body.config, scenes=body.scenes,
        )
        session.commit()
        return {"id": version.id, "version_no": version.version_no, "ok": True}
    finally:
        session.close()


@app.delete("/api/chatbots/{bot_id}/versions/{version_id}")
def remove_bot_version(bot_id: str, version_id: str,
                       user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        result = delete_version_record(session, bot, version_id)
        session.commit()
        log_audit(user.workspace_id, user.id, "delete_version", "chatbot", bot.id,
                  {"version_id": version_id})
        return result
    finally:
        session.close()


@app.get("/api/chatbots/{bot_id}/versions/compare")
def compare_versions_api(bot_id: str, a: str, b: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        _bot_for_user(session, bot_id, user)
        return compare_versions(session, a, b)
    finally:
        session.close()


class RollbackRequest(PydanticModel):
    version_id: str | None = None


@app.post("/api/chatbots/{bot_id}/rollback")
def rollback(bot_id: str, version_id: str | None = None,
             body: RollbackRequest | None = None,
             user: UserModel = Depends(require_manager)):
    target_id = version_id or (body.version_id if body else None)
    if not target_id:
        raise HTTPException(400, "version_id is required")
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        result = rollback_version(session, bot, target_id, user.id)
        session.commit()
        log_audit(user.workspace_id, user.id, "rollback", "chatbot", bot.id, result)
        return result
    finally:
        session.close()


class AbCreate(PydanticModel):
    name: str = "default"
    version_a_id: str
    version_b_id: str
    traffic_a: int = 90
    split_by: str = "user_id"


@app.post("/api/chatbots/{bot_id}/ab-tests")
def create_ab(bot_id: str, body: AbCreate, user: UserModel = Depends(require_manager)):
    if not 0 <= body.traffic_a <= 100:
        raise HTTPException(400, "traffic_a must be between 0 and 100")
    if body.split_by not in ("user_id", "session_id", "api_key"):
        raise HTTPException(400, "Invalid split_by")
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        for vid in (body.version_a_id, body.version_b_id):
            v = session.query(BotVersionModel).filter_by(id=vid, bot_id=bot.id).first()
            if not v:
                raise HTTPException(400, f"Version {vid} not found")
        exp = AbExperimentModel(
            bot_id=bot.id, workspace_id=bot.workspace_id, name=body.name,
            version_a_id=body.version_a_id, version_b_id=body.version_b_id,
            traffic_a=body.traffic_a, split_by=body.split_by,
            created_by=user.id, status="draft",
        )
        session.add(exp)
        session.commit()
        return {"id": exp.id, "status": exp.status}
    finally:
        session.close()


@app.post("/api/ab-tests/{exp_id}/start")
def start_ab(exp_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        exp = session.query(AbExperimentModel).filter_by(id=exp_id).first()
        if not exp or exp.workspace_id != user.workspace_id:
            raise HTTPException(404, "Experiment not found")
        session.query(AbExperimentModel).filter_by(bot_id=exp.bot_id, status="running").update({"status": "paused"})
        exp.status = "running"
        exp.started_at = datetime.utcnow()
        session.commit()
        return {"id": exp.id, "status": exp.status}
    finally:
        session.close()


@app.post("/api/ab-tests/{exp_id}/stop")
def stop_ab(exp_id: str, winner_version_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        exp = session.query(AbExperimentModel).filter_by(id=exp_id).first()
        if not exp or exp.workspace_id != user.workspace_id:
            raise HTTPException(404, "Experiment not found")
        exp.status = "stopped"
        exp.winner_version_id = winner_version_id
        exp.stopped_at = datetime.utcnow()
        session.commit()
        return {"id": exp.id, "status": exp.status}
    finally:
        session.close()


class TestCaseCreate(PydanticModel):
    name: str
    message: str
    expected_scene: str | None = None
    enabled: bool = True


@app.post("/api/chatbots/{bot_id}/test-cases")
def create_test_case(bot_id: str, body: TestCaseCreate, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        case = TestCaseModel(
            bot_id=bot.id, workspace_id=bot.workspace_id, name=body.name,
            message=body.message, expected_scene=body.expected_scene, enabled=body.enabled,
        )
        session.add(case)
        session.commit()
        return {"id": case.id}
    finally:
        session.close()


@app.get("/api/chatbots/{bot_id}/test-cases")
def list_test_cases(bot_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        cases = session.query(TestCaseModel).filter_by(bot_id=bot.id).all()
        return [{"id": c.id, "name": c.name, "message": c.message,
                 "expected_scene": c.expected_scene, "enabled": c.enabled} for c in cases]
    finally:
        session.close()


@app.post("/api/chatbots/{bot_id}/test-cases/run")
def run_test_cases(bot_id: str, user: UserModel = Depends(require_manager)):
    from src.engine.classifier import classify_intent
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        scenes = serialize_scenes(session, bot.id)
        cases = session.query(TestCaseModel).filter_by(bot_id=bot.id, enabled=True).all()
        results = []
        for case in cases:
            result = classify_intent(case.message, scenes, {})
            primary = result.get("primary") or {}
            actual = primary.get("name") if isinstance(primary, dict) else None
            passed = not case.expected_scene or actual == case.expected_scene
            results.append({"id": case.id, "name": case.name, "expected": case.expected_scene,
                            "actual": actual, "passed": passed})
        return {"passed": all(r["passed"] for r in results), "results": results}
    finally:
        session.close()


# ---------------- Tools ----------------

class ToolCreate(PydanticModel):
    name: str
    description: str = ""
    tool_type: str = "http"
    endpoint: str | None = None
    method: str = "GET"
    headers: dict = {}
    params_schema: dict = {}


@app.post("/api/tools")
def create_tool(body: ToolCreate, user: UserModel = Depends(require_manager)):
    if body.tool_type not in ("http", "builtin", "custom"):
        raise HTTPException(400, "Invalid tool_type")
    if body.tool_type == "http" and not body.endpoint:
        raise HTTPException(400, "HTTP tool requires endpoint")
    session = _session_scope()
    try:
        tool = ToolModel(
            workspace_id=user.workspace_id, name=body.name, description=body.description,
            tool_type=body.tool_type, endpoint=body.endpoint, method=body.method,
            headers_json=body.headers, params_schema_json=body.params_schema,
            created_by=user.id,
        )
        session.add(tool)
        session.commit()
        return {"id": tool.id, "name": tool.name}
    finally:
        session.close()


@app.get("/api/tools")
def list_tools(user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        tools = session.query(ToolModel).filter_by(workspace_id=user.workspace_id).all()
        return [{"id": t.id, "name": t.name, "description": t.description,
                 "tool_type": t.tool_type, "endpoint": t.endpoint, "method": t.method}
                for t in tools]
    finally:
        session.close()


@app.delete("/api/tools/{tool_id}")
def delete_tool(tool_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        tool = session.query(ToolModel).filter_by(id=tool_id, workspace_id=user.workspace_id).first()
        if not tool:
            raise HTTPException(404, "Tool not found")
        session.delete(tool)
        session.commit()
        return {"ok": True}
    finally:
        session.close()


class MCPServerCreate(PydanticModel):
    name: str
    transport: str = "sse"
    endpoint: str | None = None
    command: str | None = None
    headers: dict = {}
    enabled: bool = True
    description: str = ""


@app.get("/api/mcp-servers")
def list_mcp_servers(user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        rows = session.query(MCPServerModel).filter_by(workspace_id=user.workspace_id).all()
        return [{"id": r.id, "name": r.name, "transport": r.transport,
                 "endpoint": r.endpoint, "command": r.command,
                 "enabled": r.enabled, "description": r.description}
                for r in rows]
    finally:
        session.close()


@app.post("/api/mcp-servers")
def create_mcp_server(body: MCPServerCreate, user: UserModel = Depends(require_manager)):
    if body.transport not in ("sse", "http", "stdio"):
        raise HTTPException(400, "transport must be sse, http or stdio")
    if body.transport in ("sse", "http") and not body.endpoint:
        raise HTTPException(400, "SSE/HTTP MCP server requires endpoint")
    if body.transport == "stdio" and not body.command:
        raise HTTPException(400, "stdio MCP server requires command")
    session = _session_scope()
    try:
        server = MCPServerModel(
            workspace_id=user.workspace_id, name=body.name, transport=body.transport,
            endpoint=body.endpoint, command=body.command, headers_json=body.headers,
            enabled=body.enabled, description=body.description, created_by=user.id,
        )
        session.add(server)
        session.commit()
        return {"id": server.id, "name": server.name}
    finally:
        session.close()


@app.delete("/api/mcp-servers/{server_id}")
def delete_mcp_server(server_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        server = session.query(MCPServerModel).filter_by(
            id=server_id, workspace_id=user.workspace_id
        ).first()
        if not server:
            raise HTTPException(404, "MCP server not found")
        session.delete(server)
        session.commit()
        return {"ok": True}
    finally:
        session.close()


class ToolBind(PydanticModel):
    tool_id: str
    enabled: bool = True
    params: dict = {}
    permission_scope: dict = {"type": "all", "values": []}
    failure_policy: dict = {}
    idempotent: bool = False


@app.post("/api/scenes/{scene_id}/tools")
def bind_tool(scene_id: str, body: ToolBind, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        scene = session.query(SceneModel).filter_by(id=scene_id).first()
        if not scene:
            raise HTTPException(404, "Scene not found")
        _bot_for_user(session, scene.chatbot_id, user)
        tool = session.query(ToolModel).filter_by(id=body.tool_id, workspace_id=user.workspace_id).first()
        if not tool:
            raise HTTPException(404, "Tool not found")
        policy = dict(body.failure_policy or {})
        policy["idempotent"] = body.idempotent
        if policy.get("action") in ("", "inherit"):
            policy.pop("action", None)
        policy_errors = validate_runtime_config({"failure_policy": {"tool": policy}})
        if policy_errors:
            raise HTTPException(400, "; ".join(policy_errors))
        binding = SceneToolModel(
            scene_id=scene_id, tool_id=body.tool_id, enabled=body.enabled,
            params_json=body.params, permission_scope_json=body.permission_scope,
            failure_policy_json=policy,
        )
        session.add(binding)
        session.commit()
        invalidate_graph_cache(scene.chatbot_id)
        return {"id": binding.id}
    finally:
        session.close()


@app.get("/api/scenes/{scene_id}/tools")
def list_scene_tools(scene_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        rows = session.query(SceneToolModel, ToolModel).join(
            ToolModel, SceneToolModel.tool_id == ToolModel.id
        ).filter(SceneToolModel.scene_id == scene_id).all()
        return [{"id": b.id, "tool_id": t.id, "name": t.name, "enabled": b.enabled,
                 "method": t.method, "params": b.params_json,
                 "permission_scope": b.permission_scope_json,
                 "failure_policy": b.failure_policy_json or {}} for b, t in rows]
    finally:
        session.close()


class ToolBindingUpdate(PydanticModel):
    enabled: bool | None = None
    params: dict | None = None
    permission_scope: dict | None = None
    failure_policy: dict | None = None
    idempotent: bool | None = None


@app.put("/api/scene-tools/{binding_id}")
def update_tool_binding(binding_id: str, body: ToolBindingUpdate,
                        user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        binding = session.query(SceneToolModel).filter_by(id=binding_id).first()
        if not binding:
            raise HTTPException(404, "Binding not found")
        scene = session.query(SceneModel).filter_by(id=binding.scene_id).first()
        if not scene:
            raise HTTPException(404, "Scene not found")
        _bot_for_user(session, scene.chatbot_id, user)
        updates = body.model_dump(exclude_unset=True)
        if "idempotent" in updates or "failure_policy" in updates:
            policy = dict(updates.get("failure_policy", binding.failure_policy_json) or {})
            if "idempotent" in updates:
                policy["idempotent"] = updates["idempotent"]
            if policy.get("action") in ("", "inherit"):
                policy.pop("action", None)
            errors = validate_runtime_config({"failure_policy": {"tool": policy}})
            if errors:
                raise HTTPException(400, "; ".join(errors))
            binding.failure_policy_json = policy
        if "enabled" in updates:
            binding.enabled = updates["enabled"]
        if "params" in updates:
            binding.params_json = updates["params"]
        if "permission_scope" in updates:
            binding.permission_scope_json = updates["permission_scope"]
        session.commit()
        invalidate_graph_cache(scene.chatbot_id)
        return {"id": binding.id, "failure_policy": binding.failure_policy_json}
    finally:
        session.close()


@app.delete("/api/scene-tools/{binding_id}")
def unbind_tool(binding_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        binding = session.query(SceneToolModel).filter_by(id=binding_id).first()
        if not binding:
            raise HTTPException(404, "Binding not found")
        scene = session.query(SceneModel).filter_by(id=binding.scene_id).first()
        bot_id = scene.chatbot_id if scene else None
        session.delete(binding)
        session.commit()
        if bot_id:
            invalidate_graph_cache(bot_id)
        return {"ok": True}
    finally:
        session.close()


# ---------------- Handoff queue ----------------

@app.get("/api/handoff/queue")
def handoff_queue(bot_id: str | None = None, status: str | None = None,
                  user: UserModel = Depends(require_manager)):
    expire_stale(_session_scope())
    session = _session_scope()
    try:
        return list_queue(session, bot_id, user.workspace_id, status)
    finally:
        session.close()


@app.post("/api/handoff/{queue_id}/take")
def take_handoff(queue_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        return take_queue_item(session, queue_id, user)
    finally:
        session.close()


@app.post("/api/handoff/{queue_id}/resolve")
def resolve_handoff(queue_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        return resolve_queue_item(session, queue_id, user)
    finally:
        session.close()


# ---------------- API keys ----------------

class ApiKeyCreate(PydanticModel):
    name: str = "default"


@app.post("/api/chatbots/{bot_id}/api-keys")
def create_api_key(bot_id: str, body: ApiKeyCreate, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        bot = _bot_for_user(session, bot_id, user)
        if bot.publish_status != "published":
            raise HTTPException(400, "Bot must be published")
    finally:
        session.close()
    raw = generate_api_key(bot_id, user.id, body.name)
    log_audit(user.workspace_id, user.id, "create_api_key", "chatbot", bot_id)
    return {"key": raw, "message": "Save this key now. It won't be shown again."}


@app.get("/api/chatbots/{bot_id}/api-keys")
def get_api_keys(bot_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        _bot_for_user(session, bot_id, user)
    finally:
        session.close()
    return list_api_keys(bot_id, user.id)


@app.delete("/api/api-keys/{key_id}")
def revoke_key(key_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        key = session.query(ApiKeyModel).filter_by(id=key_id).first()
        if not key:
            raise HTTPException(404, "API key not found")
        bot = _bot_for_user(session, key.bot_id, user)
    finally:
        session.close()
    result = revoke_api_key(key_id, user.id)
    log_audit(user.workspace_id, user.id, "revoke_api_key", "chatbot", bot.id)
    return result


# ---------------- Public chat ----------------

class PublicChatRequest(PydanticModel):
    message: str
    user_id: str = "anonymous"
    session_id: str | None = None
    channel: str = "web"
    preview: bool = False


@app.post("/api/public/chat/{identifier}")
async def public_chat(identifier: str, body: PublicChatRequest,
                      x_api_key: str | None = Header(None, alias="X-API-Key")):
    session = _session_scope()
    try:
        bot = get_published_by_slug(identifier)
        if not bot:
            candidate = session.query(ChatbotModel).filter_by(id=identifier).first()
            if not candidate or candidate.publish_status != "published":
                raise HTTPException(404, "Bot not found or not published")
            if x_api_key and not _verify_api_key(session, x_api_key, candidate.id):
                raise HTTPException(401, "Invalid API key")
            bot = candidate

        split_value = x_api_key or body.user_id or body.session_id or identifier
        runtime = resolve_runtime_version(session, bot, split_value)
        config = runtime["config"]
        scenes = runtime["scenes"] or serialize_scenes(session, bot.id)
        if not scenes:
            raise HTTPException(400, "Bot has no published scenes")
        channel = "preview" if body.preview else ("embed" if body.channel == "embed" else "web")
        user_id = f"preview:{body.user_id}" if body.preview else body.user_id
        return _execute_chat(
            session, bot, config, scenes, user_id, body.message,
            body.session_id or uuid.uuid4().hex, "member",
            version_id=runtime["version_id"], experiment_id=runtime["experiment_id"],
            channel=channel,
        )
    finally:
        session.close()


# ---------------- Feedback ----------------

class FeedbackCreate(PydanticModel):
    message_id: str
    user_id: str
    session_key: str
    rating: int


@app.post("/api/feedback")
def create_feedback(body: FeedbackCreate, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        fb = FeedbackModel(
            message_id=body.message_id, user_id=body.user_id,
            session_key=body.session_key, rating=body.rating,
        )
        session.add(fb)
        session.commit()
        log_event(None, None, body.user_id, body.session_key, "feedback",
                  {"message_id": body.message_id, "rating": body.rating})
        return {"ok": True}
    finally:
        session.close()


@app.get("/api/feedback/{message_id}")
def get_feedback(message_id: str, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        rows = session.query(FeedbackModel).filter_by(message_id=message_id).all()
        return [{"id": f.id, "rating": f.rating, "user_id": f.user_id} for f in rows]
    finally:
        session.close()


# ---------------- Analytics / audit ----------------

@app.get("/api/analytics/dashboard")
def dashboard(time_range: str = "7d", bot_id: str | None = None,
              scene_id: str | None = None, model_id: str | None = None,
              status: str | None = None, event_type: str | None = None,
              start_date: str | None = None, end_date: str | None = None,
              user: UserModel = Depends(require_manager)):
    return get_dashboard(user.id, time_range, bot_id, scene_id, model_id,
                         status, event_type, start_date, end_date)


@app.get("/api/analytics/scene-distribution")
def scene_distribution(time_range: str = "7d", bot_id: str | None = None,
                       scene_id: str | None = None, model_id: str | None = None,
                       status: str | None = None, event_type: str | None = None,
                       start_date: str | None = None, end_date: str | None = None,
                       user: UserModel = Depends(require_manager)):
    return get_scene_distribution(user.id, time_range, bot_id, scene_id, model_id,
                                  status, event_type, start_date, end_date)


@app.get("/api/analytics/events")
def events(time_range: str = "7d", bot_id: str | None = None,
           event_type: str | None = None, start_date: str | None = None,
           end_date: str | None = None, user: UserModel = Depends(require_manager)):
    return get_event_breakdown(user.id, time_range, bot_id, event_type, start_date, end_date)


@app.get("/api/analytics/trend")
def trend(metric: str = "messages", time_range: str = "7d", bot_id: str | None = None,
          start_date: str | None = None, end_date: str | None = None,
          user: UserModel = Depends(require_manager)):
    return get_trend(user.id, metric, time_range, bot_id, start_date, end_date)


@app.get("/api/analytics/details")
def details(time_range: str = "7d", bot_id: str | None = None,
            scene_id: str | None = None, model_id: str | None = None,
            status: str | None = None, event_type: str | None = None,
            start_date: str | None = None, end_date: str | None = None,
            limit: int = 100, user: UserModel = Depends(require_manager)):
    return get_request_details(user.id, time_range, bot_id, scene_id, model_id,
                               status, event_type, start_date, end_date, limit)


@app.get("/api/analytics/replay/{request_id}")
def replay(request_id: str, user: UserModel = Depends(require_manager)):
    return get_replay(user.id, request_id)


@app.get("/api/analytics/export")
def analytics_export(time_range: str = "7d", bot_id: str | None = None,
                     start_date: str | None = None, end_date: str | None = None,
                     user: UserModel = Depends(require_manager)):
    content = export_csv(user.id, time_range=time_range, bot_id=bot_id,
                         start_date=start_date, end_date=end_date)
    return Response(content=content, media_type="text/csv")


@app.get("/api/analytics/bots")
def analytics_bots(user: UserModel = Depends(require_manager)):
    return get_bot_list_for_user(user.id)


@app.get("/api/audit-logs")
def audit_logs(limit: int = 100, user: UserModel = Depends(require_manager)):
    session = _session_scope()
    try:
        rows = session.query(AuditLogModel).filter_by(workspace_id=user.workspace_id)\
            .order_by(AuditLogModel.created_at.desc()).limit(limit).all()
        return [{"id": r.id, "action": r.action, "resource_type": r.resource_type,
                 "resource_id": r.resource_id, "detail": r.detail_json,
                 "created_at": str(r.created_at)} for r in rows]
    finally:
        session.close()


# ---------------- Pages ----------------

@app.get("/")
def spa_page():
    vue_index = DEMO_DIR / "vue" / "index.html"
    if vue_index.exists():
        return FileResponse(vue_index)
    spa = DEMO_DIR / "index.html"
    if spa.exists():
        return FileResponse(spa)
    raise HTTPException(404, "SPA page not found")


@app.get("/chat/{bot_slug}")
def public_chat_page(bot_slug: str):
    bot = get_published_by_slug(bot_slug)
    if not bot:  # 兼容直接用 bot id 访问
        bot = get_published_by_id(bot_slug)
    if not bot:
        raise HTTPException(404, "Bot not found or not published")
    embed = DEMO_DIR / "embed.html"
    if embed.exists():
        return FileResponse(embed)
    raise HTTPException(404, "Embed page not found")


@app.get("/embed/{bot_id}")
def embed_page(bot_id: str):
    session = _session_scope()
    try:
        bot = session.query(ChatbotModel).filter_by(id=bot_id, publish_status="published").first()
        if not bot:
            raise HTTPException(404, "Bot not found or not published")
    finally:
        session.close()
    embed = DEMO_DIR / "embed.html"
    if embed.exists():
        return FileResponse(embed)
    raise HTTPException(404, "Embed page not found")


vue_assets = DEMO_DIR / "vue" / "assets"
if vue_assets.exists():
    app.mount("/assets", StaticFiles(directory=str(vue_assets)), name="vue-assets")

app.mount("/static", StaticFiles(directory=str(DEMO_DIR)), name="static")
