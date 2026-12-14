"""Tests for console/capability completion change."""
import uuid
from pathlib import Path

import pytest


def _register(client, prefix="u", role_token=None, email=None):
    email = email or f"{prefix}_{uuid.uuid4().hex[:8]}@example.com"
    payload = {"email": email, "password": "pass"}
    if role_token:
        payload["invite_token"] = role_token
    resp = client.post("/api/auth/register", json=payload)
    assert resp.status_code == 200, resp.text
    token = resp.json()["token"]
    client.headers.update({"Authorization": f"Bearer {token}"})
    return token, resp.json()


def _bot(client, name="bot", config=None, add_scene=True):
    bot = client.post("/api/chatbots", json={
        "name": f"{name}_{uuid.uuid4().hex[:6]}",
        "config": config or {},
    }).json()
    if add_scene:
        client.post(f"/api/chatbots/{bot['id']}/scenes", json={
            "name": "greeting", "description": "greeting",
            "system_prompt": "You are helpful", "is_fallback": True,
        })
    return bot


class TestRBACAndInvite:
    def test_member_cannot_manage_bots(self, client):
        _register(client, "owner")
        member_email = f"member_{uuid.uuid4().hex[:8]}@example.com"
        invite = client.post("/api/workspace/invite", json={
            "email": member_email, "role": "member"
        }).json()["invite_token"]

        # Register member with a fresh client state
        client.headers.clear()
        _, member = _register(client, "member", role_token=invite, email=member_email)
        assert member["role"] == "member"
        resp = client.get("/api/chatbots")
        assert resp.status_code == 403

    def test_audit_logs_record_key_actions(self, client):
        _register(client, "audit")
        bot = _bot(client)
        client.post(f"/api/publish/{bot['id']}")
        logs = client.get("/api/audit-logs").json()
        actions = {log["action"] for log in logs}
        assert "create_bot" in actions
        assert "publish_bot" in actions


class TestNoCodeConfiguration:
    def test_templates_and_wizard_steps(self, client):
        _register(client, "wizard")
        data = client.get("/api/config-templates").json()
        assert len(data["templates"]) >= 4
        assert data["wizard_steps"] == ["bot", "intents", "tasks", "result"]
        assert data["max_intents"] == 10
        assert data["task_types"] == ["chat", "rag", "agent_rag"]
        assert len(data["app_templates"]) >= 4

    def test_app_template_creates_bot_with_intents(self, client):
        _register(client, "apptpl")
        templates = client.get("/api/app-templates").json()
        template = templates[0]
        resp = client.post(f"/api/app-templates/{template['id']}/apply?name=模板创建测试")
        assert resp.status_code == 200
        bot_id = resp.json()["id"]
        scenes = client.get(f"/api/chatbots/{bot_id}/scenes").json()
        assert len(scenes) == len(template["scenes"])
        assert scenes[0]["task_type"] in ("chat", "rag", "agent_rag")


class TestToolsAndMCP:
    def test_create_and_list_tool(self, client):
        _register(client, "tooluser")
        resp = client.post("/api/tools", json={
            "name": "查询工具", "tool_type": "http", "endpoint": "http://example.com/q",
        })
        assert resp.status_code == 200
        tools = client.get("/api/tools").json()
        assert any(t["name"] == "查询工具" for t in tools)

    def test_mcp_server_crud(self, client):
        _register(client, "mcpuser")
        resp = client.post("/api/mcp-servers", json={
            "name": "测试 MCP", "transport": "sse", "endpoint": "http://localhost:3000/sse",
        })
        assert resp.status_code == 200
        servers = client.get("/api/mcp-servers").json()
        assert any(s["name"] == "测试 MCP" for s in servers)
        sid = next(s["id"] for s in servers if s["name"] == "测试 MCP")
        assert client.delete(f"/api/mcp-servers/{sid}").status_code == 200
        assert all(s["id"] != sid for s in client.get("/api/mcp-servers").json())

    def test_invalid_mcp_transport_rejected(self, client):
        _register(client, "mcpbad")
        resp = client.post("/api/mcp-servers", json={"name": "bad", "transport": "invalid"})
        assert resp.status_code == 400


class TestVersioning:
    def test_manual_archive_compare_rollback(self, client):
        _register(client, "version")
        bot = _bot(client, config={"rag_preset": "standard"})
        client.put(f"/api/chatbots/{bot['id']}", json={
            "config": {"rag_preset": "deep", "suggestion_enabled": True}
        })

        # 保存草稿不再自动产生版本
        versions = client.get(f"/api/chatbots/{bot['id']}/versions").json()
        assert versions == []

        first = client.post(
            f"/api/chatbots/{bot['id']}/versions/archive",
            json={"change_note": "deep config"},
        ).json()
        assert first["duplicate"] is False and first["version_no"] == 1
        dup = client.post(
            f"/api/chatbots/{bot['id']}/versions/archive",
            json={"change_note": "same again"},
        ).json()
        assert dup["duplicate"] is True and dup["duplicate_no"] == 1

        client.put(f"/api/chatbots/{bot['id']}", json={"config": {"rag_preset": "fast"}})
        second = client.post(
            f"/api/chatbots/{bot['id']}/versions/archive",
            json={"change_note": "fast config"},
        ).json()
        versions = client.get(f"/api/chatbots/{bot['id']}/versions").json()
        assert len(versions) == 2
        assert versions[0]["config"]["rag_preset"] == "fast"

        compare = client.get(
            f"/api/chatbots/{bot['id']}/versions/compare",
            params={"a": second["id"], "b": first["id"]},
        ).json()
        assert compare["config_changed"]

        published = client.post(f"/api/publish/{bot['id']}")
        assert published.status_code == 200, published.text
        rollback = client.post(
            f"/api/chatbots/{bot['id']}/rollback",
            params={"version_id": first["id"]},
        )
        assert rollback.status_code == 200, rollback.text

    def test_version_edit_and_delete(self, client):
        _register(client, "veredit")
        bot = _bot(client, config={"rag_preset": "standard"})
        archived = client.post(
            f"/api/chatbots/{bot['id']}/versions/archive", json={"change_note": "v1"}
        ).json()
        vid = archived["id"]
        edited = client.put(
            f"/api/chatbots/{bot['id']}/versions/{vid}",
            json={"change_note": "edited note", "config": {"rag_preset": "deep"}},
        )
        assert edited.status_code == 200, edited.text
        versions = client.get(f"/api/chatbots/{bot['id']}/versions").json()
        assert versions[0]["change_note"] == "edited note"
        assert versions[0]["config"]["rag_preset"] == "deep"
        deleted = client.delete(f"/api/chatbots/{bot['id']}/versions/{vid}")
        assert deleted.status_code == 200, deleted.text
        assert client.get(f"/api/chatbots/{bot['id']}/versions").json() == []

    def test_publish_requires_scene(self, client):
        _register(client, "gate")
        bot = _bot(client, add_scene=False)
        resp = client.post(f"/api/publish/{bot['id']}")
        assert resp.status_code == 400


class TestABTesting:
    def test_deterministic_split(self, client):
        _register(client, "ab")
        bot = _bot(client)
        client.post(f"/api/chatbots/{bot['id']}/versions/archive", json={"change_note": "A"})
        client.put(f"/api/chatbots/{bot['id']}", json={"config": {"rag_preset": "fast"}})
        client.post(f"/api/publish/{bot['id']}")
        versions = client.get(f"/api/chatbots/{bot['id']}/versions").json()
        exp = client.post(f"/api/chatbots/{bot['id']}/ab-tests", json={
            "version_a_id": versions[0]["id"],
            "version_b_id": versions[1]["id"],
            "traffic_a": 50,
            "split_by": "user_id",
        }).json()
        client.post(f"/api/ab-tests/{exp['id']}/start")

        results = []
        for _ in range(3):
            resp = client.post(f"/api/public/chat/{bot['id']}", json={
                "message": "hello", "user_id": "stable_user"
            })
            assert resp.status_code == 200, resp.text
            results.append(resp.json()["version_id"])
        assert len(set(results)) == 1
        assert results[0] in {versions[0]["id"], versions[1]["id"]}


class TestTools:
    def test_create_bind_list_tools(self, client):
        _register(client, "tool")
        bot = _bot(client)
        scenes = client.get(f"/api/chatbots/{bot['id']}/scenes").json()
        tool = client.post("/api/tools", json={
            "name": "lookup", "tool_type": "http",
            "endpoint": "https://example.com/lookup", "method": "GET",
        }).json()
        bound = client.post(f"/api/scenes/{scenes[0]['id']}/tools", json={
            "tool_id": tool["id"],
            "permission_scope": {"type": "all", "values": []},
        })
        assert bound.status_code == 200, bound.text
        rows = client.get(f"/api/scenes/{scenes[0]['id']}/tools").json()
        assert any(r["tool_id"] == tool["id"] for r in rows)


class TestHandoffQueue:
    def test_handoff_creates_queue_item(self, client):
        _register(client, "handoff")
        config = {
            "handoff_enabled": True,
            "handoff_keywords": ["人工客服"],
            "handoff_wait_time": 30,
            "working_hours": {"start": "00:00", "end": "23:59", "outside_policy": "bot_continues"},
        }
        bot = _bot(client, config=config)
        resp = client.post("/api/chat", json={
            "chatbot_id": bot["id"], "user_id": "queue_user", "message": "我要找人工客服"
        })
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "handoff"
        items = client.get("/api/handoff/queue", params={"bot_id": bot["id"]}).json()
        assert any(item["status"] == "pending" for item in items)
        assert any("人工客服" in str(item["summary"]) for item in items)


class TestRAGOperations:
    def test_import_creates_document_record(self, client):
        _register(client, "ragops")
        kb = client.post("/api/knowledge-bases", json={"name": "docs"}).json()
        resp = client.post(
            f"/api/knowledge-bases/{kb['id']}/import?preset=standard",
            files=[("files", ("faq.txt", b"hello world", "text/plain"))],
        )
        # Batch import returns 200 with per-file results; without an embedding
        # key this file fails but the document record is still created.
        assert resp.status_code == 200, resp.text
        assert resp.json()["fail_count"] == 1
        docs = client.get(f"/api/rag-documents/{kb['id']}").json()["documents"]
        assert len(docs) == 1
        assert docs[0]["name"] == "faq.txt"
        assert docs[0]["status"] == "failed"

    def test_unsupported_format_rejected(self, client):
        _register(client, "ragfmt")
        kb = client.post("/api/knowledge-bases", json={"name": "fmt"}).json()
        resp = client.post(
            f"/api/knowledge-bases/{kb['id']}/import",
            files=[("files", ("bad.exe", b"MZ", "application/octet-stream"))],
        )
        assert resp.status_code == 200
        assert resp.json()["fail_count"] == 1
        assert "Unsupported" in resp.json()["results"][0]["error"]

    def test_delete_document_cleans_indexes(self, client):
        _register(client, "ragdel")
        kb = client.post("/api/knowledge-bases", json={"name": "del"}).json()
        client.post(
            f"/api/knowledge-bases/{kb['id']}/import",
            files=[("files", ("a.txt", b"user refund policy", "text/plain"))],
        )
        client.post(
            f"/api/knowledge-bases/{kb['id']}/import",
            files=[("files", ("b.txt", b"shipping time three days", "text/plain"))],
        )
        docs = client.get(f"/api/rag-documents/{kb['id']}").json()["documents"]
        assert len(docs) == 2
        resp = client.delete(f"/api/rag-documents/{docs[0]['id']}")
        assert resp.status_code == 200
        remaining = client.get(f"/api/rag-documents/{kb['id']}").json()["documents"]
        assert len(remaining) == 1

    def test_toggle_document_enabled(self, client):
        _register(client, "ragtoggle")
        kb = client.post("/api/knowledge-bases", json={"name": "toggle"}).json()
        client.post(
            f"/api/knowledge-bases/{kb['id']}/import",
            files=[("files", ("a.txt", b"user refund policy", "text/plain"))],
        )
        doc = client.get(f"/api/rag-documents/{kb['id']}").json()["documents"][0]
        assert doc["is_enabled"] is True
        resp = client.post(f"/api/rag-documents/{doc['id']}/toggle")
        assert resp.status_code == 200
        assert resp.json()["is_enabled"] is False
        doc_after = client.get(f"/api/rag-documents/{kb['id']}").json()["documents"][0]
        assert doc_after["is_enabled"] is False
        client.post(f"/api/rag-documents/{doc['id']}/toggle")
        assert client.get(f"/api/rag-documents/{kb['id']}").json()["documents"][0]["is_enabled"] is True

    def test_preset_resolution(self):
        from src.rag.presets import resolve_rag_config
        cfg = resolve_rag_config({"rag_preset": "deep", "top_k": 7})
        assert cfg["chunk_size"] == 300
        assert cfg["top_k"] == 7
        assert cfg["rerank"] is True


class TestMultiHit:
    def test_aggregate_primary_with_supplement(self):
        from src.engine.nodes import _aggregate
        result = _aggregate(["主回答", "补充回答"], "primary_with_supplement")
        assert result.startswith("主回答")
        assert "补充回答" in result

    def test_graph_compiles_multi_node(self):
        from src.engine.compiler import compile_graph
        graph = compile_graph(
            {"bot_id": "multi", "allow_multi_scene": True},
            {},
            [{"id": "s1", "name": "a", "is_fallback": False}],
        )
        assert graph is not None


class TestAnalyticsEnhancements:
    def test_trend_details_replay_export(self, client):
        _register(client, "metrics")
        bot = _bot(client)
        chat = client.post("/api/chat", json={
            "chatbot_id": bot["id"], "user_id": "u1", "message": "hello"
        })
        request_id = chat.json()["request_id"]
        assert client.get("/api/analytics/trend?metric=messages").status_code == 200
        details = client.get("/api/analytics/details").json()
        assert any(d["request_id"] == request_id for d in details)
        replay = client.get(f"/api/analytics/replay/{request_id}")
        assert replay.status_code == 200
        export = client.get("/api/analytics/export")
        assert export.status_code == 200
        assert "request_id" in export.text


class TestFrontendStructure:
    def test_static_modules_exist(self):
        root = Path(__file__).resolve().parents[1] / "src" / "service" / "static"
        required = [
            "index.html", "embed.html",
            "css/tokens.css", "css/base.css", "css/components.css", "css/pages.css",
            "js/core/api.js", "js/core/router.js", "js/core/modal.js", "js/core/toast.js",
            "js/views/editor.js", "js/views/publish.js", "js/views/analytics.js",
        ]
        for rel in required:
            assert (root / rel).exists(), rel

    def test_no_native_dialogs(self):
        root = Path(__file__).resolve().parents[1] / "src" / "service" / "static"
        text = "\n".join(p.read_text(encoding="utf-8") for p in root.rglob("*") if p.is_file())
        assert "alert(" not in text
        assert "confirm(" not in text
        assert "prompt(" not in text
