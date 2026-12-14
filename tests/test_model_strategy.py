"""Backup-model failover and workspace support-model resolution."""
from types import SimpleNamespace

import pytest

from src.engine.llm_caller import call_llm


def _state(models, **config):
    return {
        "messages": [],
        "model_pool": list(models),
        "_llm_models": {mid: {"model_name": mid, "base_url": f"https://{mid}.test",
                              "api_key": "key"} for mid in models},
        "_runtime_config": {
            "model_rotation": "none", "model_failover": "none", **config,
        },
        "_user_turn_count": 1,
    }


def test_failover_uses_each_models_own_connection(monkeypatch):
    import src.engine.llm_caller as caller
    clients = {}

    class FakeCompletions:
        def __init__(self, mid):
            self.mid = mid

        def create(self, **kwargs):
            if self.mid == "A":
                raise RuntimeError("timeout")
            return SimpleNamespace(choices=[SimpleNamespace(
                message=SimpleNamespace(content="from B")
            )])

    class FakeClient:
        def __init__(self, mid):
            self.chat = SimpleNamespace(completions=FakeCompletions(mid))

    def fake_client(config):
        mid = config["model_name"]
        clients[mid] = config
        return FakeClient(mid)

    monkeypatch.setattr(caller, "_get_llm_client", fake_client)
    state = _state(["A", "B"], model_failover="next_model")
    response, model, events = call_llm(state, {"llm_model_id": None}, "system")
    assert response == "from B" and model == "B"
    assert clients["A"]["base_url"] == "https://A.test"
    assert clients["B"]["base_url"] == "https://B.test"
    switch = next(e for e in events if e["type"] == "model_switch")
    assert switch["from"] == "A" and switch["to"] == "B"


def test_backup_model_is_used_when_primary_fails(monkeypatch):
    import src.engine.llm_caller as caller
    attempted = []

    class FakeCompletions:
        def create(self, **kwargs):
            attempted.append(kwargs["model"])
            if kwargs["model"] == "A":
                raise RuntimeError("boom")
            return SimpleNamespace(choices=[SimpleNamespace(
                message=SimpleNamespace(content="from B")
            )])

    class FakeClient:
        def __init__(self, config):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(caller, "_get_llm_client", lambda config: FakeClient(config))
    state = _state(["A", "B"], backup_model="B")
    response, model, events = call_llm(state, {"llm_model_id": None}, "system")
    assert response == "from B" and model == "B"
    assert attempted == ["A", "B"]


def test_no_failover_and_bad_request_stop(monkeypatch):
    import src.engine.llm_caller as caller
    calls = []

    class BadRequest(Exception):
        status_code = 400

    def fake_do_call(mid, messages, config, prompt):
        calls.append(mid)
        raise BadRequest("bad request")

    monkeypatch.setattr(caller, "_do_call", fake_do_call)
    state = _state(["A", "B"], model_failover="next_model")
    response, model, events = call_llm(state, {"llm_model_id": None}, "system")
    assert calls == ["A"]
    assert "暂时不可用" in response
    assert events[-1]["attempts"][0]["error_category"] == "invalid_request"

    calls.clear()
    state = _state(["A", "B"])
    monkeypatch.setattr(caller, "_do_call", lambda mid, *a: (_ for _ in ()).throw(
        TimeoutError("timed out")
    ))
    call_llm(state, {"llm_model_id": None}, "system")
    assert calls == []  # replaced function does not append; no failover assertion below

    # Use a recording function to prove no second model with failover=none.
    attempted = []

    def timeout(mid, *args):
        attempted.append(mid)
        raise TimeoutError("timed out")

    monkeypatch.setattr(caller, "_do_call", timeout)
    call_llm(state, {"llm_model_id": None}, "system")
    assert attempted == ["A"]


def test_support_model_prefers_enabled_workspace_database_model(monkeypatch):
    from src.engine.llm_caller import resolve_support_model
    from src.storage.models import LLMModel, get_db_session
    import uuid

    db = next(get_db_session())
    from src.storage.models import WorkspaceModel
    workspace = WorkspaceModel(id=uuid.uuid4().hex, name="support")
    db.add(workspace)
    active = LLMModel(
        id=uuid.uuid4().hex, workspace_id=workspace.id, name="active",
        base_url="https://active.test", model_name="active-model",
        api_key_encrypted="key", model_type="llm", enabled=True,
    )
    disabled = LLMModel(
        id=uuid.uuid4().hex, workspace_id=workspace.id, name="disabled",
        base_url="https://disabled.test", model_name="disabled-model",
        api_key_encrypted="key", model_type="llm", enabled=False,
    )
    db.add_all([active, disabled])
    db.commit()
    active_id = active.id
    workspace_id = workspace.id
    db.close()

    client, model, model_id = resolve_support_model({
        "_workspace_id": workspace_id, "_runtime_config": {},
    })
    assert client is not None and model == "active-model" and model_id == active_id
