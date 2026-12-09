"""Per-site SQLite event log and atomic recovery snapshot.

Sites own independent databases; no central database is used for federation state.
"""

from __future__ import annotations

import json
import sqlite3
from threading import RLock
from pathlib import Path
from typing import Any


class SiteJournal:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.lock = RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
            "name TEXT NOT NULL, data TEXT NOT NULL)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS snapshot (id INTEGER PRIMARY KEY CHECK(id=1), "
            "data TEXT NOT NULL)"
        )
        self.db.commit()

    def record(self, name: str, details: dict[str, Any], state: dict[str, Any]) -> None:
        # Audit and state are committed in one local transaction.
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO events (name, data) VALUES (?, ?)",
                (name, json.dumps(details, sort_keys=True)),
            )
            self.db.execute(
                "INSERT INTO snapshot (id, data) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                (json.dumps(state, sort_keys=True),),
            )

    def snapshot(self) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute("SELECT data FROM snapshot WHERE id=1").fetchone()
            return json.loads(row[0]) if row else None

    def events(self) -> list[tuple[str, dict[str, Any]]]:
        with self.lock:
            return [(name, json.loads(data)) for name, data in self.db.execute(
                "SELECT name, data FROM events ORDER BY seq"
            )]

    def close(self) -> None:
        with self.lock:
            self.db.close()
