"""Tests for engine: classifier, graph compilation, multi-hit."""
import json
from unittest.mock import MagicMock, patch

from src.engine.classifier import classify_intent
from src.engine.state import SceneInfo


def _classify_with_llm(message, scenes, matches: dict) -> dict:
    """Classify with a mocked LLM response."""
    llm_response = MagicMock()
    llm_response.choices = [MagicMock()]
    llm_response.choices[0].message.content = json.dumps(matches)
    client = MagicMock()
    client.chat.completions.create.return_value = llm_response
    with patch("os.getenv", return_value="test-key"), \
         patch("openai.OpenAI", return_value=client):
        return classify_intent(message, scenes, {})


class TestClassifier:
    def test_llm_match_single(self):
        scenes = [SceneInfo(
            scene_id="s1", name="greeting", description="打招呼",
            system_prompt="你好", llm_model_id=None,
            kb_id=None, is_fallback=False,
        )]
        result = _classify_with_llm("你好啊", scenes, {"scene_id": "s1", "confidence": 0.9})
        assert len(result["matched"]) >= 1
        assert result["matched"][0]["scene_id"] == "s1"
        assert result["status"] == "ok"

    def test_no_match_no_fallback(self):
        scenes = [SceneInfo(
            scene_id="s1", name="greeting", description="打招呼",
            system_prompt="你好", llm_model_id=None,
            kb_id=None, is_fallback=False,
        )]
        result = classify_intent("今天天气怎么样", scenes, {})
        assert result["status"] == "fallback"
        assert result["primary"] is None

    def test_fallback_scene_used(self):
        scenes = [
            SceneInfo(scene_id="s1", name="greeting", description="打招呼",
                      system_prompt="你好", llm_model_id=None,
                      kb_id=None, is_fallback=False),
            SceneInfo(scene_id="s2", name="default", description="兜底",
                      system_prompt="我不知道", llm_model_id=None,
                      kb_id=None, is_fallback=True),
        ]
        result = classify_intent("今天天气怎么样", scenes, {})
        assert result["primary"]["scene_id"] == "s2"
        assert result["status"] == "ok"

    def test_llm_highest_score_wins(self):
        scenes = [
            SceneInfo(scene_id="s1", name="weather", description="天气",
                      system_prompt="", llm_model_id=None,
                      kb_id=None, is_fallback=False),
            SceneInfo(scene_id="s2", name="sports", description="运动",
                      system_prompt="", llm_model_id=None,
                      kb_id=None, is_fallback=False),
        ]
        result = _classify_with_llm(
            "今天天气怎么样，适合运动吗", scenes,
            {"matches": [
                {"scene_id": "s1", "confidence": 0.6},
                {"scene_id": "s2", "confidence": 0.9},
            ]},
        )
        assert result["primary"]["scene_id"] == "s2"


class TestGraphCompilation:
    def test_compile_graph_creates_nodes(self):
        from src.engine.compiler import compile_graph
        bot_config = {"bot_id": "test", "allow_multi_intent": False,
                       "allow_multi_scene": False, "allow_multi_task": False,
                       "model_strategy": "fixed", "model_pool": []}
        scenes = [{"id": "s1", "name": "greeting", "description": "打招呼",
                    "system_prompt": "你好", "is_fallback": False}]
        graph = compile_graph(bot_config, {}, scenes)
        assert graph is not None

    def test_graph_snapshot_saved(self):
        from src.engine.compiler import compile_graph
        from src.config.settings import LOG_DIR
        bot_config = {"bot_id": "snapshot_test", "allow_multi_intent": False,
                       "allow_multi_scene": False, "allow_multi_task": False,
                       "model_strategy": "fixed", "model_pool": []}
        scenes = [{"id": "s1", "name": "test", "description": "",
                    "system_prompt": "", "is_fallback": True}]
        compile_graph(bot_config, {}, scenes)
        snapshots = list((LOG_DIR / "graph_snapshots").glob("snapshot_test_*.json"))
        assert len(snapshots) >= 1


class TestMemoryIsolation:
    def test_session_key_format(self):
        from src.memory.short_term import session_key
        # Bot-isolated session key: bot_id:user_id.session_id
        key1 = session_key("botA", "user1", "sess1")
        key2 = session_key("botA", "user2", "sess1")
        key3 = session_key("botB", "user1", "sess1")
        assert key1 == "botA:user1.sess1"
        assert key1 != key2
        assert key1 != key3  # different bot

    def test_long_term_memory_isolation(self, client, monkeypatch):
        resp = client.post("/api/auth/register", json={"email": "mem@example.com", "password": "pass"})
        token = resp.json()["token"]
        client.headers.update({"Authorization": f"Bearer {token}"})
        bot = client.post("/api/chatbots", json={"name": "mem_bot", "config": {}}).json()

        # Bypass the LLM extractor by mocking the llm caller via resolve_support_model
        import src.memory.long_term as long_mem

        def fake_extract(*args, **kwargs):
            conversation = args[2] if len(args) > 2 else ""
            facts = []
            if "apples" in conversation:
                facts = ["UserA likes apples"]
            elif "bananas" in conversation:
                facts = ["UserB likes bananas"]
            from src.memory.long_term import normalize_fact
            session = next(long_mem.get_db_session())
            for content in facts:
                try:
                    session.add(long_mem.LongTermMemoryModel(
                        user_id=args[0], chatbot_id=args[1], content=content,
                        fingerprint=normalize_fact(content),
                    ))
                    session.commit()
                except Exception:
                    session.rollback()
            session.close()
            return {"status": "success", "added": len(facts), "model_id": "fake"}

        monkeypatch.setattr(long_mem, "extract_and_save", fake_extract)

        from src.memory.long_term import get_long_term_memory, extract_and_save
        extract_and_save("userA", bot["id"], "UserA likes apples")
        extract_and_save("userB", bot["id"], "UserB likes bananas")
        memA = get_long_term_memory("userA", bot["id"])
        memB = get_long_term_memory("userB", bot["id"])
        assert "apples" in memA, f"userA mem missing apples: {memA!r}"
        assert "bananas" in memB, f"userB mem missing bananas: {memB!r}"
        assert "bananas" not in memA
        assert "apples" not in memB