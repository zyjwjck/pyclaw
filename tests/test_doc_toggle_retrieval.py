"""Tests for disabled-document filtering in RAG retrieval."""
import uuid
from unittest.mock import patch

import numpy as np
from langchain_core.messages import HumanMessage

from src.engine.rag_retriever import retrieve_debug


def _setup_docs(kb_id, session_factory):
    from src.storage.models import RagDocumentModel
    s = next(session_factory())
    try:
        for did, name, enabled in [
            (f"{kb_id}_a", "enabled.txt", True),
            (f"{kb_id}_b", "disabled.txt", False),
        ]:
            s.add(RagDocumentModel(
                id=did, kb_id=kb_id, workspace_id="ws", name=name,
                file_path="x", format="txt", status="completed",
                chunk_count=1, is_enabled=enabled,
            ))
        s.commit()
    finally:
        s.close()


def test_disabled_document_not_retrieved():
    kb_id = f"doctog_{uuid.uuid4().hex[:8]}"
    from src.storage.models import get_db_session
    _setup_docs(kb_id, get_db_session)

    state = {
        "messages": [HumanMessage(content="refund")],
        "_rag_config": {"rag_preset": "standard"},
        "user_id": "u1",
    }
    with patch("src.engine.rag_retriever._check_access", return_value=(True, "ok")), \
         patch("src.engine.rag_retriever._embed_query", return_value=np.array([0.1, 0.2], dtype="float32")), \
         patch("src.storage.faiss_store.get_vector_store") as mock_store:
        mock_store.return_value.search.return_value = [
            {"doc_id": f"{kb_id}_a", "text": "refund enabled", "score": 0.9},
            {"doc_id": f"{kb_id}_b", "text": "refund disabled", "score": 0.8},
        ]
        with patch("src.engine.rag_retriever._bm25_search", return_value=[]):
            result = retrieve_debug(state, kb_id)

    assert len(result["sources"]) == 1
    assert result["sources"][0]["doc_id"] == f"{kb_id}_a"
