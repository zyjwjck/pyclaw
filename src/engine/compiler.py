"""Graph compiler: compile chatbot config into a dedicated LangGraph StateGraph."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from langgraph.graph import StateGraph, START, END

from src.engine.state import WorkflowState, SceneInfo
from src.engine.nodes import (
    preprocess_node,
    memory_load_node,
    classify_node,
    make_scene_node,
    make_multi_scene_node,
    postprocess_node,
)
from src.config.settings import LOG_DIR, resolve_intent_recognition_mode


def _build_scene_info(raw_scene: dict, default_llm: str | None, default_kb: str | None) -> SceneInfo:
    sid = raw_scene.get("scene_id") or raw_scene.get("id")
    return SceneInfo(
        scene_id=sid,
        id=sid,
        name=raw_scene["name"],
        description=raw_scene.get("description", ""),
        system_prompt=raw_scene.get("system_prompt", ""),
        task_type=raw_scene.get("task_type", "chat"),
        llm_model_id=raw_scene.get("llm_model_id", default_llm),
        kb_id=raw_scene.get("kb_id", default_kb),
        is_fallback=raw_scene.get("is_fallback", False),
    )


def _route_after_classify(state: WorkflowState) -> str:
    if state.get("status") == "blocked":
        return "__end__"

    mode = state.get("intent_recognition_mode") or resolve_intent_recognition_mode(state)
    if mode == "multi":
        return "multi_scene"

    primary = state.get("primary_scene")
    if primary:
        sid = primary.get("scene_id") or primary.get("id")
        return f"scene_{sid}"

    for s in state.get("matched_scenes", []):
        if s.get("is_fallback"):
            sid = s.get("scene_id") or s.get("id")
            return f"scene_{sid}"

    return "__end__"


def compile_graph(bot_config: dict, llm_models: dict[str, dict], scene_list: list[dict]) -> Any:
    """Compile a chatbot's configuration into a LangGraph graph."""
    builder = StateGraph(WorkflowState)

    default_llm = bot_config.get("default_llm_model_id")
    default_kb = bot_config.get("default_kb_id")
    scenes: list[SceneInfo] = [
        _build_scene_info(s, default_llm, default_kb) for s in scene_list
    ]

    intent_mode = resolve_intent_recognition_mode(bot_config)
    multi_enabled = intent_mode == "multi"

    builder.add_node("preprocess", preprocess_node)
    builder.add_node("memory_load", memory_load_node)
    builder.add_node("classify", classify_node)
    builder.add_node("postprocess", postprocess_node)

    node_names = []
    for scene in scenes:
        node_name = f"scene_{scene['scene_id']}"
        builder.add_node(node_name, make_scene_node(scene))
        node_names.append(node_name)

    builder.add_node("multi_scene", make_multi_scene_node(scenes))
    node_names.append("multi_scene")

    builder.add_edge(START, "preprocess")
    builder.add_edge("preprocess", "memory_load")
    builder.add_edge("memory_load", "classify")

    builder.add_conditional_edges("classify", _route_after_classify, node_names + ["__end__"])

    for node_name in node_names:
        builder.add_edge(node_name, "postprocess")

    builder.add_edge("postprocess", END)
    graph = builder.compile()
    _save_graph_snapshot(
        bot_config.get("bot_id", "unknown"), scene_list, multi_enabled, intent_mode
    )
    return graph


def _save_graph_snapshot(
    bot_id: str,
    scenes: list[dict],
    multi_enabled: bool = False,
    intent_mode: str = "single",
):
    snapshot_dir = LOG_DIR / "graph_snapshots"
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S%f")
    snapshot_path = snapshot_dir / f"{bot_id}_{timestamp}.json"
    snapshot = {
        "bot_id": bot_id,
        "timestamp": timestamp,
        "multi_enabled": multi_enabled,
        "intent_recognition_mode": intent_mode,
        "scenes": [
            {
                "id": s.get("id") or s.get("scene_id"),
                "name": s["name"],
                "is_fallback": s.get("is_fallback", False),
                "kb_id": s.get("kb_id"),
                "llm_model_id": s.get("llm_model_id"),
            }
            for s in scenes
        ],
        "flow": ["preprocess", "memory_load", "classify", "scene_<id>|multi_scene", "postprocess"],
    }
    snapshot_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")


# ---- Graph cache (by bot_id + version) ----
_graph_cache: dict[str, Any] = {}


def invalidate_graph_cache(bot_id: str | None = None) -> None:
    if bot_id is None:
        _graph_cache.clear()
        return
    prefixes = (f"{bot_id}:", f"trial_{bot_id}:")
    for key in list(_graph_cache):
        if str(key).startswith(prefixes):
            _graph_cache.pop(key, None)


def _content_fingerprint(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def get_or_compile_graph(bot_id: str, config_version: int, bot_config: dict,
                          llm_models: dict, scene_list: list[dict],
                          version_id: str | None = None) -> Any:
    fingerprint = _content_fingerprint({
        "config": bot_config, "models": llm_models, "scenes": scene_list,
    })
    cache_key = f"{bot_id}:{version_id or config_version}:{fingerprint}"
    if cache_key in _graph_cache:
        return _graph_cache[cache_key]
    graph = compile_graph(bot_config, llm_models, scene_list)
    _graph_cache[cache_key] = graph
    return graph
