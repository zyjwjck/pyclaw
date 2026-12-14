"""LLM caller with model strategy and auto-switch on failure."""
from __future__ import annotations

import os
from typing import Any

from src.engine.state import WorkflowState, SceneInfo
from src.config.settings import DEFAULT_BASE_URL, DEFAULT_MODEL


def _get_llm_client(model_config: dict) -> Any:
    """Create an OpenAI-compatible client from model config."""
    from openai import OpenAI
    return OpenAI(
        base_url=model_config.get("base_url", DEFAULT_BASE_URL),
        api_key=model_config.get("api_key", os.getenv("LLM_API_KEY", "")),
    )


def _latest_user_text(state: dict) -> str:
    """Pull the newest human message text out of state messages."""
    msgs = state.get("messages") or []
    for msg in reversed(msgs):
        role = getattr(msg, "type", None) or getattr(msg, "role", None)
        if role in ("human", "user"):
            content = getattr(msg, "content", msg)
            if isinstance(content, str):
                return content
    return ""


def _ordered_candidates(
    state: WorkflowState, scene: SceneInfo, llm_models: dict[str, dict]
) -> list[str | None]:
    """Return the initial model and backup successor in request order."""
    config = state.get("_runtime_config") or {}

    def usable(mid: str | None) -> bool:
        return bool(mid) and mid in llm_models

    scene_model = scene.get("llm_model_id")
    if scene_model and scene_model not in llm_models:
        scene_model = None

    primary = scene_model or config.get("primary_model") or config.get("default_llm_model_id")
    if primary is None:
        # 兼容旧配置：未显式指定主模型时回落到模型池第一个
        pool = [mid for mid in state.get("model_pool", []) if mid in llm_models]
        primary = pool[0] if pool else None
    primary = primary if usable(primary) else None

    # 上下文长度策略：超过阈值时切换到升级模型
    if primary is not None and config.get("context_strategy") in ("230k", "1m"):
        upgrade = config.get("char_upgrade_model")
        threshold = int(config.get("char_threshold") or 0)
        if usable(upgrade) and upgrade != primary and len(_latest_user_text(state)) > threshold:
            primary = upgrade

    candidates: list[str | None] = [primary]
    backup = config.get("backup_model")
    if usable(backup) and backup != primary:
        candidates.append(backup)
    elif config.get("model_failover") == "next_model":
        # 兼容旧配置：模型池按顺序逐个尝试
        pool = [mid for mid in state.get("model_pool", []) if mid in llm_models]
        start = pool.index(primary) + 1 if primary in pool else 0
        candidates.extend(mid for mid in pool[start:] if mid != primary)
    return candidates


def classify_model_error(exc: Exception) -> tuple[str, bool]:
    """Return (error_category, failover_allowed)."""
    status = getattr(exc, "status_code", None) or getattr(exc, "http_status", None)
    if status == 429:
        return "rate_limit", True
    if isinstance(status, int) and status >= 500:
        return "upstream_5xx", True
    if status in (408, 409):
        return "timeout", True
    if status in (400, 404, 422):
        return "invalid_request", False
    if status in (401, 403):
        return "auth_error", False
    name = type(exc).__name__.lower()
    message = str(exc).lower()
    if "timeout" in name or "timed out" in message or "timeout" in message:
        return "timeout", True
    if "429" in message or "rate limit" in message:
        return "rate_limit", True
    if "connection" in name or "apiconnection" in name or "connection" in message:
        return "connection_error", True
    return "unknown", False


def resolve_support_model(state: dict | None = None):
    """Resolve a model for classification, suggestions and memory extraction.

    Returns (OpenAI-compatible client, model_name, model_id). Database models
    are workspace-scoped and enabled-only; environment config is last fallback.
    """
    state = state or {}
    models = state.get("_llm_models")
    if models is None and state.get("_workspace_id"):
        from src.storage.models import LLMModel, get_db_session
        db = next(get_db_session())
        try:
            rows = db.query(LLMModel).filter_by(
                workspace_id=state["_workspace_id"], model_type="llm", enabled=True
            ).all()
            models = {
                m.id: {"name": m.name, "base_url": m.base_url,
                       "model_name": m.model_name, "api_key": m.api_key_encrypted}
                for m in rows
            }
        finally:
            db.close()
    models = models or {}
    config = state.get("_runtime_config") or {}
    preferred = state.get("_support_model_id") or config.get("default_llm_model_id")
    if preferred not in models:
        preferred = next(iter(models), None)
    if preferred:
        model_config = models[preferred]
        return (
            _get_llm_client(model_config),
            model_config.get("model_name", DEFAULT_MODEL),
            preferred,
        )

    api_key = os.getenv("LLM_API_KEY", "")
    if not api_key:
        return None, None, None
    model_config = {
        "base_url": os.getenv("LLM_BASE_URL", DEFAULT_BASE_URL),
        "api_key": api_key,
    }
    return _get_llm_client(model_config), os.getenv("LLM_MODEL", DEFAULT_MODEL), None


def _build_messages(state: WorkflowState, system_prompt: str) -> list[dict]:
    messages = [{"role": "system", "content": system_prompt}]
    for msg in state.get("messages", []):
        role = "user" if hasattr(msg, "type") and msg.type == "human" else "assistant"
        messages.append({"role": role, "content": msg.content})
    return messages


def call_llm(state: WorkflowState, scene: SceneInfo, system_prompt: str) -> tuple[str, str | None, list[dict]]:
    """Call the selected model, optionally retrying or failing over for real."""
    import time

    llm_models = state.get("_llm_models", {})
    config = state.get("_runtime_config") or {}
    messages = _build_messages(state, system_prompt)
    candidates = _ordered_candidates(state, scene, llm_models)
    events: list[dict] = []
    attempts: list[dict] = []
    last_error: Exception | None = None
    first_model = candidates[0] if candidates else None

    if first_model is None:
        return _call_with_env(state, scene, system_prompt, events)

    for model_id in candidates:
        if model_id is None:
            continue
        model_config = llm_models[model_id]
        started = time.time()
        try:
            value = _do_call(model_id, messages, model_config, system_prompt)
            if attempts:
                events.append({
                    "type": "model_switch", "from": attempts[0]["model_id"],
                    "to": model_id, "attempts": attempts,
                })
            return value, model_id, events + [{
                "type": "model_selected", "model_id": model_id,
                "latency_ms": int((time.time() - started) * 1000),
            }]
        except Exception as exc:
            last_error = exc
            category, failover_allowed = classify_model_error(exc)
            attempt = {
                "model_id": model_id, "error_category": category,
                "error": str(exc)[:500], "failover_allowed": failover_allowed,
                "latency_ms": int((time.time() - started) * 1000),
            }
            attempts.append(attempt)
            events.append({"type": "model_failure", **attempt})
            backup_configured = bool(config.get("backup_model"))
            if (not failover_allowed or config.get("model_failover") != "next_model") \
                    and not backup_configured:
                break

    events.append({
        "type": "model_all_candidates_failed", "attempts": attempts,
        "error": str(last_error)[:500] if last_error else "no available model",
    })
    return "抱歉，模型服务暂时不可用，请稍后重试。", first_model, events


def _do_call(model_id: str, messages: list[dict], model_config: dict, system_prompt: str) -> str:
    """Execute a single LLM call."""
    client = _get_llm_client(model_config)
    response = client.chat.completions.create(
        model=model_config.get("model_name", DEFAULT_MODEL),
        messages=messages,
        temperature=0.7,
    )
    return response.choices[0].message.content


def _call_with_env(state: WorkflowState, scene: SceneInfo,
                   system_prompt: str, events: list[dict]) -> tuple[str, None, list[dict]]:
    """Call LLM using environment-configured default model."""
    base_url = os.getenv("LLM_BASE_URL", DEFAULT_BASE_URL)
    model = os.getenv("LLM_MODEL", DEFAULT_MODEL)
    api_key = os.getenv("LLM_API_KEY", "")

    if not api_key:
        return "未配置大模型，请设置 LLM_API_KEY 环境变量。", None, events + [{
            "type": "failure", "category": "model", "detail": "no_api_key"
        }]

    from openai import OpenAI
    client = OpenAI(base_url=base_url, api_key=api_key)
    messages = [{"role": "system", "content": system_prompt}]
    for msg in state.get("messages", []):
        role = "user" if hasattr(msg, "type") and msg.type == "human" else "assistant"
        messages.append({"role": role, "content": msg.content})

    response = client.chat.completions.create(
        model=model,
        messages=messages,
        temperature=0.7,
    )
    return response.choices[0].message.content, None, events