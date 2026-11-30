# ABOUTME: Tests for the sgx persistent agent storage layer
# ABOUTME: These tests define the contract for creating, loading, and updating named agents stored as JSON files

import json
import tempfile
from pathlib import Path

import pytest

# We will import from the module we're about to build
from sgx.threads import ThreadNameCollisionError, ThreadNotFoundError, ThreadStorage


def test_create_new_agent():
    """Creating a new agent should persist basic metadata and return the agent object."""
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = ThreadStorage(base_path=Path(tmpdir))

        thread = storage.create(name="research-thread", model="grok-4.3")

        assert thread.name == "research-thread"
        assert thread.model == "grok-4.3"
        assert len(thread.response_ids) == 0
        assert thread.created_at is not None

        # Should be persisted to disk
        thread_file = Path(tmpdir) / "threads" / "research-thread.json"
        assert thread_file.exists()

        data = json.loads(thread_file.read_text())
        assert data["name"] == "research-thread"
        assert data["model"] == "grok-4.3"


def test_create_agent_with_initial_response_id():
    """We should be able to create an agent that already has its first response ID."""
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = ThreadStorage(base_path=Path(tmpdir))

        thread = storage.create(
            name="first-thread", model="grok-4.3", initial_response_id="resp_abc123"
        )

        assert thread.response_ids == ["resp_abc123"]


def test_load_existing_agent():
    """Loading an agent by name should return the persisted state."""
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = ThreadStorage(base_path=Path(tmpdir))
        storage.create(name="test-thread", model="grok-4.3", initial_response_id="resp_001")

        loaded = storage.load("test-thread")

        assert loaded.name == "test-thread"
        assert loaded.response_ids == ["resp_001"]


def test_load_nonexistent_agent_raises():
    """Loading an agent that doesn't exist should raise a clear error."""
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = ThreadStorage(base_path=Path(tmpdir))

        with pytest.raises(ThreadNotFoundError, match="Thread 'ghost' not found"):
            storage.load("ghost")


def test_append_response_id():
    """Appending a new response ID should persist correctly and keep order."""
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = ThreadStorage(base_path=Path(tmpdir))
        _ = storage.create(name="thread-1", model="grok-4.3")

        storage.append_response("thread-1", "resp_002")
        storage.append_response("thread-1", "resp_003")

        reloaded = storage.load("thread-1")
        assert reloaded.response_ids == ["resp_002", "resp_003"]


def test_list_agents():
    """list() should return all created agents sorted by creation time."""
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = ThreadStorage(base_path=Path(tmpdir))

        storage.create("alpha", model="grok-4.3")
        storage.create("beta", model="grok-4.20-multi-agent")

        names = [t.name for t in storage.list()]
        assert names == ["alpha", "beta"]


def test_agent_name_sanitization():
    """Agent names with spaces or special characters should be safely converted to filenames."""
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = ThreadStorage(base_path=Path(tmpdir))

        _ = storage.create(name="My Research Agent!", model="grok-4.3")

        # Should still be loadable by original name
        loaded = storage.load("My Research Agent!")
        assert loaded.name == "My Research Agent!"

        # File on disk should be sanitized
        files = list((Path(tmpdir) / "threads").glob("*.json"))
        assert len(files) == 1
        assert "My_Research_Agent" in files[0].name or "my_research_agent" in files[0].name.lower()


def test_create_duplicate_thread_raises_and_force_recreates():
    """Recreating a thread discards history, so it must be explicit (#7)."""
    from sgx.threads import ThreadExistsError

    with tempfile.TemporaryDirectory() as tmpdir:
        storage = ThreadStorage(base_path=Path(tmpdir))
        storage.create(name="dup", model="grok-4.3", initial_response_id="resp_1")

        with pytest.raises(ThreadExistsError, match="already exists"):
            storage.create(name="dup", model="grok-4.3")

        recreated = storage.create(name="dup", model="grok-4.3", exist_ok=True)
        assert recreated.response_ids == []


def test_append_response_stores_turn_text():
    """Turn text is persisted locally at send time (#1)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = ThreadStorage(base_path=Path(tmpdir))
        storage.create(name="t", model="grok-4.3")
        storage.append_response("t", "resp_1", user="remember PINEAPPLE", grok="ok")

        reloaded = storage.load("t")
        assert reloaded.turns == [
            {"response_id": "resp_1", "user": "remember PINEAPPLE", "grok": "ok"}
        ]


def test_legacy_thread_without_turns_loads():
    """Thread files written before local turns existed must still load."""
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = ThreadStorage(base_path=Path(tmpdir))
        path = Path(tmpdir) / "threads" / "legacy.json"
        path.write_text(
            json.dumps(
                {
                    "name": "legacy",
                    "model": "grok-4.3",
                    "response_ids": ["resp_old"],
                    "created_at": "2026-01-01T00:00:00+00:00",
                    "last_used": "2026-01-01T00:00:00+00:00",
                }
            )
        )
        assert storage.load("legacy").turns == []


def test_thread_turns_fallback_extracts_real_api_shape():
    """Golden-shape test (#1): retrieve returns output[] only — no `input`,
    no top-level `output_text`. Turns must still recover Grok's text."""
    from sgx.threads import thread_turns

    with tempfile.TemporaryDirectory() as tmpdir:
        storage = ThreadStorage(base_path=Path(tmpdir))
        thread = storage.create(name="legacy", model="grok-4.3", initial_response_id="r1")

        def fake_retrieve(rid):
            assert rid == "r1"
            return {
                "id": "r1",
                "object": "response",
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "mcp ok", "annotations": []}],
                    }
                ],
                "status": "completed",
            }

        turns = thread_turns(thread, 5, retrieve=fake_retrieve)
        assert turns == [{"response_id": "r1", "user": "", "grok": "mcp ok"}]
        assert thread_turns(thread, 0, retrieve=fake_retrieve) == []


# --- Collision safety, legacy paths, delete guards, permissions ---


def test_names_that_sanitize_alike_get_distinct_files(tmp_path):
    storage = ThreadStorage(base_path=tmp_path)

    storage.create(name="a b", model="grok-4.7")
    storage.create(name="a/b", model="grok-4.7")

    assert storage._get_thread_path("a b") != storage._get_thread_path("a/b")
    assert storage.load("a b").name == "a b"
    assert storage.load("a/b").name == "a/b"


def test_case_variants_are_distinct_threads(tmp_path):
    storage = ThreadStorage(base_path=tmp_path)

    storage.create(name="Alpha", model="grok-4.7")
    storage.create(name="alpha", model="grok-4.7")

    assert storage.load("Alpha").name == "Alpha"
    assert storage.load("alpha").name == "alpha"


def test_pre_hash_legacy_thread_still_loads(tmp_path):
    """Threads written before hashed filenames must keep working."""
    import json

    threads_dir = tmp_path / "threads"
    threads_dir.mkdir(parents=True)
    (threads_dir / "my_research_agent.json").write_text(
        json.dumps(
            {
                "name": "My Research Agent!",
                "model": "grok-4.3",
                "response_ids": [],
                "created_at": "",
                "last_used": "",
                "turns": [],
            }
        )
    )
    storage = ThreadStorage(base_path=tmp_path)

    assert storage.load("My Research Agent!").name == "My Research Agent!"


def test_delete_refuses_a_file_holding_another_name(tmp_path):
    import json

    threads_dir = tmp_path / "threads"
    threads_dir.mkdir(parents=True)
    (threads_dir / "alpha.json").write_text(
        json.dumps({"name": "Alpha", "model": "grok-4.3", "response_ids": []})
    )
    storage = ThreadStorage(base_path=tmp_path)

    with pytest.raises(ThreadNameCollisionError):
        storage.delete("alpha")
    assert (threads_dir / "alpha.json").exists()


def test_thread_file_is_private(tmp_path):
    storage = ThreadStorage(base_path=tmp_path)
    storage.create(name="secret", model="grok-4.7")

    path = storage._get_thread_path("secret")
    assert path.stat().st_mode & 0o777 == 0o600


def test_locked_block_supports_multi_step_updates(tmp_path):
    storage = ThreadStorage(base_path=tmp_path)
    storage.create(name="multi", model="grok-4.7")

    with storage.locked("multi"):
        storage.append_response_unlocked("multi", "resp_a", user="u1", grok="g1")
        storage.append_response_unlocked("multi", "resp_b", user="u2", grok="g2")

    thread = storage.load("multi")
    assert thread.response_ids == ["resp_a", "resp_b"]


def test_legacy_file_is_retired_after_migration(tmp_path):
    """Writing a pre-hash thread must not leave a duplicate copy behind."""
    import json

    threads_dir = tmp_path / "threads"
    threads_dir.mkdir(parents=True)
    legacy = threads_dir / "my_research_agent.json"
    legacy.write_text(
        json.dumps(
            {
                "name": "My Research Agent!",
                "model": "grok-4.3",
                "response_ids": ["resp_old"],
                "created_at": "",
                "last_used": "",
                "turns": [],
            }
        )
    )
    storage = ThreadStorage(base_path=tmp_path)

    storage.append_response("My Research Agent!", "resp_new", user="u", grok="g")

    assert not legacy.exists()  # old file retired
    assert [t.name for t in storage.list()] == ["My Research Agent!"]
    assert storage.load("My Research Agent!").response_ids == ["resp_old", "resp_new"]


def test_legacy_file_holding_another_name_is_not_resolved(tmp_path):
    """A shared pre-hash filename must not make an unrelated name look present."""
    import json

    threads_dir = tmp_path / "threads"
    threads_dir.mkdir(parents=True)
    (threads_dir / "a_b.json").write_text(
        json.dumps({"name": "a/b", "model": "grok-4.3", "response_ids": []})
    )
    storage = ThreadStorage(base_path=tmp_path)

    assert storage.exists("a b") is False
    storage.create(name="a b", model="grok-4.7")  # must not collide

    assert storage.load("a b").name == "a b"
    assert storage.load("a/b").name == "a/b"
