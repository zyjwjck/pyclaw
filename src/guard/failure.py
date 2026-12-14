"""Failure classification and explicit RAG/tool policy execution."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from src.service.configuration import DEFAULT_FAILURE_MESSAGES


class CapabilityError(RuntimeError):
    """A structured capability failure with retry and side-effect metadata."""

    def __init__(
        self,
        category: str,
        target: str,
        message: str,
        *,
        error_category: str = "upstream_error",
        retryable: bool = True,
        result_unknown: bool = False,
    ):
        super().__init__(message)
        self.category = category
        self.target = target
        self.error_category = error_category
        self.retryable = retryable
        self.result_unknown = result_unknown


@dataclass
class CapabilityResult:
    status: str  # success | failed | degraded | skipped | fallback
    value: Any = None
    response: str = ""
    events: list[dict] = field(default_factory=list)
    attempts: int = 0
    error_category: str | None = None


def classify_http_error(status_code: int) -> tuple[str, bool]:
    if status_code == 429:
        return "rate_limit", True
    if status_code >= 500:
        return "upstream_5xx", True
    if status_code == 408:
        return "timeout", True
    if status_code in (401, 403):
        return "permission_denied", False
    if status_code in (400, 404, 409, 422):
        return "invalid_request", False
    return "upstream_error", False


def execute_capability(
    category: str,
    target: str,
    policy: dict | None,
    fn: Callable[[], Any],
    *,
    method: str = "GET",
    idempotent: bool = False,
    timeout_error: bool = False,
) -> CapabilityResult:
    """Execute one RAG/tool operation and apply its explicit failure policy.

    `retries` means extra attempts after the first. Non-idempotent HTTP methods
    never retry unless the binding explicitly declares idempotence.
    """
    policy = policy or {}
    action = policy.get("action", "none")
    if action in ("", "inherit"):
        action = "none"
    retries = max(0, int(policy.get("retries") or 0)) if action != "none" else 0
    fallback_msg = str(policy.get("fallback_msg") or "")
    method = method.upper()
    safe_method = method in ("GET", "HEAD", "OPTIONS")
    retry_allowed_by_method = safe_method or idempotent
    events: list[dict] = []
    attempts = 0
    started = time.time()
    last_error: Exception | None = None
    error_category = "upstream_error"
    result_unknown = timeout_error and not retry_allowed_by_method

    for attempt in range(retries + 1):
        attempts = attempt + 1
        attempt_started = time.time()
        try:
            value = fn()
            return CapabilityResult(
                status="success", value=value, attempts=attempts, events=events
            )
        except CapabilityError as exc:
            last_error = exc
            error_category = exc.error_category
            retryable = exc.retryable
            result_unknown = exc.result_unknown or result_unknown
        except Exception as exc:
            last_error = exc
            name = type(exc).__name__.lower()
            text = str(exc).lower()
            if "timeout" in name or "timed out" in text:
                error_category, retryable = "timeout", True
                result_unknown = not retry_allowed_by_method
            elif "connect" in name or "connection" in text:
                error_category, retryable = "connection_error", True
            else:
                error_category, retryable = "upstream_error", False

        can_retry = (
            attempt < retries and retryable and retry_allowed_by_method
        )
        events.append({
            "type": "capability_attempt_failed",
            "category": category,
            "target": target,
            "attempt": attempts,
            "error_category": error_category,
            "error": str(last_error)[:500],
            "retry_scheduled": bool(can_retry),
            "result_unknown": bool(result_unknown),
            "latency_ms": int((time.time() - attempt_started) * 1000),
        })
        if not can_retry:
            break
        time.sleep(min(0.2 * (attempt + 1), 1.0))

    final_action = action
    status = "failed"
    response = ""
    if action == "degrade_to_no_rag" and category == "rag":
        status = "degraded"
        response = "知识检索暂时不可用，本轮未使用知识库。"
    elif action == "continue_without_result" and category == "tool":
        status = "skipped"
        response = f"工具 {target} 未返回结果，本轮未使用该工具。"
    elif action == "fallback_message":
        status = "fallback"
        response = fallback_msg or DEFAULT_FAILURE_MESSAGES.get(
            category, "服务暂时不可用，请稍后重试。"
        )
    else:
        final_action = "none"
        response = fallback_msg or DEFAULT_FAILURE_MESSAGES.get(
            category, "服务暂时不可用，请稍后重试。"
        )
        if category == "rag" and not fallback_msg:
            response = "知识检索暂时不可用，请稍后重试；本轮未生成无依据回答。"
        elif category == "tool" and not fallback_msg:
            response = "工具服务暂时不可用，请稍后重试；本轮未伪造工具结果。"

    events.append({
        "type": "capability_failure_final",
        "category": category,
        "target": target,
        "status": status,
        "action": final_action,
        "attempts": attempts,
        "error_category": error_category,
        "result_unknown": bool(result_unknown),
        "latency_ms": int((time.time() - started) * 1000),
    })
    return CapabilityResult(
        status=status, response=response, events=events,
        attempts=attempts, error_category=error_category,
    )


class FailureHandler:
    """Legacy model retry helper retained for existing external callers/tests."""

    def __init__(self, policy: dict):
        self.policy = policy or {}

    def execute_with_retry(
        self,
        category: str,
        fn: Callable[[], Any],
        models_pool: list[str] | None = None,
        llm_models: dict[str, dict] | None = None,
    ) -> dict:
        cat_policy = self.policy.get(category, {"action": "fallback"})
        max_retries = int(cat_policy.get("retries", 1) or 0)
        fallback_msg = cat_policy.get("fallback_msg", "服务暂时不可用，请稍后重试。")
        events = []
        last_error = None
        for attempt in range(max_retries + 1):
            try:
                value = fn()
                return {"success": True, "value": value, "fallback": None, "events": events}
            except Exception as exc:
                last_error = str(exc)
                events.append({
                    "type": "failure", "category": category,
                    "attempt": attempt + 1, "error": last_error,
                })
                if attempt < max_retries:
                    time.sleep(0.05)
        return {
            "success": False, "value": None,
            "fallback": fallback_msg, "events": events,
        }
