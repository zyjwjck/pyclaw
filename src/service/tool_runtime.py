"""HTTP tool execution with scope checks and explicit failure policies."""
from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy.orm import Session

from src.guard.failure import CapabilityError, classify_http_error, execute_capability
from src.storage.models import SceneToolModel, ToolModel, get_db_session


def _resolve_env(value: str) -> str:
    if value.startswith("${") and value.endswith("}"):
        import os
        return os.getenv(value[2:-1], "")
    return value


def _validate_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Invalid tool URL")


def execute_tool(
    tool: ToolModel,
    params: dict,
    config: dict,
    timeout: int = 30,
    policy: dict | None = None,
    idempotent: bool = False,
) -> dict:
    method = (tool.method or "POST").upper()
    url = tool.url
    headers = {k: _resolve_env(str(v)) for k, v in (tool.headers_json or {}).items()}
    auth = tool.auth_config_json or {}
    if auth.get("type") == "bearer":
        headers["Authorization"] = f"Bearer {_resolve_env(auth.get('token', ''))}"
    elif auth.get("type") == "api_key":
        headers[auth.get("header", "X-API-Key")] = _resolve_env(auth.get("key", ""))

    def do_call():
        _validate_url(url)
        with httpx.Client(timeout=timeout) as client:
            if method == "GET":
                response = client.get(url, params=params, headers=headers)
            else:
                response = client.request(method, url, json=params, headers=headers)
            if response.status_code >= 400:
                category, retryable = classify_http_error(response.status_code)
                raise CapabilityError(
                    "tool", tool.name, f"HTTP {response.status_code}: {response.text[:300]}",
                    error_category=category, retryable=retryable,
                )
            try:
                return response.json()
            except Exception:
                return {"text": response.text[:4000]}

    result = execute_capability(
        "tool", tool.name, policy, do_call,
        method=method, idempotent=idempotent,
    )
    return {
        "status": result.status,
        "success": result.status == "success",
        "data": result.value if result.status == "success" else None,
        "response": result.response,
        "events": result.events,
        "attempts": result.attempts,
        "error_category": result.error_category,
    }


def check_permission(permission_scope: dict, user_role: str) -> bool:
    if not permission_scope or permission_scope.get("type", "all") == "all":
        return True
    if permission_scope.get("type") == "roles":
        return user_role in permission_scope.get("values", [])
    return True


def invoke_scene_tools(
    state: dict, scene: dict
) -> tuple[str, list[dict], list[dict], bool]:
    """Invoke enabled scene tools.

    Returns (context, events, tool_calls, hard_failure). A skipped/degraded
    tool does not stop answer generation; failed/fallback does.
    """
    bot_id = state["bot_id"]
    scene_id = scene.get("scene_id") or scene.get("id")
    user_role = state.get("_user_role", "member")
    global_policy = (state.get("_failure_policy") or {}).get("tool", {})
    events: list[dict] = []
    tool_calls: list[dict] = []
    context_parts: list[str] = []
    hard_failure = False

    db: Session = next(get_db_session())
    try:
        bindings = (
            db.query(SceneToolModel, ToolModel)
            .join(ToolModel, ToolModel.id == SceneToolModel.tool_id)
            .filter(SceneToolModel.scene_id == scene_id, SceneToolModel.enabled.is_(True))
            .all()
        )
        for binding, tool in bindings:
            if not check_permission(binding.permission_scope_json or {}, user_role):
                events.append({
                    "type": "tool_permission_denied", "tool_id": tool.id,
                    "tool_name": tool.name, "status": "skipped",
                })
                tool_calls.append({
                    "tool_id": tool.id, "name": tool.name,
                    "status": "skipped", "error_category": "permission_denied",
                })
                continue

            params = dict(binding.params_json or {})
            for key, value in list(params.items()):
                if isinstance(value, str) and value == "{{user_message}}":
                    params[key] = state["messages"][-1].content if state.get("messages") else ""
                elif isinstance(value, str) and value == "{{user_id}}":
                    params[key] = state["user_id"]
            binding_policy = dict(binding.failure_policy_json or {})
            idempotent = bool(binding_policy.pop("idempotent", False))
            action = binding_policy.get("action")
            policy = global_policy if not action or action == "inherit" else {
                **global_policy, **binding_policy,
            }
            started = time.time()
            result = execute_tool(
                tool, params, tool.config_json or {},
                policy=policy, idempotent=idempotent,
            )
            events.extend(result["events"])
            call = {
                "tool_id": tool.id, "name": tool.name,
                "status": "success" if result["success"] else result["status"],
                "attempts": result["attempts"],
                "error_category": result.get("error_category"),
                "latency_ms": int((time.time() - started) * 1000),
            }
            tool_calls.append(call)
            if result["success"]:
                serialized = json.dumps(result["data"], ensure_ascii=False, default=str)
                context_parts.append(f"[{tool.name}]\n{serialized[:6000]}")
            elif result["status"] in ("skipped", "degraded"):
                context_parts.append(f"[{tool.name} unavailable; no result was supplied]")
            else:
                hard_failure = True
                break
    finally:
        db.close()

    return "\n\n".join(context_parts), events, tool_calls, hard_failure
