"""Short-term injection, memory eligibility and long-term extraction semantics."""
import uuid

import pytest


@pytest.fixture
def bot_and_client(client):
    email = f"mem_{uuid.uuid4().hex[:8]}@example.com"
    token = client.post("/api/auth/register", json={"email": email, "password": "pass"}).json()["token"]
    client.headers.update({"Authorization": f"Bearer {token}"})
    bot = client.post("/api/chatbots", json={"name": "memory", "config": {
        "model_failover": "none",
        "long_term_memory_every_turns": 2,
    }}).json()
    scene = client.post(f"/api/chatbots/{bot['id']}/scenes", json={
        "name": "default", "is_fallback": True, "system_prompt": "answer as bot",
    }).json()
    return client, bot, scene


def test_short_memory_disabled_still_persists_messages_and_marks_ineligible(bot_and_client, monkeypatch):
    client, bot, _ = bot_and_client
    updated = client.put(f"/api/chatbots/{bot['id']}", json={"config": {
        "short_term_memory_enabled": False,
    }})
    assert updated.status_code == 200, updated.text
    import src.engine.llm_caller as caller
    seen_prompts = []

    def fake_call(state, scene, prompt):
        seen_prompts.append(prompt)
        return "hi", "m", []

    monkeypatch.setattr(caller, "call_llm", fake_call)
    r1 = client.post("/api/chat", json={
        "chatbot_id": bot["id"], "user_id": "u1", "session_id": "s1", "message": "hello",
    })
    r2 = client.post("/api/chat", json={
        "chatbot_id": bot["id"], "user_id": "u1", "session_id": "s1", "message": "who are you",
    })
    assert r1.status_code == 200 and r2.status_code == 200
    # Second call should not have the first message prepended.
    assert "[HumanMessage(content='hello')]" not in seen_prompts[1]

    from src.storage.models import MessageModel, get_db_session
    db = next(get_db_session())
    try:
        rows = db.query(MessageModel).order_by(MessageModel.created_at.asc()).all()
        user_messages = [r for r in rows if r.role == "user"]
        assert len(user_messages) >= 2
        assert all(r.memory_eligible is False for r in user_messages[-2:])
    finally:
        db.close()


def test_long_term_extraction_deduplicates_and_isolates_trial(bot_and_client, monkeypatch):
    client, bot, _ = bot_and_client
    import src.memory.long_term as long_mem
    extracted = []

    def fake_extract(*args, **kwargs):
        extracted.append((args[0], args[1]))
        return {"status": "success", "added": 1, "model_id": "fake"}

    import src.engine.llm_caller as caller

    def fake_llm(state, scene, prompt):
        return "ok", "m", []

    monkeypatch.setattr(caller, "call_llm", fake_llm)
    monkeypatch.setattr(long_mem, "extract_and_save", fake_extract)

    turns = []
    for i in range(4):
        response = client.post("/api/chat", json={
            "chatbot_id": bot["id"], "user_id": "u1", "session_id": "s2",
            "message": f"turn {i + 1}",
        })
        turns.append(response.json())
    # Trigger at turn==2 and turn==4 (every 2 successful user turns).
    failure_event = next((e for e in turns[-1].get("events", []) if e.get("type") == "failure"), {})
    mem_failed = next((e for e in turns[-1].get("events", []) if e.get("type") == "memory_extract_failed"), {})
    assert len(extracted) == 2, (
        f"expected 2 extractions, got {len(extracted)}; "
        f"failure_event={failure_event}; memory_failed={mem_failed}; "
        f"events={turns[-1].get('events', [])}"
    )

    extracted.clear()
    trial = client.post(f"/api/trial/{bot['id']}", json={"message": "trial"})
    assert trial.status_code == 200, trial.text
    assert extracted == []  # trial channel does not extract.
