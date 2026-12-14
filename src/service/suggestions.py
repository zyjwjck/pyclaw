"""Q&A suggestion generation (follow-up questions)."""
from __future__ import annotations

import json
import re

from src.engine.state import WorkflowState


def parse_suggestions(content: str, limit: int = 3) -> list[str]:
    """Parse a JSON string array, tolerating fenced output but never inventing."""
    if not content:
        return []
    text = content.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return []
    if isinstance(value, dict):
        value = value.get("suggestions", value.get("questions", []))
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        if isinstance(item, str) and item.strip():
            result.append(item.strip()[:200])
        if len(result) >= limit:
            break
    return result


def generate_suggestions(state: WorkflowState, response: str) -> list[str]:
    """Generate at most three suggestions; all failures yield an empty list."""
    try:
        from src.engine.llm_caller import resolve_support_model

        client, model, _model_id = resolve_support_model(state)
        if client is None:
            return []
        user_msg = state.get("messages", [{}])[-1].content if state.get("messages") else ""
        prompt = (
            "Based on this conversation, suggest up to 3 concise follow-up questions "
            "the user might ask. Do not answer them.\n"
            f"User: {user_msg}\nAssistant: {response}\n\n"
            "Respond with a JSON array of at most 3 strings."
        )
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.3,
            max_tokens=200,
        )
        return parse_suggestions(resp.choices[0].message.content or "")
    except Exception:
        return []
