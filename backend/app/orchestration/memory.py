"""Short-term session memory: LangGraph checkpoints in process memory, bounded three ways.

The checkpointer is LangGraph's ``InMemorySaver``, chosen for the single-worker,
512 MB deployment: sessions themselves live in a SQLite file that a free host's
ephemeral disk loses on restart, so memory that outlives the process would only
outlive the sessions it belongs to. Nothing else stores conversation memory.

- **Per checkpoint.** The state keeps at most ``MAX_HISTORY_MESSAGES`` messages
  of bounded length, the constraints and the cart (``app.orchestration.state``).
- **Per session.** Turns run with ``durability="exit"`` (one checkpoint per turn),
  and after each turn ``BoundedInMemorySaver.prune`` keeps only the latest
  checkpoint of the thread with its pending writes and the channel values it
  references: LangGraph's ``keep_latest`` strategy, which ``InMemorySaver`` itself
  does not implement. A later interrupted workflow can still resume from it.
- **Across sessions.** One thread per active session, at most ``max_threads``
  (the session limit). Threads of sessions that expired or were reset are deleted
  by ``SessionMemory.retain`` (the session cleanup loop calls it every minute),
  and the least recently used thread is evicted if the limit is still exceeded.

A thread ID is derived from the session's public ID, which the server only learns
by resolving the caller's cookie: a client can never name another session's
thread. A reset or a new session gets a new public ID, so it starts empty.
Checkpoints are deserialized with LangGraph's strict allowlist (plain data and
LangGraph's own types only).
"""

import asyncio
from collections import OrderedDict
from collections.abc import Collection, Sequence

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

THREAD_PREFIX = "session-"


class BoundedInMemorySaver(InMemorySaver):
    """``InMemorySaver`` with ``prune``, so a thread keeps one checkpoint, not one per step.

    Written against the storage layout of ``langgraph-checkpoint`` 4.4 (``storage``,
    ``writes``, ``blobs``); the tests check that a pruned thread resumes with the same
    state. This graph uses no ``DeltaChannel`` and no transcripts, whose history a
    pruned chain could not rebuild, so a thread that has transcripts is never pruned.
    """

    def __init__(self) -> None:
        # allowed_msgpack_modules=None: only LangGraph's built-in safe types are revived.
        super().__init__(serde=JsonPlusSerializer(allowed_msgpack_modules=None))

    def prune(self, thread_ids: Sequence[str], *, strategy: str = "keep_latest") -> None:
        if strategy not in ("keep_latest", "delete"):
            raise ValueError("strategy must be keep_latest or delete")
        for thread_id in thread_ids:
            if strategy == "delete":
                self.delete_thread(thread_id)
                continue
            if any(key[0] == thread_id for key in self.transcripts):
                continue
            namespaces = self.storage.get(thread_id)
            if not namespaces:
                continue
            for namespace, checkpoints in namespaces.items():
                if not checkpoints:
                    continue
                latest = max(checkpoints)  # IDs sort by time, as in InMemorySaver.get_tuple
                checkpoint, metadata, _parent = checkpoints[latest]
                versions = self.serde.loads_typed(checkpoint)["channel_versions"]
                namespaces[namespace] = {latest: (checkpoint, metadata, None)}
                for key in [
                    key
                    for key in self.writes
                    if key[0] == thread_id and key[1] == namespace and key[2] != latest
                ]:
                    del self.writes[key]
                for key in [
                    key
                    for key in self.blobs
                    if key[0] == thread_id
                    and key[1] == namespace
                    and versions.get(key[2]) != key[3]
                ]:
                    del self.blobs[key]

    async def aprune(self, thread_ids: Sequence[str], *, strategy: str = "keep_latest") -> None:
        self.prune(thread_ids, strategy=strategy)

    def stats(self) -> dict[str, int]:
        """Sizes for operations and tests; no content."""
        return {
            "threads": sum(1 for namespaces in self.storage.values() if namespaces),
            "checkpoints": sum(
                len(checkpoints)
                for namespaces in self.storage.values()
                for checkpoints in namespaces.values()
            ),
            "blobs": len(self.blobs),
            "writes": sum(len(writes) for writes in self.writes.values()),
        }


class TurnInProgress(Exception):
    """Another turn of the same session is still running. Nothing was done."""

    def __init__(self) -> None:
        super().__init__("a turn of this session is already in progress")


class SessionMemory:
    """Which session threads exist, their per-session locks, and their removal."""

    def __init__(self, saver: BoundedInMemorySaver, *, max_threads: int) -> None:
        if max_threads < 1:
            raise ValueError("max_threads must be positive")
        self.saver = saver
        self.max_threads = max_threads
        self._threads: OrderedDict[str, asyncio.Lock] = OrderedDict()  # least recent first

    @staticmethod
    def thread_id(public_id: str) -> str:
        return f"{THREAD_PREFIX}{public_id}"

    def __len__(self) -> int:
        return len(self._threads)

    def __contains__(self, thread_id: object) -> bool:
        return thread_id in self._threads

    def lock(self, thread_id: str) -> asyncio.Lock:
        """The thread's lock, registering the thread as most recently used.

        Raises ``TurnInProgress`` while another turn of the session holds it.
        """
        lock = self._threads.get(thread_id)
        if lock is None:
            lock = self._threads[thread_id] = asyncio.Lock()
        elif lock.locked():
            raise TurnInProgress()
        self._threads.move_to_end(thread_id)
        self._evict(keep=thread_id)
        return lock

    def compact(self, thread_id: str) -> None:
        self.saver.prune([thread_id])

    def forget(self, thread_id: str) -> None:
        self._threads.pop(thread_id, None)
        self.saver.delete_thread(thread_id)

    def retain(self, active_public_ids: Collection[str]) -> int:
        """Delete the threads of sessions that are no longer active. Returns how many.

        A thread whose turn is still running is kept until the next call.
        """
        active = {self.thread_id(public_id) for public_id in active_public_ids}
        stale = [
            thread_id
            for thread_id, lock in self._threads.items()
            if thread_id not in active and not lock.locked()
        ]
        # Threads the saver holds without a registration (none in normal operation).
        stale += [
            thread_id
            for thread_id in list(self.saver.storage)
            if thread_id not in active and thread_id not in self._threads
        ]
        for thread_id in stale:
            self.forget(thread_id)
        return len(stale)

    def _evict(self, *, keep: str) -> None:
        while len(self._threads) > self.max_threads:
            for thread_id, lock in self._threads.items():
                if thread_id != keep and not lock.locked():
                    self.forget(thread_id)
                    break
            else:
                return  # every other thread is mid-turn; the next call evicts again
