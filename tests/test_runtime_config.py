"""Runtime configuration defaults, compatibility and validation."""
import uuid

from src.service.configuration import (
    normalize_runtime_config, validate_runtime_config,
)


def test_legacy_config_gets_confirmed_defaults():
    config = normalize_runtime_config({})
    assert config["model_rotation"] == "none"
    assert config["model_failover"] == "none"
    assert config["failure_policy"]["rag"]["action"] == "none"
    assert config["failure_policy"]["tool"]["action"] == "none"
    assert config["failure_policy"]["rag"]["retries"] == 0
    assert config["handoff_enabled"] is False
    assert config["short_term_memory_enabled"] is True
    assert config["long_term_memory_enabled"] is True
    assert config["long_term_memory_every_turns"] == 5
    assert config["feedback_enabled"] is True
    assert config["suggestion_enabled"] is True


def test_explicit_false_and_zero_survive_normalization():
    source = {
        "handoff_enabled": False,
        "short_term_memory_enabled": False,
        "long_term_memory_enabled": False,
        "feedback_enabled": False,
        "suggestion_enabled": False,
        "model_rotation_every_n_turns": 1,
        "handoff_wait_time": 0,
        "failure_policy": {
            "rag": {"action": "retry", "retries": 0, "fallback_msg": ""},
            "tool": {"action": "retry", "retries": 0, "fallback_msg": ""},
        },
    }
    config = normalize_runtime_config(source)
    for key in (
        "handoff_enabled", "short_term_memory_enabled", "long_term_memory_enabled",
        "feedback_enabled", "suggestion_enabled",
    ):
        assert config[key] is False
    assert config["handoff_wait_time"] == 0
    assert config["failure_policy"]["rag"]["retries"] == 0
    assert config["failure_policy"]["rag"]["fallback_msg"] == ""
    assert source["failure_policy"]["rag"]["action"] == "retry"


def test_legacy_round_robin_and_failure_aliases_are_mapped():
    config = normalize_runtime_config({
        "model_strategy": "round_based",
        "failure_policy": {
            "rag": {"action": "degrade", "retries": "2"},
            "tool": {"action": "ignore"},
        },
    })
    assert config["model_rotation"] == "none"
    assert config["context_strategy"] == "none"
    assert config["primary_model"] == ""
    assert config["backup_model"] == ""
    assert config["char_threshold"] == 0
    assert config["char_upgrade_model"] == ""
    assert config["failure_policy"]["rag"]["action"] == "degrade_to_no_rag"
    assert config["failure_policy"]["rag"]["retries"] == 2
    assert config["failure_policy"]["tool"]["action"] == "continue_without_result"


def test_invalid_runtime_values_are_rejected():
    errors = validate_runtime_config({
        "model_rotation_every_n_turns": 0,
        "long_term_memory_every_turns": -1,
        "handoff_confidence_threshold": 1.2,
        "short_term_memory_enabled": "yes",
        "failure_policy": {"rag": {"action": "bad", "retries": -1}},
        "working_hours": {"start": "25:00"},
    })
    assert len(errors) >= 5


def test_api_returns_defaults_without_rewriting_and_preserves_false(client):
    email = f"config_{uuid.uuid4().hex[:8]}@example.com"
    registered = client.post("/api/auth/register", json={"email": email, "password": "pass"})
    token = registered.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    created = client.post("/api/chatbots", json={"name": "legacy", "config": {}}, headers=headers)
    assert created.status_code == 200
    bot_id = created.json()["id"]
    fetched = client.get(f"/api/chatbots/{bot_id}", headers=headers).json()
    assert fetched["draft_config"]["suggestion_enabled"] is True
    assert fetched["draft_config"]["handoff_enabled"] is False
    scene = client.post(f"/api/chatbots/{bot_id}/scenes", headers=headers, json={
        "name": "default", "is_fallback": True,
    })
    assert scene.status_code == 200, scene.text

    updated = client.put(f"/api/chatbots/{bot_id}", headers=headers, json={"config": {
        "suggestion_enabled": False,
        "short_term_memory_enabled": False,
        "failure_policy": {"rag": {"action": "none", "retries": 0}},
    }})
    assert updated.status_code == 200, updated.text
    fetched = client.get(f"/api/chatbots/{bot_id}", headers=headers).json()
    assert fetched["draft_config"]["suggestion_enabled"] is False
    assert fetched["draft_config"]["short_term_memory_enabled"] is False

    invalid = client.post("/api/chatbots", headers=headers, json={
        "name": "invalid", "config": {"failure_policy": {"tool": {"retries": -2}}},
    })
    assert invalid.status_code == 400
