"""Atomic reservation stores. A reservation is never stolen, including after a crash."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Literal, Protocol

State = Literal["pending", "committed", "unknown"]


@dataclass(frozen=True)
class Entry:
    binding: str
    state: State = "pending"
    output: str = "{}"


class Store(Protocol):
    def claim(self, key: str, binding: str) -> Entry | None:
        """Return None only to the first caller, otherwise the previous entry."""
        ...

    def finish(self, key: str, entry: Entry) -> None: ...


class MemoryStore:
    """Process-local store with a hard limit. Refuse new operations rather than evict receipts."""

    def __init__(self, limit: int = 10000) -> None:
        self._entries: dict[str, Entry] = {}
        self._lock = Lock()
        self._limit = limit

    def claim(self, key: str, binding: str) -> Entry | None:
        with self._lock:
            if key in self._entries:
                return self._entries[key]
            if len(self._entries) >= self._limit:
                raise RuntimeError("reservation limit reached")
            self._entries[key] = Entry(binding)
            return None

    def finish(self, key: str, entry: Entry) -> None:
        with self._lock:
            if entry.state == "pending" or self._entries.get(key) != Entry(entry.binding):
                raise RuntimeError("reservation mismatch")
            self._entries[key] = entry


class SQLiteStore:
    """Use a private, application-owned local file. Each transition is one transaction."""

    def __init__(self, path: Path) -> None:
        self._path = path.resolve()
        with closing(self._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS guard_v1 (
                operation TEXT PRIMARY KEY, binding TEXT NOT NULL,
                state TEXT NOT NULL CHECK (state IN ('pending','committed','unknown')),
                output TEXT NOT NULL)""")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=0.1)

    def claim(self, key: str, binding: str) -> Entry | None:
        with closing(self._connect()) as db, db:
            cursor = db.execute(
                """INSERT INTO guard_v1 VALUES (?,?,'pending','{}')
                    ON CONFLICT(operation) DO NOTHING""",
                (key, binding),
            )
            if cursor.rowcount == 1:
                return None
            row = db.execute(
                "SELECT binding,state,output FROM guard_v1 WHERE operation=?", (key,)
            ).fetchone()
            if row is None or row[1] not in ("pending", "committed", "unknown"):
                raise RuntimeError("invalid reservation")
            return Entry(*row)

    def finish(self, key: str, entry: Entry) -> None:
        with closing(self._connect()) as db, db:
            if (
                entry.state == "pending"
                or db.execute(
                    """UPDATE guard_v1 SET state=?,output=?
                  WHERE operation=? AND binding=? AND state='pending'""",
                    (entry.state, entry.output, key, entry.binding),
                ).rowcount
                != 1
            ):
                raise RuntimeError("reservation mismatch")
