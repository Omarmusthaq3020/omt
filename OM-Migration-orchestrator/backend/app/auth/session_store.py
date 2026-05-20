"""Session storage abstraction.

In-memory implementation today. The interface is deliberately narrow so it
can be swapped for Redis (or any other shared store) without touching the
auth or tool layers.
"""

from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, Iterator, Optional


class SessionStore(ABC):
    @abstractmethod
    def get(self, session_id: str) -> Optional[Dict[str, Any]]:
        ...

    @abstractmethod
    def set(self, session_id: str, value: Dict[str, Any]) -> None:
        ...

    @abstractmethod
    def delete(self, session_id: str) -> None:
        ...

    @abstractmethod
    def iter_sessions(self) -> Iterator[tuple[str, Dict[str, Any]]]:
        ...


class InMemorySessionStore(SessionStore):
    def __init__(self, ttl_seconds: int):
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._data: Dict[str, Dict[str, Any]] = {}

    def get(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            session = self._data.get(session_id)
            if not session:
                return None
            if time.time() - session.get("created_at", 0) > self._ttl:
                del self._data[session_id]
                return None
            return session

    def set(self, session_id: str, value: Dict[str, Any]) -> None:
        with self._lock:
            value.setdefault("created_at", time.time())
            self._data[session_id] = value

    def delete(self, session_id: str) -> None:
        with self._lock:
            self._data.pop(session_id, None)

    def iter_sessions(self) -> Iterator[tuple[str, Dict[str, Any]]]:
        with self._lock:
            snapshot = list(self._data.items())
        for sid, session in snapshot:
            yield sid, session

    def purge_expired(self) -> int:
        now = time.time()
        removed = 0
        with self._lock:
            for sid in list(self._data.keys()):
                if now - self._data[sid].get("created_at", 0) > self._ttl:
                    del self._data[sid]
                    removed += 1
        return removed
