"""The engineering-memory record model and how it is encoded as a Meko memory."""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass, field

KINDS = ("decision", "deadend", "fix", "runbook", "handoff", "standard")

# Confidence half-life per kind, in days. Standards and ADRs age slowly. Handoffs go stale fast.
HALF_LIFE_DAYS = {
    "standard": 730.0,
    "decision": 365.0,
    "runbook": 365.0,
    "fix": 180.0,
    "deadend": 120.0,
    "handoff": 14.0,
}

TAG = "repomemguard"
_HEADER = re.compile(r"^\[" + TAG + r":(?P<kind>[a-z]+)\]\s*(?P<title>.*)$")


class RecordError(ValueError):
    pass


@dataclass
class MemoryRecord:
    kind: str
    title: str
    body: str
    tags: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    agent_id: str = "unknown-agent"
    session_id: str = "unknown-session"
    confidence: float = 0.8
    created_at: float = 0.0
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    related: list[str] = field(default_factory=list)
    redactions: list[dict] = field(default_factory=list)

    def validate(self) -> "MemoryRecord":
        if self.kind not in KINDS:
            raise RecordError(f"kind must be one of {KINDS}, got {self.kind!r}")
        if not self.title or not self.title.strip():
            raise RecordError("title must be non-empty")
        if not 0.0 <= float(self.confidence) <= 1.0:
            raise RecordError("confidence must be within [0, 1]")
        self.tags = sorted({t.strip().lower() for t in self.tags if t and t.strip()})
        self.files = sorted({f.strip() for f in self.files if f and f.strip()})
        return self

    # ---- Meko encoding -------------------------------------------------
    def to_meko_text(self) -> str:
        """Human-readable text that stays searchable in Meko's hybrid retrieval."""
        lines = [f"[{TAG}:{self.kind}] {self.title}", self.body.strip()]
        if self.tags:
            lines.append("Tags: " + ", ".join(self.tags))
        if self.files:
            lines.append("Files: " + ", ".join(self.files))
        return "\n".join(line for line in lines if line)

    def to_metadata(self) -> dict:
        return {
            "rmg_id": self.id,
            "rmg_kind": self.kind,
            "rmg_title": self.title,
            "rmg_tags": self.tags,
            "rmg_files": self.files,
            "rmg_session": self.session_id,
            "rmg_confidence": self.confidence,
            "rmg_created_at": self.created_at,
            "rmg_related": self.related,
            "rmg_agent": self.agent_id,
        }

    @classmethod
    def from_meko(cls, text: str, metadata: dict | None = None, *, agent_id: str | None = None,
                  memory_id: str | None = None) -> "MemoryRecord | None":
        """Rebuild a record from a Meko memory. Returns None for memories that are not ours."""
        md = metadata or {}
        lines = (text or "").splitlines()
        m = _HEADER.match(lines[0]) if lines else None
        kind = md.get("rmg_kind") or (m.group("kind") if m else None)
        if kind not in KINDS:
            return None
        title = md.get("rmg_title") or (m.group("title") if m else "")
        body_lines = [ln for ln in lines[1:] if not ln.startswith(("Tags: ", "Files: "))]
        tags = md.get("rmg_tags")
        files = md.get("rmg_files")
        for ln in lines[1:]:
            if tags is None and ln.startswith("Tags: "):
                tags = [t.strip() for t in ln[6:].split(",")]
            if files is None and ln.startswith("Files: "):
                files = [f.strip() for f in ln[7:].split(",")]
        return cls(
            kind=kind,
            title=title,
            body="\n".join(body_lines).strip(),
            tags=list(tags or []),
            files=list(files or []),
            agent_id=md.get("rmg_agent") or agent_id or "unknown-agent",
            session_id=md.get("rmg_session") or "unknown-session",
            confidence=float(md.get("rmg_confidence", 0.8)),
            created_at=float(md.get("rmg_created_at", 0.0)),
            id=md.get("rmg_id") or memory_id or uuid.uuid4().hex[:12],
            related=list(md.get("rmg_related") or []),
        )

    def as_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.as_dict(), sort_keys=True)
