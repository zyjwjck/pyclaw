"""WorkflowState: layered channels for LangGraph nodes."""
from __future__ import annotations

from typing import TypedDict

from langchain_core.messages import BaseMessage


class SceneInfo(TypedDict, total=False):
    scene_id: str
    id: str
    name: str
    description: str
    system_prompt: str
    task_type: str
    llm_model_id: str | None
    kb_id: str | None
    is_fallback: bool


class WorkflowState(TypedDict, total=False):
    # Identity layer
    user_id: str
    session_id: str
    bot_id: str
    # Context layer
    messages: list[BaseMessage]
    # Routing layer
    matched_scenes: list[SceneInfo]
    primary_scene: SceneInfo | None
    classification_scores: dict[str, float]
    # Config snapshot layer
    intent_recognition_mode: str
    allow_multi_intent: bool
    allow_multi_scene: bool
    allow_multi_task: bool
    aggregation_mode: str
    model_strategy: str
    model_pool: list[str]
    # RAG layer
    rag_context: str
    rag_sources: list[dict]
    rag_trace: list[dict]
    # Tool layer
    tool_calls: list[dict]
    # Output layer
    final_response: str
    suggestions: list[str]
    # Observation layer
    status: str
    failure_reason: str | None
    events: list[dict]
    # Internal hydrated config
    _all_scenes: list[dict]
    _llm_models: dict[str, dict]
    _workspace_id: str
    _runtime_config: dict
    _user_turn_count: int
    _user_message_public_id: str
    _short_term_memory_enabled: bool
    _long_term_memory_enabled: bool
    _channel: str
    _request_id: str
    _rag_config: dict
    _suggestion_enabled: bool
    _intent_instructions: str
    _handoff_keywords: list[str]
    _handoff_config: dict
    _handoff_wait_time: int
    _working_hours: dict
    _failure_policy: dict
    _user_role: str
    _version_id: str | None
    _experiment_id: str | None
