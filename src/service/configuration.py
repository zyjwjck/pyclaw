"""No-code configuration templates, setup helpers and runtime defaults."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

DEFAULT_FAILURE_MESSAGES = {
    "rag": "知识检索暂时不可用，请稍后重试。",
    "tool": "工具服务暂时不可用，请稍后重试。",
}

DEFAULT_WORKING_HOURS = {
    "start": "09:00",
    "end": "18:00",
    "timezone": "Asia/Shanghai",
    "outside_policy": "bot_continues",
}

RAG_ACTIONS = ("none", "retry", "degrade_to_no_rag", "fallback_message")
TOOL_ACTIONS = ("none", "retry", "continue_without_result", "fallback_message")


def _as_bool(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _as_int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, (str, int)) and str(item)]


def _normalize_failure_policy(raw: dict, category: str) -> dict:
    policies = raw.get("failure_policy")
    source = policies.get(category) if isinstance(policies, dict) else None
    source = source if isinstance(source, dict) else {}
    allowed = RAG_ACTIONS if category == "rag" else TOOL_ACTIONS
    aliases = {
        "degrade": "degrade_to_no_rag" if category == "rag" else "continue_without_result",
        "ignore": "degrade_to_no_rag" if category == "rag" else "continue_without_result",
        "retry_then_fallback": "fallback_message",
    }
    action = source.get("action", "none")
    action = aliases.get(action, action)
    if action not in allowed:
        action = "none"
    retries = max(0, _as_int(source.get("retries"), 0))
    return {
        "action": action,
        "retries": retries,
        "fallback_msg": str(source.get("fallback_msg") or ""),
    }


def normalize_runtime_config(config: dict | None) -> dict:
    """Return a copy with all runtime defaults and legacy aliases resolved.

    Missing values receive defaults. Explicit false/zero/empty strings are kept.
    The stored JSON is not rewritten by this function.
    """
    raw = deepcopy(config) if isinstance(config, dict) else {}
    normalized = deepcopy(raw)

    rotation = raw.get("model_rotation")
    if rotation == "round_based":
        rotation = "none"  # 轮次轮换已废弃，回落为固定模型
    if rotation not in ("none", "char_based"):
        rotation = "none"
    normalized["model_rotation"] = rotation
    normalized["model_strategy"] = "char_based" if rotation == "char_based" else "fixed"
    normalized["model_pool"] = _string_list(raw.get("model_pool"))
    normalized["primary_model"] = str(raw.get("primary_model") or "")
    normalized["backup_model"] = str(raw.get("backup_model") or "")
    # 上下文长度策略：不启用 / 超230K / 超1M；阈值由策略预设决定
    strategy = raw.get("context_strategy")
    if strategy not in ("none", "230k", "1m"):
        strategy = "230k" if rotation == "char_based" else "none"
    normalized["context_strategy"] = strategy
    if strategy == "230k":
        normalized["char_threshold"] = 230000
    elif strategy == "1m":
        normalized["char_threshold"] = 1000000
    else:
        normalized["char_threshold"] = 0
    normalized["char_upgrade_model"] = str(raw.get("char_upgrade_model") or "")
    failover = raw.get("model_failover")
    normalized["model_failover"] = failover if failover in ("none", "next_model") else "none"

    normalized["failure_policy"] = {
        **(raw.get("failure_policy") if isinstance(raw.get("failure_policy"), dict) else {}),
        "rag": _normalize_failure_policy(raw, "rag"),
        "tool": _normalize_failure_policy(raw, "tool"),
    }

    normalized["handoff_enabled"] = _as_bool(raw.get("handoff_enabled"), False)
    normalized["handoff_keywords"] = _string_list(raw.get("handoff_keywords"))
    intent_ids = raw.get("handoff_scene_ids", raw.get("handoff_intent_ids"))
    normalized["handoff_scene_ids"] = _string_list(intent_ids)
    normalized["handoff_low_confidence_enabled"] = _as_bool(
        raw.get("handoff_low_confidence_enabled"), True
    )
    threshold = _as_float(raw.get("handoff_confidence_threshold"), 0.6)
    normalized["handoff_confidence_threshold"] = min(1.0, max(0.0, threshold))
    normalized["handoff_wait_time"] = max(0, _as_int(raw.get("handoff_wait_time"), 60))
    normalized["max_queue_seconds"] = max(
        1, _as_int(raw.get("max_queue_seconds"), max(300, normalized["handoff_wait_time"] * 5))
    )
    hours = raw.get("working_hours") if isinstance(raw.get("working_hours"), dict) else {}
    normalized["working_hours"] = {**DEFAULT_WORKING_HOURS, **hours}
    if normalized["working_hours"].get("outside_policy") not in ("bot_continues", "queue"):
        normalized["working_hours"]["outside_policy"] = "bot_continues"
    for key in ("handoff_queue_message", "handoff_timeout_message", "handoff_off_hours_message"):
        normalized[key] = str(raw.get(key) or "")

    normalized["short_term_memory_enabled"] = _as_bool(
        raw.get("short_term_memory_enabled"), True
    )
    normalized["long_term_memory_enabled"] = _as_bool(raw.get("long_term_memory_enabled"), True)
    normalized["long_term_memory_every_turns"] = max(
        1, _as_int(raw.get("long_term_memory_every_turns"), 5)
    )
    normalized["feedback_enabled"] = _as_bool(raw.get("feedback_enabled"), True)
    normalized["suggestion_enabled"] = _as_bool(raw.get("suggestion_enabled"), True)
    return normalized


def _as_float(value: Any, default: float) -> float:
    if isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def validate_runtime_config(config: dict | None) -> list[str]:
    """Validate user-submitted runtime settings before persistence."""
    if config is None:
        return []
    if not isinstance(config, dict):
        return ["Bot configuration must be an object"]

    errors: list[str] = []

    def check_enum(key: str, allowed: tuple[str, ...]):
        if key in config and config[key] not in allowed:
            errors.append(f"{key} must be one of {', '.join(allowed)}")

    check_enum("context_strategy", ("none", "230k", "1m"))
    check_enum("model_failover", ("none", "next_model"))
    for key in ("primary_model", "backup_model", "char_upgrade_model"):
        if key in config and not isinstance(config[key], str):
            errors.append(f"{key} must be a string")
    if "char_threshold" in config:
        value = config["char_threshold"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            errors.append("char_threshold must be a non-negative number")
    if "model_pool" in config and not (
        isinstance(config["model_pool"], list)
        and all(isinstance(item, str) and item for item in config["model_pool"])
    ):
        errors.append("model_pool must be a list of model IDs")
    for key, minimum in (
        ("model_rotation_every_n_turns", 1),
        ("handoff_wait_time", 0),
        ("max_queue_seconds", 1),
        ("long_term_memory_every_turns", 1),
    ):
        if key in config:
            value = config[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                errors.append(f"{key} must be an integer >= {minimum}")
    if "handoff_confidence_threshold" in config:
        value = config["handoff_confidence_threshold"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            errors.append("handoff_confidence_threshold must be between 0 and 1")

    for key in (
        "handoff_enabled", "handoff_low_confidence_enabled",
        "short_term_memory_enabled", "long_term_memory_enabled",
        "feedback_enabled", "suggestion_enabled",
    ):
        if key in config and not isinstance(config[key], bool):
            errors.append(f"{key} must be a boolean")

    policies = config.get("failure_policy")
    if policies is not None and not isinstance(policies, dict):
        errors.append("failure_policy must be an object")
    elif isinstance(policies, dict):
        for category, allowed in (("rag", RAG_ACTIONS), ("tool", TOOL_ACTIONS)):
            if category not in policies:
                continue
            policy = policies[category]
            if not isinstance(policy, dict):
                errors.append(f"failure_policy.{category} must be an object")
                continue
            action = policy.get("action", "none")
            if action not in allowed:
                errors.append(f"failure_policy.{category}.action is invalid")
            if "retries" in policy:
                retries = policy["retries"]
                if isinstance(retries, bool) or not isinstance(retries, int) or retries < 0:
                    errors.append(f"failure_policy.{category}.retries must be an integer >= 0")
            if "fallback_msg" in policy and not isinstance(policy["fallback_msg"], str):
                errors.append(f"failure_policy.{category}.fallback_msg must be a string")

    hours = config.get("working_hours")
    if hours is not None and not isinstance(hours, dict):
        errors.append("working_hours must be an object")
    elif isinstance(hours, dict):
        from datetime import time as dtime
        for key in ("start", "end"):
            if key in hours:
                try:
                    dtime.fromisoformat(str(hours[key]))
                except ValueError:
                    errors.append(f"working_hours.{key} must be HH:MM")
        if "outside_policy" in hours and hours["outside_policy"] not in ("bot_continues", "queue"):
            errors.append("working_hours.outside_policy must be bot_continues or queue")

    return errors


SCENE_TEMPLATES = [
    {
        "id": "faq",
        "name": "常见问题",
        "description": "回答产品、价格、流程等常见问题",
        "system_prompt": "你是业务助手，请简洁准确地回答用户关于常见问题。",
    },
    {
        "id": "customer_service",
        "name": "客户服务",
        "description": "处理售后、投诉、人工转接",
        "system_prompt": "你是客服助手，语气友好，必要时引导用户转人工。",
    },
    {
        "id": "lead",
        "name": "商机收集",
        "description": "收集客户资料和意向",
        "system_prompt": "你是销售助理，请礼貌收集用户姓名、公司、需求和联系方式。",
    },
    {
        "id": "internal_help",
        "name": "内部帮助",
        "description": "回答内部制度与流程问题",
        "system_prompt": "你是内部知识助手，请基于知识库回答，不确定时说明不知道。",
    },
]

WIZARD_STEPS = ["bot", "intents", "tasks", "result"]

MAX_INTENTS_PER_BOT = 10
TASK_TYPES = ("chat", "rag", "agent_rag")

# Application-level templates. Each template creates a whole ChatBot with its
# own config and a set of intents (scenes), unlike SCENE_TEMPLATES above which
# are per-intent snippets used inside the editor.
APP_TEMPLATES = [
    {
        "id": "customer_service",
        "name": "智能客服助手",
        "description": "处理售前咨询、售后问题与人工转接，适合电商与服务场景",
        "icon": "客",
        "config": {
            "intent_recognition_mode": "single",
            "intent_instructions": "按问题本质分类；涉及退款/投诉时优先归到售后服务。",
            "handoff_enabled": True,
            "handoff_keywords": ["人工", "客服", "投诉"],
            "handoff_wait_time": 60,
            "suggestion_enabled": True,
            "sensitive_input_policy": "block",
            "sensitive_output_policy": "pass",
            "rag_preset": "standard",
        },
        "scenes": [
            {
                "name": "售前咨询", "description": "用户咨询产品规格、价格、优惠与购买方式",
                "task_type": "rag", "system_prompt": "你是售前顾问，基于知识库准确介绍产品与价格。",
            },
            {
                "name": "售后服务", "description": "用户反馈订单问题、申请退款、投诉或要求人工",
                "task_type": "rag", "system_prompt": "你是售后专员，先安抚再解决问题，必要时转人工。",
            },
            {
                "name": "常见问题", "description": "用户询问流程、规则、时间等标准问题",
                "task_type": "chat", "system_prompt": "简洁准确地回答用户的常见问题。",
            },
        ],
    },
    {
        "id": "knowledge_assistant",
        "name": "企业知识助手",
        "description": "基于企业知识库回答制度、流程与文档问题，回答可溯源",
        "icon": "知",
        "config": {
            "intent_recognition_mode": "single",
            "intent_instructions": "内部制度类问题走知识库；闲聊或无关问题走通用回答。",
            "rag_preset": "standard",
            "suggestion_enabled": True,
            "sensitive_input_policy": "block",
            "sensitive_output_policy": "pass",
        },
        "scenes": [
            {
                "name": "制度查询", "description": "用户询问人事、财务、报销等内部制度",
                "task_type": "rag", "system_prompt": "严格基于知识库回答内部制度问题，找不到就说不知道。",
            },
            {
                "name": "流程咨询", "description": "用户询问审批、请假、报销等操作流程",
                "task_type": "rag", "system_prompt": "按知识库中的流程步骤分点回答。",
            },
            {
                "name": "通用问答", "description": "与业务无关的普通聊天或常识问题",
                "task_type": "chat", "system_prompt": "友好简洁地回答用户问题。",
            },
        ],
    },
    {
        "id": "lead_collection",
        "name": "商机收集助手",
        "description": "主动收集客户资料与需求，适合销售线索初步筛选",
        "icon": "商",
        "config": {
            "intent_recognition_mode": "single",
            "intent_instructions": "识别用户合作意向，收集姓名、公司、需求与联系方式。",
            "suggestion_enabled": True,
            "sensitive_input_policy": "mask",
            "sensitive_output_policy": "mask",
        },
        "scenes": [
            {
                "name": "合作咨询", "description": "用户表达合作、报价、采购意向",
                "task_type": "chat", "system_prompt": "你是销售助理，礼貌地收集用户姓名、公司、需求与联系方式。",
            },
            {
                "name": "产品介绍", "description": "用户询问产品能力与应用场景",
                "task_type": "rag", "system_prompt": "基于知识库介绍产品能力，突出与客户需求的匹配点。",
            },
        ],
    },
    {
        "id": "multi_intent_helper",
        "name": "多意图综合助手",
        "description": "一条消息可能包含多个问题，同时识别多个意图并聚合回答",
        "icon": "综",
        "config": {
            "intent_recognition_mode": "multi",
            "aggregation_mode": "primary_with_supplement",
            "intent_instructions": "允许一条消息命中多个意图，分别回答后再整体总结。",
            "suggestion_enabled": True,
            "sensitive_input_policy": "block",
            "sensitive_output_policy": "pass",
            "rag_preset": "deep",
        },
        "scenes": [
            {
                "name": "订单问题", "description": "用户询问订单状态、物流、发货时间",
                "task_type": "rag", "system_prompt": "基于知识库回答订单与物流相关问题。",
            },
            {
                "name": "技术问题", "description": "用户反馈产品故障、报错或使用问题",
                "task_type": "rag", "system_prompt": "给出排查步骤，必要时建议联系技术支持。",
            },
            {
                "name": "一般咨询", "description": "其他普通问题与闲聊",
                "task_type": "chat", "system_prompt": "友好简洁地回答。",
            },
        ],
    },
]


def list_templates() -> list[dict]:
    return SCENE_TEMPLATES


def list_app_templates() -> list[dict]:
    return APP_TEMPLATES


def get_template(template_id: str) -> dict | None:
    return next((t for t in SCENE_TEMPLATES if t["id"] == template_id), None)


def get_app_template(template_id: str) -> dict | None:
    return next((t for t in APP_TEMPLATES if t["id"] == template_id), None)
