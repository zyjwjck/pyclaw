"""RAG/tool failure policy branches and safe retry rules."""
from src.guard.failure import CapabilityError, execute_capability


def _timeout():
    raise TimeoutError("upstream timed out")


def test_rag_default_none_stops_without_retry():
    calls = []

    def fn():
        calls.append(1)
        _timeout()

    result = execute_capability("rag", "kb", {"action": "none", "retries": 3}, fn)
    assert result.status == "failed" and result.attempts == 1
    assert len(calls) == 1 and "知识检索" in result.response
    assert result.events[-1]["action"] == "none"


def test_rag_retry_then_degrade():
    calls = []

    def fn():
        calls.append(1)
        _timeout()

    result = execute_capability(
        "rag", "kb", {"action": "degrade_to_no_rag", "retries": 2}, fn
    )
    assert result.status == "degraded" and result.attempts == 3
    assert len(calls) == 3
    assert result.events[-1]["action"] == "degrade_to_no_rag"


def test_rag_custom_fallback_only_after_retries():
    calls = []

    def fn():
        calls.append(1)
        _timeout()

    result = execute_capability("rag", "kb", {
        "action": "fallback_message", "retries": 1, "fallback_msg": "自定义",
    }, fn)
    assert result.status == "fallback" and result.response == "自定义"
    assert len(calls) == 2


def test_tool_skip_continue_and_fallback():
    result = execute_capability(
        "tool", "crm", {"action": "continue_without_result", "retries": 0}, _timeout
    )
    assert result.status == "skipped" and "crm" in result.response
    fallback = execute_capability("tool", "crm", {
        "action": "fallback_message", "retries": 0, "fallback_msg": "稍后再试",
    }, _timeout)
    assert fallback.status == "fallback" and fallback.response == "稍后再试"


def test_non_idempotent_post_not_retried_even_with_budget():
    calls = []

    def fn():
        calls.append(1)
        _timeout()

    result = execute_capability(
        "tool", "create_order", {"action": "retry", "retries": 3}, fn,
        method="POST", idempotent=False,
    )
    assert len(calls) == 1 and result.attempts == 1
    assert result.events[-1]["result_unknown"] is True

    calls.clear()
    result = execute_capability(
        "tool", "create_order", {"action": "retry", "retries": 3}, fn,
        method="POST", idempotent=True,
    )
    assert len(calls) == 4 and result.attempts == 4


def test_permission_and_parameter_errors_are_not_retried():
    calls = []

    def fn():
        calls.append(1)
        raise CapabilityError(
            "tool", "crm", "forbidden", error_category="permission_denied",
            retryable=False,
        )

    result = execute_capability(
        "tool", "crm", {"action": "retry", "retries": 3}, fn, method="GET"
    )
    assert len(calls) == 1 and result.error_category == "permission_denied"
