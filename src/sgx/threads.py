# ABOUTME: Persistent agent storage and management for sgx
# ABOUTME: Handles creation, loading, and updating of named stateful agents using local JSON files

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, List, Optional

try:  # POSIX advisory locking; absent on Windows, where we degrade to in-process only
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]


@dataclass
class Thread:
    name: str
    model: str
    response_ids: List[str] = field(default_factory=list)
    created_at: str = ""
    last_used: str = ""
    # Local transcript: [{response_id, user, grok}]. The xAI retrieve endpoint
    # does not return the original user input, so turns are recorded at send
    # time; legacy threads (written before turns existed) simply have [].
    turns: List[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "model": self.model,
            "response_ids": self.response_ids,
            "created_at": self.created_at,
            "last_used": self.last_used,
            "turns": self.turns,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Thread":
        return cls(
            name=data["name"],
            model=data["model"],
            response_ids=data.get("response_ids", []),
            created_at=data.get("created_at", ""),
            last_used=data.get("last_used", ""),
            turns=data.get("turns", []),
        )


class ThreadNotFoundError(Exception):
    pass


class ThreadExistsError(Exception):
    pass


class ThreadNameCollisionError(Exception):
    """Two different thread names map to the same file (pre-hash legacy data)."""


class ThreadStorage:
    """Manages persistent research threads stored as JSON files under a base directory."""

    def __init__(self, base_path: Optional[Path] = None):
        if base_path is None:
            base_path = Path.home() / ".sgx"
        self.base_path = base_path
        self.threads_dir = self.base_path / "threads"
        self.threads_dir.mkdir(parents=True, exist_ok=True)

    def _sanitize_name(self, name: str) -> str:
        """Convert thread name to a safe filename component."""
        name = re.sub(r"[^a-zA-Z0-9_-]", "_", name)
        name = re.sub(r"_+", "_", name).strip("_")
        return name.lower() or "unnamed"

    def _get_thread_path(self, name: str) -> Path:
        """Resolve the file for a thread name.

        Only names that survive sanitizing byte-for-byte keep the historical
        filename. Anything the sanitizer rewrites ("My Research Agent!", "a/b")
        gets a short hash suffix, so distinct names can never share a file —
        and "Alpha" no longer aliases "alpha".
        """
        safe = self._sanitize_name(name)
        if safe != name:
            digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
            safe = f"{safe}-{digest}"
        return self.threads_dir / f"{safe}.json"

    def _legacy_thread_path(self, name: str) -> Path:
        """Pre-hash location for names the sanitizer rewrote (upgrade path)."""
        return self.threads_dir / f"{self._sanitize_name(name)}.json"

    @contextlib.contextmanager
    def _locked(self, name: str) -> Iterator[None]:
        """Cross-process advisory lock for one thread (no-op without fcntl)."""
        if fcntl is None:  # pragma: no cover - Windows
            yield
            return
        lock_path = self._get_thread_path(name).with_suffix(".lock")
        with open(lock_path, "a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    @contextlib.contextmanager
    def locked(self, name: str) -> Iterator[None]:
        """Hold the thread lock across a multi-step read/modify/write.

        `flock` is not re-entrant across descriptors, so code inside the block
        must call `append_response_unlocked` / `create_unlocked`, never the
        locking wrappers.
        """
        with self._locked(name):
            yield

    def exists(self, name: str) -> bool:
        return self._resolve_existing_path(name) is not None

    def _resolve_existing_path(self, name: str) -> Optional[Path]:
        """Return the file holding this exact thread, tolerating legacy names.

        A legacy filename is only accepted when the file's stored name matches
        exactly: two names can share a pre-hash filename ("a b" and "a/b"), and
        resolving by filename alone would hand back the wrong thread.
        """
        primary = self._get_thread_path(name)
        if primary.exists():
            return primary
        legacy = self._legacy_thread_path(name)
        if legacy == primary or not legacy.exists():
            return None
        try:
            stored = json.loads(legacy.read_text()).get("name")
        except Exception:
            return None
        return legacy if stored == name else None

    def create(
        self,
        name: str,
        model: str,
        initial_response_id: Optional[str] = None,
        exist_ok: bool = False,
    ) -> Thread:
        """Create a new persistent research thread.

        Raises ThreadExistsError if a thread with this name already exists,
        unless exist_ok=True — recreating a thread discards its response
        history, so it must never happen silently.
        """
        with self._locked(name):
            return self.create_unlocked(
                name,
                model,
                initial_response_id=initial_response_id,
                exist_ok=exist_ok,
            )

    def create_unlocked(
        self,
        name: str,
        model: str,
        initial_response_id: Optional[str] = None,
        exist_ok: bool = False,
    ) -> Thread:
        """Body of create(); caller already holds `locked(name)`."""
        existing_path = self._resolve_existing_path(name)
        if existing_path is not None:
            stored = json.loads(existing_path.read_text()).get("name")
            if stored is not None and stored != name:
                raise ThreadNameCollisionError(
                    f"Thread name '{name}' is already used by '{stored}'. "
                    "Pick a different name or delete the other thread first."
                )
            if not exist_ok:
                raise ThreadExistsError(f"Thread '{name}' already exists")
        now = datetime.now(timezone.utc).isoformat()
        response_ids = [initial_response_id] if initial_response_id else []

        thread = Thread(
            name=name,
            model=model,
            response_ids=response_ids,
            created_at=now,
            last_used=now,
        )

        self._save_thread(thread)
        return thread

    def load(self, name: str) -> Thread:
        """Load an existing thread by its original name."""
        path = self._resolve_existing_path(name)

        if path is None:
            raise ThreadNotFoundError(f"Thread '{name}' not found")

        data = json.loads(path.read_text())
        stored_name = data.get("name")
        if stored_name is not None and stored_name != name:
            # Two names sanitized to the same file before hashing was added.
            raise ThreadNameCollisionError(
                f"Thread name '{name}' maps to the same file as '{stored_name}'. "
                "Rename one of them or recreate it with `sgx thread new`."
            )
        return Thread.from_dict(data)

    def append_response(
        self,
        name: str,
        response_id: str,
        user: Optional[str] = None,
        grok: Optional[str] = None,
    ) -> Thread:
        """Append a new response ID (and, when known, the turn text) to a thread."""
        with self._locked(name):
            return self.append_response_unlocked(name, response_id, user=user, grok=grok)

    def append_response_unlocked(
        self,
        name: str,
        response_id: str,
        user: Optional[str] = None,
        grok: Optional[str] = None,
    ) -> Thread:
        """Body of append_response(); caller already holds `locked(name)`."""
        thread = self.load(name)
        thread.response_ids.append(response_id)
        if user is not None or grok is not None:
            thread.turns.append(
                {"response_id": response_id, "user": user or "", "grok": grok or ""}
            )
        thread.last_used = datetime.now(timezone.utc).isoformat()

        self._save_thread(thread)
        return thread

    def delete(self, name: str) -> None:
        """Delete a thread's stored history (there is no undo).

        The stored name is verified before unlinking, so deleting "alpha" can
        never remove a different thread that happens to share a filename.
        """
        with self._locked(name):
            path = self._resolve_existing_path(name)
            if path is None:
                raise ThreadNotFoundError(f"Thread '{name}' not found")
            stored_name = json.loads(path.read_text()).get("name")
            if stored_name is not None and stored_name != name:
                raise ThreadNameCollisionError(
                    f"Refusing to delete: '{path.name}' holds thread '{stored_name}', not '{name}'."
                )
            path.unlink()

    def list(self) -> List[Thread]:
        """Return all threads, sorted by creation time (oldest first)."""
        threads: List[Thread] = []

        for file in sorted(self.threads_dir.glob("*.json")):
            try:
                data = json.loads(file.read_text())
                threads.append(Thread.from_dict(data))
            except Exception:
                continue  # Skip corrupted files

        # Sort by created_at
        threads.sort(key=lambda t: t.created_at or "")
        return threads

    def _save_thread(self, thread: Thread) -> None:
        """Atomically write one thread file (0600, same-directory temp + replace)."""
        path = self._get_thread_path(thread.name)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=f".{path.stem}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(thread.to_dict(), handle, indent=2)
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, path)
            # Migrating a pre-hash thread: drop the old file, or list() shows
            # the same thread twice and delete() gets resurrected on next load.
            legacy = self._legacy_thread_path(thread.name)
            if legacy != path and legacy.exists():
                try:
                    if json.loads(legacy.read_text()).get("name") == thread.name:
                        legacy.unlink()
                except Exception:
                    pass
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise


def thread_turns(thread: Thread, limit: int, retrieve=None) -> List[dict]:
    """Build [{response_id, user, grok}] for the last `limit` turns of a thread.

    Locally stored turns (recorded at send time) are authoritative. For legacy
    response IDs with no stored turn, the response is fetched via `retrieve`
    (default: sgx.client.retrieve_response) and the assistant text is
    extracted from the real Responses API shape; user text is unavailable
    from that endpoint and stays "". Retrieval failures omit that turn's
    text (empty strings) rather than aborting the whole listing.
    """
    if limit < 1:
        return []
    stored = {t.get("response_id"): t for t in thread.turns}
    turns: List[dict] = []
    for rid in thread.response_ids[-limit:]:
        local = stored.get(rid)
        if local is not None:
            turns.append(
                {
                    "response_id": rid,
                    "user": str(local.get("user", "")),
                    "grok": str(local.get("grok", "")),
                }
            )
            continue
        grok = ""
        try:
            if retrieve is None:
                from .client import retrieve_response as retrieve
            from .client import extract_output_text

            grok = extract_output_text(retrieve(rid))
        except Exception:
            grok = ""
        turns.append({"response_id": rid, "user": "", "grok": grok})
    return turns
