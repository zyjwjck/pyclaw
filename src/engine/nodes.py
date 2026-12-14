"""LangGraph node implementations with multi-hit, tools and guard integration."""
from __future__ import annotations

from typing import Any

from src.engine.state import WorkflowState, SceneInfo


def _scene_id(scene: dict) -> str:
    return scene.get("scene_id") or scene.get("id") or ""


# ---- Node: preprocess ----

def preprocess_node(state: WorkflowState) -> dict:
    from src.guard.sensitive import check_input_sensitive

    result = check_input_sensitive(state)
    if result["blocked"]:
        return {
            "final_response": result["response"],
            "status": "blocked",
            "events": result.get("events", []),
        }
    return {"events": result.get("events", [])}


# ---- Node: memory_load ----

def memory_load_node(state: WorkflowState) -> dict:
    from src.memory.short_term import get_session_messages
    from src.memory.long_term import get_long_term_memory

    user_id = state["user_id"]
    session_id = state["session_id"]
    bot_id = state["bot_id"]

    short_msgs = get_session_messages(
        user_id, session_id, bot_id,
        enabled=bool(state.get("_short_term_memory_enabled", True)),
        exclude_public_id=state.get("_user_message_public_id"),
    ) or []
    long_mem = (
        get_long_term_memory(user_id, bot_id)
        if state.get("_long_term_memory_enabled", True) else ""
    )

    messages = list(short_msgs)
    if long_mem:
        from langchain_core.messages import SystemMessage
        messages.insert(0, SystemMessage(content=f"[User long-term memory]\n{long_mem}"))

    # Keep the current turn as the last message
    if state.get("messages"):
        current = state["messages"][-1]
        if not messages or getattr(messages[-1], "content", None) != getattr(current, "content", None):
            messages.append(current)

    return {"messages": messages}


# ---- Node: classify ----

def classify_node(state: WorkflowState) -> dict:
    from src.engine.classifier import classify_intent

    user_message = state["messages"][-1].content if state.get("messages") else ""
    scenes = state.get("_all_scenes", [])
    result = classify_intent(user_message, scenes, state)
    return {
        "matched_scenes": result["matched"],
        "primary_scene": result["primary"],
        "classification_scores": result["scores"],
        "intent_recognition_mode": result["mode"],
        "status": result.get("status", "ok"),
    }


# ---- Scene execution helper ----

def execute_scene(state: WorkflowState, scene: SceneInfo) -> dict:
    from src.engine.rag_retriever import retrieve_debug
    from src.engine.llm_caller import call_llm
    from src.guard.handoff import check_handoff
    from src.service.tool_runtime import invoke_scene_tools

    sid = _scene_id(scene)
    normalized = dict(scene)
    normalized.setdefault("scene_id", sid)

    handoff_result = check_handoff(state, normalized)
    if handoff_result["triggered"]:
        return {
            "final_response": handoff_result["response"],
            "status": "handoff",
            "events": handoff_result.get("events", []),
            "rag_sources": [],
            "tool_calls": [],
        }

    rag_context = ""
    rag_sources = []
    rag_trace = []
    task_type = scene.get("task_type", "chat")
    rag_failure_events = []
    if task_type in ("rag", "agent_rag") and scene.get("kb_id"):
        from src.guard.failure import execute_capability

        if task_type == "agent_rag":
            state["_rag_config"] = {**(state.get("_rag_config") or {}), "agent_rag_enabled": True}

        policy = (state.get("_failure_policy") or {}).get("rag", {})
        result = execute_capability(
            "rag", str(scene["kb_id"]), policy,
            lambda: retrieve_debug(state, scene["kb_id"]),
        )
        rag_failure_events = result.events
        if result.status == "success":
            debug = result.value
            rag_context = debug.get("context", "")
            rag_sources = debug.get("sources", [])
            rag_trace = debug.get("trace", [])
        elif result.status == "degraded":
            rag_context = ""
            rag_sources = []
        else:
            return {
                "final_response": result.response,
                "status": "failed",
                "failure_reason": result.error_category,
                "rag_context": "", "rag_sources": [], "rag_trace": rag_trace,
                "tool_calls": [], "events": rag_failure_events,
                "_model_id": None,
            }

    tool_context, tool_events, tool_calls, tool_failed = invoke_scene_tools(state, normalized)
    if tool_failed:
        failure_event = next(
            (e for e in reversed(tool_events) if e.get("type") == "capability_failure_final"), {}
        )
        return {
            "final_response": failure_event.get("response")
                or "工具服务暂时不可用，请稍后重试。",
            "status": "failed",
            "failure_reason": failure_event.get("error_category"),
            "rag_context": rag_context, "rag_sources": rag_sources, "rag_trace": rag_trace,
            "tool_calls": tool_calls,
            "events": list(rag_failure_events) + list(tool_events),
            "_model_id": None,
        }

    system_prompt = scene.get("system_prompt", "")
    if rag_context:
        system_prompt += f"\n\n[Knowledge Base Context]\n{rag_context}"
    if tool_context:
        system_prompt += f"\n\n[Tool Results]\n{tool_context}"

    response, model_used, events = call_llm(state, normalized, system_prompt)
    all_events = list(handoff_result.get("events", [])) + list(tool_events) + list(events)
    if rag_trace:
        all_events.append({"type": "rag_trace", "trace": rag_trace})

    return {
        "final_response": response,
        "status": "ok",
        "rag_context": rag_context,
        "rag_sources": rag_sources,
        "rag_trace": rag_trace,
        "tool_calls": tool_calls,
        "events": all_events,
        "_model_id": model_used,
    }


# ---- Node: single scene ----

def make_scene_node(scene: SceneInfo):
    def scene_node(state: WorkflowState) -> dict:
        result = execute_scene(state, scene)
        result["events"] = list(state.get("events") or []) + list(result.get("events") or [])
        return result
    return scene_node


# ---- Node: multi-scene / task aggregation ----

def make_multi_scene_node(scenes: list[SceneInfo]):
    by_id = {_scene_id(s): s for s in scenes}

    def multi_scene_node(state: WorkflowState) -> dict:
        matched = state.get("matched_scenes") or []
        targets = []
        for m in matched:
            sid = _scene_id(m)
            scene = by_id.get(sid, m)
            if scene not in targets:
                targets.append(scene)
        if not targets and state.get("primary_scene"):
            targets = [state["primary_scene"]]

        results = []
        for target in targets:
            result = execute_scene(state, target)
            results.append(result)
            if result.get("status") in ("handoff", "failed"):
                result["events"] = list(state.get("events") or []) + list(result.get("events") or [])
                result["rag_sources"] = result.get("rag_sources", [])
                result["tool_calls"] = result.get("tool_calls", [])
                return result

        mode = state.get("aggregation_mode") or "primary_with_supplement"
        response = _aggregate([r.get("final_response", "") for r in results], mode)
        events: list[dict] = list(state.get("events") or [])
        rag_sources: list[dict] = []
        tool_calls: list[dict] = []
        for r in results:
            events.extend(r.get("events", []))
            rag_sources.extend(r.get("rag_sources", []))
            tool_calls.extend(r.get("tool_calls", []))
        events.append({
            "type": "multi_hit",
            "aggregation_mode": mode,
            "scenes": [_scene_id(s) for s in targets],
        })
        return {
            "final_response": response,
            "status": "ok",
            "rag_sources": rag_sources,
            "tool_calls": tool_calls,
            "events": events,
            "_model_id": next(
                (r.get("_model_id") for r in results if r.get("_model_id")), None
            ),
        }

    return multi_scene_node


def _aggregate(responses: list[str], mode: str) -> str:
    responses = [r for r in responses if r]
    if not responses:
        return ""
    if mode == "concatenate":
        return "\n\n".join(responses)
    if mode == "summarize":
        return "\n".join(f"- {r}" for r in responses)
    primary = responses[0]
    supplements = [r for r in responses[1:] if r and r != primary]
    if not supplements:
        return primary
    return primary + "\n\n补充：" + "；".join(supplements)


# ---- Node: postprocess ----

def postprocess_node(state: WorkflowState) -> dict:
    from src.guard.sensitive import check_output_sensitive
    from src.service.suggestions import generate_suggestions

    response = state.get("final_response", "")
    events = list(state.get("events") or [])
    out_result = check_output_sensitive(state, response)
    if out_result["blocked"]:
        response = out_result["response"]
        events.extend(out_result.get("events", []))

    suggestions = []
    if state.get("_suggestion_enabled", False):
        try:
            suggestions = generate_suggestions(state, response)
        except Exception:
            pass

    return {"final_response": response, "suggestions": suggestions, "events": events}
