import sys
import types

import jarvis_brain
import memory_store


def test_unrelated_message_drops_pending_action():
    ran = []
    jarvis_brain._queue_pending_action("send", lambda: ran.append(1))
    assert jarvis_brain._handle_pending_action("what is the time") is None
    assert jarvis_brain._handle_pending_action("yes") is None
    assert not ran


def test_confirm_still_runs_action():
    ran = []
    jarvis_brain._queue_pending_action("send", lambda: ran.append(1) or "done")
    assert jarvis_brain._handle_pending_action("Yes!") == "done"
    assert ran == [1]


def test_embedder_load_failure_falls_back(monkeypatch):
    def boom(**_):
        raise ValueError("offline")

    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=boom))
    monkeypatch.setattr(memory_store, "_embedder", None)
    monkeypatch.setattr(memory_store, "_FASTEMBED_UNAVAILABLE", False)
    assert memory_store.embed_texts(["hi"]) == []
    assert not memory_store.has_embedder()
