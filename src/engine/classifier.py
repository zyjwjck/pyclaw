"""Intent classification following Dify-style semantic classification.

Users configure one or more intents (scenes), each with a title and a
description. Classification is performed by an LLM reading those descriptions.
When the LLM is unavailable, the configured fallback scene is used.
"""
from __future__ import annotations

import json
import os

from src.config.settings import (
    CLASSIFY_CONFIDENCE_THRESHOLD,
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    resolve_intent_recognition_mode,
)
from src.engine.state import SceneInfo, WorkflowState


def classify_intent(
    user_message: str,
    scenes: list[SceneInfo],
    state: WorkflowState,
    mode: str | None = None,
) -> dict:
    """Classify a message into one or more configured intents.

    Classification is LLM-driven (semantic). When no LLM result is available,
    the configured fallback scene is used.

    Returns:
        {
            "matched": [SceneInfo, ...],
            "primary": SceneInfo | None,
            "scores": {scene_id: confidence},
            "status": "ok" | "handoff" | "fallback",
            "mode": "single" | "multi",
        }
    """
    mode = mode or state.get("intent_recognition_mode") or resolve_intent_recognition_mode(state)

    # 1. LLM semantic classification over intent descriptions
    llm_result = _llm_classify(user_message, scenes, state, mode)
    scores: dict[str, float] = llm_result["scores"] if llm_result else {}
    classification_source = "llm" if scores else "none"

    # 2. Candidates sorted by confidence (descending)
    candidates = [s for s in scenes if scores.get(s["scene_id"], 0) > 0]
    candidates.sort(key=lambda s: scores.get(s["scene_id"], 0), reverse=True)

    status = "ok"
    matched: list[SceneInfo] = []

    if not candidates:
        fallback = next((s for s in scenes if s.get("is_fallback")), None)
        if fallback:
            scores[fallback["scene_id"]] = 1.0
            matched = [fallback]
        else:
            status = "fallback"
    else:
        qualified = [
            s for s in candidates
            if scores.get(s["scene_id"], 0) >= CLASSIFY_CONFIDENCE_THRESHOLD
        ]
        if not qualified:
            status = "handoff"
            matched = [candidates[0]]
        elif mode == "multi":
            matched = qualified
        else:
            matched = [qualified[0]]

    primary = matched[0] if matched else None

    return {
        "matched": matched,
        "primary": primary,
        "scores": scores,
        "status": status,
        "mode": mode,
        "classification_source": classification_source,
    }


def _llm_classify(
    message: str,
    scenes: list[SceneInfo],
    state: WorkflowState,
    mode: str,
) -> dict | None:
    """LLM semantic classification over intent titles + descriptions.

    Mirrors Dify's Question Classifier: the model reads each class description
    and chooses the best fit (single) or all applicable classes (multi).
    """
    try:
        from src.engine.llm_caller import resolve_support_model

        client, model, _model_id = resolve_support_model(state)
        if client is None:
            return None

        lines = []
        for s in scenes:
            if s.get("is_fallback"):
                continue
            line = f"- {s['name']}: {s.get('description', '')}"
            lines.append(line)
        scene_descriptions = "\n".join(lines)

        instructions = state.get("_intent_instructions") or ""
        instruction_block = (
            f"\n\nAdditional instructions:\n{instructions}" if instructions else ""
        )

        if mode == "multi":
            instruction = (
                "Classify the user message into one or more of these intents. "
                "Return every intent that applies."
            )
            response_format = (
                '{"matches": [{"scene_id": "...", "confidence": 0.0-1.0}]}'
            )
        else:
            instruction = (
                "Classify the user message into the single best-fitting intent."
            )
            response_format = '{"scene_id": "...", "confidence": 0.0-1.0}'

        prompt = (
            f"{instruction}{instruction_block}\n\n"
            f"Intents (title: description):\n{scene_descriptions}\n\n"
            f"User message: {message}\n\n"
            f"Respond with JSON only: {response_format}"
        )

        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
            max_tokens=300,
        )
        result = json.loads(response.choices[0].message.content.strip())

        raw_matches = result.get("matches")
        if not raw_matches and result.get("scene_id"):
            raw_matches = [result]

        score_map: dict[str, float] = {}
        for item in raw_matches or []:
            sid = item.get("scene_id")
            confidence = float(item.get("confidence", 0.5))
            for s in scenes:
                if s["name"] == sid or s["scene_id"] == sid:
                    score_map[s["scene_id"]] = confidence
                    break

        if mode == "single" and score_map:
            best = max(score_map, key=lambda k: score_map[k])
            return {"scores": {best: score_map[best]}}

        return {"scores": score_map} if score_map else None
    except Exception:
        return None
