"""Graph-level RAG failure semantics without external model calls."""
import uuid

import pytest


@pytest.fixture
def rag_bot(client):
    email = f"ragfail_{uuid.uuid4().hex[:8]}@example.com"
    token = client.post("/api/auth/register", json={"email": email, "password": "pass"}).json()["token"]
    client.headers.update({"Authorization": f"Bearer {token}"})
    bot = client.post("/api/chatbots", json={"name": "rag-fail", "config": {
        "failure_policy": {"rag": {"action": "none", "retries": 0}},
    }}).json()
    kb = client.post("/api/knowledge-bases", json={"name": "failure-kb"}).json()
    scene_response = client.post(f"/api/chatbots/{bot['id']}/scenes", json={
        "name": "knowledge", "is_fallback": True, "task_type": "rag", "kb_id": kb["id"],
    })
    assert scene_response.status_code == 200, scene_response.text
    scene = scene_response.json()
    return client, bot, scene


def test_rag_failure_stops_before_answer_model(rag_bot, monkeypatch):
    client, bot, _ = rag_bot
    import src.engine.rag_retriever as retriever
    import src.engine.llm_caller as caller

    answer_calls = []
    monkeypatch.setattr(retriever, "retrieve_debug", lambda *a: (_ for _ in ()).throw(
        TimeoutError("kb timeout")
    ))
    monkeypatch.setattr(caller, "call_llm", lambda *a: answer_calls.append(1) or ("ok", "m", []))
    response = client.post("/api/chat", json={
        "chatbot_id": bot["id"], "user_id": "u", "message": "question",
    })
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == "failed"
    assert answer_calls == []
    assert "知识检索暂时不可用" in data["response"]
    assert any(e["type"] == "capability_failure_final" for e in data["events"])


def test_rag_degrade_continues_without_context(rag_bot, monkeypatch):
    client, bot, scene = rag_bot
    updated = client.put(f"/api/chatbots/{bot['id']}", json={"config": {
        "failure_policy": {"rag": {
            "action": "degrade_to_no_rag", "retries": 0, "fallback_msg": "",
        }},
    }})
    assert updated.status_code == 200, updated.text
    import src.engine.rag_retriever as retriever
    import src.engine.llm_caller as caller

    prompts = []
    monkeypatch.setattr(retriever, "retrieve_debug", lambda *a: (_ for _ in ()).throw(
        TimeoutError("kb timeout")
    ))
    monkeypatch.setattr(caller, "call_llm", lambda state, sc, prompt: (
        prompts.append(prompt) or ("answer", "m", [])
    ))
    response = client.post("/api/chat", json={
        "chatbot_id": bot["id"], "user_id": "u2", "message": "question",
    })
    assert response.status_code == 200, response.text
    assert response.json()["response"] == "answer"
    assert prompts and "Knowledge Base Context" not in prompts[0]
