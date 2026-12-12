"""Zero-dependency SQLite backend and audit log (stdlib ``sqlite3``).

Every installation keeps one of these. It holds:
  * memories, when running fully offline (the ``local`` backend);
  * the redaction audit log and tool-call traces (always, including with Meko, so
    an auditor can see which tool calls hit the remote datapack).
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid

from .records import MemoryRecord

_SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
  tags TEXT NOT NULL, files TEXT NOT NULL, agent_id TEXT NOT NULL, session_id TEXT NOT NULL,
  confidence REAL NOT NULL, created_at REAL NOT NULL, related TEXT NOT NULL, redactions TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mem_kind ON memories(kind);
CREATE TABLE IF NOT EXISTS traces (
  id TEXT PRIMARY KEY, ts REAL NOT NULL, session_id TEXT NOT NULL, agent_id TEXT NOT NULL,
  tool TEXT NOT NULL, input TEXT NOT NULL, output TEXT NOT NULL, latency_ms REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS redactions (
  id TEXT PRIMARY KEY, ts REAL NOT NULL, memory_id TEXT, agent_id TEXT NOT NULL,
  session_id TEXT NOT NULL, kind TEXT NOT NULL, fingerprint TEXT NOT NULL, field TEXT NOT NULL
);
"""


class LocalStore:
    name = "local"

    def __init__(self, path: str = ":memory:"):
        self.path = path
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---- memory backend API --------------------------------------------
    def add(self, rec: MemoryRecord) -> str:
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO memories VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (rec.id, rec.kind, rec.title, rec.body, json.dumps(rec.tags), json.dumps(rec.files),
                 rec.agent_id, rec.session_id, rec.confidence, rec.created_at,
                 json.dumps(rec.related), json.dumps(rec.redactions)),
            )
            self.conn.commit()
        return rec.id

    @staticmethod
    def _row(r: sqlite3.Row) -> MemoryRecord:
        return MemoryRecord(
            kind=r["kind"], title=r["title"], body=r["body"], tags=json.loads(r["tags"]),
            files=json.loads(r["files"]), agent_id=r["agent_id"], session_id=r["session_id"],
            confidence=r["confidence"], created_at=r["created_at"], id=r["id"],
            related=json.loads(r["related"]), redactions=json.loads(r["redactions"]),
        )

    def get(self, memory_id: str) -> MemoryRecord | None:
        r = self.conn.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
        return self._row(r) if r else None

    def all_records(self, kind: str | None = None) -> list[MemoryRecord]:
        if kind:
            rows = self.conn.execute("SELECT * FROM memories WHERE kind=? ORDER BY created_at", (kind,))
        else:
            rows = self.conn.execute("SELECT * FROM memories ORDER BY created_at")
        return [self._row(r) for r in rows.fetchall()]

    def search(self, query: str, limit: int = 50) -> list[MemoryRecord]:
        # The engine re-ranks with BM25 and decay. Offline, the whole corpus is the candidate set.
        return self.all_records()

    def trace(self, event: dict) -> None:  # traces go to log_trace below
        return None

    # ---- audit log -----------------------------------------------------
    def log_trace(self, *, ts: float, session_id: str, agent_id: str, tool: str, input: dict,
                  output: dict, latency_ms: float) -> str:
        tid = uuid.uuid4().hex[:12]
        with self._lock:
            self.conn.execute(
                "INSERT INTO traces VALUES (?,?,?,?,?,?,?,?)",
                (tid, ts, session_id, agent_id, tool, json.dumps(input, sort_keys=True),
                 json.dumps(output, sort_keys=True), latency_ms),
            )
            self.conn.commit()
        return tid

    def traces(self, session_id: str | None = None) -> list[dict]:
        if session_id:
            rows = self.conn.execute("SELECT * FROM traces WHERE session_id=? ORDER BY ts, rowid", (session_id,))
        else:
            rows = self.conn.execute("SELECT * FROM traces ORDER BY ts, rowid")
        return [dict(r) | {"input": json.loads(r["input"]), "output": json.loads(r["output"])} for r in rows]

    def log_redaction(self, *, ts: float, memory_id: str | None, agent_id: str, session_id: str,
                      kind: str, fingerprint: str, field: str) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO redactions VALUES (?,?,?,?,?,?,?,?)",
                (uuid.uuid4().hex[:12], ts, memory_id, agent_id, session_id, kind, fingerprint, field),
            )
            self.conn.commit()

    def redaction_events(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM redactions ORDER BY ts, rowid")]
