"""Stable message IDs, handoff short-circuiting and graph cache invalidation."""
import uuid

import pytest

from src.engine.compiler import get_or_compile_graph


@pytest.fixture
def bot_client(client):
    email = f"identity_{uuid.uuid4().hex[:8]}@example.com"
    token = client.post("/api/auth/register", json={"email": email, "password": "pass"}).json()["token"]
    client.headers.update({"Authorization": f"Bearer {token}"})
    bot = client.post("/api/chatbots", json={"name": "identity", "config": {}}).json()
    scene = client.post(f"/api/chatbots/{bot['id']}/scenes", json={
        "name": "default", "is_fallback": True, "system_prompt": "old prompt",
    }).json()
    return client, bot, scene


def test_chat_returns_real_message_ids_and_persists_channel(bot_client):
    client, bot, _ = bot_client
    response = client.post("/api/chat", json={
        "chatbot_id": bot["id"], "user_id": "u1", "session_id": "s1", "message": "hello",
    })
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["user_message_id"] and data["assistant_message_id"]
    assert data["session_id"] == "s1" and data["channel"] == "console"
    assert data["handoff_status"] is None

    from src.storage.models import MessageModel, get_db_session
    db = next(get_db_session())
    try:
        user = db.query(MessageModel).filter_by(public_id=data["user_message_id"]).one()
        assistant = db.query(MessageModel).filter_by(public_id=data["assistant_message_id"]).one()
        assert user.role == "user" and user.request_id == data["request_id"]
        assert assistant.role == "assistant" and assistant.content == data["response"]
        assert user.bot_id == bot["id"] and user.session_key == data["session_key"]
    finally:
        db.close()


def test_pending_and_assigned_short_circuit_graph(bot_client, monkeypatch):
    client, bot, _ = bot_client
    from src.service import app as app_module
    calls = []

    class BrokenGraph:
        def invoke(self, state):
            calls.append(state)
            raise AssertionError("graph must not run during an active handoff")

    monkeypatch.setattr(app_module, "get_or_compile_graph", lambda *a, **k: BrokenGraph())

    from src.storage.models import HandoffQueueModel, get_db_session
    db = next(get_db_session())
    from src.storage.models import ChatbotModel
    db_bot = db.query(ChatbotModel).filter_by(id=bot["id"]).one()
    queue = HandoffQueueModel(
        bot_id=bot["id"], workspace_id=db_bot.workspace_id,
        user_id="u2", session_id="s2", status="pending",
    )
    db.add(queue)
    db.commit()
    queue_id = queue.id
    db.close()

    for expected in ("pending", "assigned"):
        if expected == "assigned":
            db = next(get_db_session())
            item = db.query(HandoffQueueModel).filter_by(id=queue_id).one()
            item.status = "assigned"
            db.commit()
            db.close()
        response = client.post("/api/chat", json={
            "chatbot_id": bot["id"], "user_id": "u2", "session_id": "s2",
            "message": f"message while {expected}",
        })
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["handoff_status"] == expected
        assert data["user_message_id"]
        assert data["assistant_message_id"] is None
        assert data["response"] == ""
    assert calls == []


def test_graph_fingerprint_changes_after_prompt_update(bot_client):
    client, bot, scene = bot_client
    from src.storage.models import LLMModel
    models = {}
    first = get_or_compile_graph(bot["id"], 1, {"aggregation_mode": "primary"}, models, [{
        "id": scene["id"], "name": "default", "system_prompt": "old prompt",
        "is_fallback": True,
    }])
    second = get_or_compile_graph(bot["id"], 1, {"aggregation_mode": "primary"}, models, [{
        "id": scene["id"], "name": "default", "system_prompt": "new prompt",
        "is_fallback": True,
    }])
    assert first is not second
    cached = get_or_compile_graph(bot["id"], 1, {"aggregation_mode": "primary"}, models, [{
        "id": scene["id"], "name": "default", "system_prompt": "new prompt",
        "is_fallback": True,
    }])
    assert cached is second


def test_prompt_save_invalidates_executed_graph(bot_client, monkeypatch):
    client, bot, scene = bot_client
    import src.engine.llm_caller as caller_module
    seen_prompts = []

    def fake_llm_call(state, scene, system_prompt):
        seen_prompts.append(system_prompt)
        return "ok", "fake", []

    monkeypatch.setattr(caller_module, "call_llm", fake_llm_call)
    payload = {"chatbot_id": bot["id"], "user_id": "prompt_user", "message": "hello"}
    assert client.post("/api/chat", json=payload).status_code == 200
    updated = client.put(f"/api/scenes/{scene['id']}", json={"system_prompt": "brand new prompt"})
    assert updated.status_code == 200, updated.text
    assert client.post("/api/chat", json=payload).status_code == 200
    assert any("brand new prompt" in prompt for prompt in seen_prompts)
    assert seen_prompts[0] != seen_prompts[-1]
