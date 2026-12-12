"""RepoMemGuard engine: record, recall, check dead ends, write handoff briefs, and audit."""
from __future__ import annotations

import hashlib
import json
import time
from typing import Callable, Protocol

from .records import KINDS, MemoryRecord
from .redact import redact
from .scoring import Bm25, decayed_confidence, estimate_tokens, tokenize
from .store_local import LocalStore

DAY = 86400.0
BLOCK_AT = 0.60
WARN_AT = 0.35


class Backend(Protocol):
    name: str

    def add(self, rec: MemoryRecord) -> str: ...
    def search(self, query: str, limit: int = 50) -> list[MemoryRecord]: ...
    def all_records(self, kind: str | None = None) -> list[MemoryRecord]: ...
    def trace(self, event: dict) -> None: ...


def _doc_tokens(r: MemoryRecord) -> list[str]:
    return tokenize(" ".join([r.title, r.title, r.body, " ".join(r.tags), " ".join(r.files)]))


class RepoMemGuard:
    def __init__(self, backend: Backend | None = None, audit: LocalStore | None = None, *,
                 agent_id: str = "agent", session_id: str = "session",
                 clock: Callable[[], float] = time.time):
        self.audit_store = audit or (backend if isinstance(backend, LocalStore) else LocalStore())
        self.backend = backend or self.audit_store
        self.agent_id = agent_id
        self.session_id = session_id
        self.clock = clock

    # ---- helpers -------------------------------------------------------
    def _trace(self, tool: str, inp: dict, out: dict, started: float, reasoning: str = "") -> None:
        latency = (time.perf_counter() - started) * 1000.0
        self.audit_store.log_trace(ts=self.clock(), session_id=self.session_id, agent_id=self.agent_id,
                                   tool=tool, input=inp, output=out, latency_ms=round(latency, 3))
        if self.backend is not self.audit_store:
            in_text = json.dumps(inp, sort_keys=True)
            out_text = json.dumps(out, sort_keys=True)[:4000]
            seed = hashlib.sha256(f"{self.session_id}|{tool}|{in_text}".encode()).hexdigest()[:16]
            self.backend.trace({"session_id": self.session_id, "agent_id": self.agent_id, "tool": tool,
                                "input_text": f"{tool} {in_text}", "output_text": out_text,
                                "reasoning": reasoning or None, "seed": seed,
                                "tokens": estimate_tokens(out_text)})

    def _rank(self, query: str, candidates: list[MemoryRecord], *, kinds=None, files=None,
              limit: int = 5) -> list[dict]:
        cands = [c for c in candidates if not kinds or c.kind in kinds]
        if not cands:
            return []
        q = tokenize(query)
        index = Bm25([_doc_tokens(c) for c in cands])
        now = self.clock()
        fileset = set(files or [])
        scored = []
        for i, rec in enumerate(cands):
            lexical = index.score(q, i)
            coverage = index.weighted_coverage(q, i)
            age_days = (now - rec.created_at) / DAY if rec.created_at else 0.0
            eff = decayed_confidence(rec.confidence, rec.kind, age_days)
            file_boost = 0.5 * len(fileset & set(rec.files))
            score = (lexical + file_boost) * (0.5 + 0.5 * eff)
            if lexical <= 0 and not file_boost:
                continue
            scored.append({
                "id": rec.id, "kind": rec.kind, "title": rec.title, "body": rec.body,
                "tags": rec.tags, "files": rec.files, "score": round(score, 4),
                "coverage": round(coverage, 4), "confidence": rec.confidence,
                "effective_confidence": round(eff, 4), "age_days": round(age_days, 2),
                "provenance": {"agent_id": rec.agent_id, "session_id": rec.session_id},
                "related": rec.related,
            })
        scored.sort(key=lambda d: (-d["score"], d["id"]))
        return scored[:limit]

    # ---- tools ---------------------------------------------------------
    def record(self, kind: str, title: str, body: str = "", *, tags=None, files=None,
               confidence: float = 0.8, related=None) -> dict:
        t0 = time.perf_counter()
        red_title, red_body = redact(title), redact(body)
        tags_red = [redact(t).text for t in (tags or [])]
        rec = MemoryRecord(kind=kind, title=red_title.text, body=red_body.text, tags=tags_red,
                           files=list(files or []), agent_id=self.agent_id, session_id=self.session_id,
                           confidence=confidence, created_at=self.clock(), related=list(related or []))
        findings = [("title", f) for f in red_title.findings] + [("body", f) for f in red_body.findings]
        rec.redactions = [f.as_dict() | {"field": fld} for fld, f in findings]
        rec.validate()
        memory_id = self.backend.add(rec)
        for fld, f in findings:
            self.audit_store.log_redaction(ts=self.clock(), memory_id=memory_id, agent_id=self.agent_id,
                                           session_id=self.session_id, kind=f.kind,
                                           fingerprint=f.fingerprint, field=fld)
        out = {"id": memory_id, "kind": kind, "stored_title": rec.title, "redactions": rec.redactions,
               "backend": self.backend.name}
        self._trace("memory_record", {"kind": kind, "title": rec.title}, out, t0,
                    reasoning=f"{len(findings)} secret(s) redacted before persist" if findings else "")
        return out

    def recall(self, query: str, *, limit: int = 5, kinds=None, files=None) -> dict:
        t0 = time.perf_counter()
        safe_query = redact(query).text
        hits = self._rank(safe_query, self.backend.search(safe_query, limit=50), kinds=kinds, files=files,
                          limit=limit)
        latency = round((time.perf_counter() - t0) * 1000.0, 3)
        out = {"query": safe_query, "results": hits, "latency_ms": latency, "backend": self.backend.name}
        self._trace("memory_recall", {"query": safe_query, "kinds": kinds}, {"ids": [h["id"] for h in hits]}, t0)
        return out

    def check_deadends(self, proposal: str, *, files=None) -> dict:
        """Before an agent tries a fix, check whether a teammate's agent already proved it fails."""
        t0 = time.perf_counter()
        safe = redact(proposal).text
        pool = self.backend.search(safe, limit=50)
        deadends = self._rank(safe, pool, kinds=["deadend"], files=files, limit=5)
        matches = []
        q_tokens = set(tokenize(safe))
        idx = Bm25([_doc_tokens(r) for r in pool]) if pool else None
        for d in deadends:
            # Two-way match: how much of the proposal the dead end covers, and how much of the
            # dead end's *headline* (the failed action) the proposal repeats.
            t_tokens = set(tokenize(d["title"]))
            t_mass = sum(idx.idf_of(t) for t in t_tokens) or 1.0
            title_cov = sum(idx.idf_of(t) for t in t_tokens if t in q_tokens) / t_mass
            sim = 0.5 * d["coverage"] + 0.5 * title_cov
            sim += 0.15 if files and set(files) & set(d["files"]) else 0.0
            d["similarity"] = round(min(1.0, sim), 4)
            if d["similarity"] >= WARN_AT:
                matches.append(d)
        matches.sort(key=lambda d: (-d["similarity"], d["id"]))
        top = matches[0]["similarity"] if matches else 0.0
        verdict = "BLOCK" if top >= BLOCK_AT else "WARN" if top >= WARN_AT else "CLEAR"
        related_ids = {rid for m in matches for rid in m["related"]}
        fixes = [h for h in self._rank(safe, pool, kinds=["fix", "decision"], files=files, limit=3)]
        fixes += [{"id": r.id, "kind": r.kind, "title": r.title, "body": r.body}
                  for r in pool if r.id in related_ids and r.id not in {f["id"] for f in fixes}]
        latency = round((time.perf_counter() - t0) * 1000.0, 3)
        out = {"proposal": safe, "verdict": verdict, "top_similarity": round(top, 4), "matches": matches,
               "known_fixes": fixes, "latency_ms": latency, "backend": self.backend.name}
        self._trace("memory_check_deadends", {"proposal": safe},
                    {"verdict": verdict, "match_ids": [m["id"] for m in matches]}, t0,
                    reasoning=f"verdict {verdict} at similarity {top:.2f}")
        return out

    def handoff_brief(self, topic: str | None = None, *, limit: int = 8) -> dict:
        t0 = time.perf_counter()
        if topic:
            safe_topic = redact(topic).text
            ranked = self._rank(safe_topic, self.backend.search(safe_topic, limit=50), limit=limit * 3)
        else:
            now = self.clock()
            ranked = [{"id": r.id, "kind": r.kind, "title": r.title, "body": r.body, "files": r.files,
                       "provenance": {"agent_id": r.agent_id, "session_id": r.session_id},
                       "effective_confidence": round(decayed_confidence(
                           r.confidence, r.kind, (now - r.created_at) / DAY if r.created_at else 0), 4)}
                      for r in reversed(self.backend.all_records())]
        sections = [("standard", "Team standards (follow)"), ("decision", "Decisions / ADRs (follow)"),
                    ("deadend", "Dead ends (DO NOT RETRY)"), ("fix", "Verified fixes (reuse)"),
                    ("runbook", "Runbooks"), ("handoff", "Open handoffs")]
        lines = [f"# Handoff brief{(' - ' + topic) if topic else ''}", ""]
        count = 0
        for kind, heading in sections:
            items = [r for r in ranked if r["kind"] == kind][:limit]
            if not items:
                continue
            lines.append(f"## {heading}")
            for r in items:
                first = (r["body"].splitlines() or [""])[0]
                if len(first) > 140:
                    first = first[:137].rstrip() + "..."
                who = r["provenance"]["agent_id"]
                files = f" [{', '.join(r['files'])}]" if r.get("files") else ""
                lines.append(f"- **{r['title']}**{files}: {first} _(by {who}, conf {r['effective_confidence']:.2f})_")
                count += 1
            lines.append("")
        brief = "\n".join(lines).strip() + "\n"
        out = {"brief": brief, "items": count, "tokens": estimate_tokens(brief),
               "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3), "backend": self.backend.name}
        self._trace("memory_handoff_brief", {"topic": topic}, {"items": count, "tokens": out["tokens"]}, t0)
        return out

    def audit(self, *, stale_below: float = 0.3) -> dict:
        t0 = time.perf_counter()
        recs = self.backend.all_records()
        now = self.clock()
        by_kind = {k: 0 for k in KINDS}
        by_agent: dict[str, int] = {}
        stale = []
        for r in recs:
            by_kind[r.kind] = by_kind.get(r.kind, 0) + 1
            by_agent[r.agent_id] = by_agent.get(r.agent_id, 0) + 1
            eff = decayed_confidence(r.confidence, r.kind, (now - r.created_at) / DAY if r.created_at else 0)
            if eff < stale_below:
                stale.append({"id": r.id, "kind": r.kind, "title": r.title, "effective_confidence": round(eff, 4)})
        events = self.audit_store.redaction_events()
        fp_counts: dict[str, int] = {}
        for e in events:
            fp_counts[e["fingerprint"]] = fp_counts.get(e["fingerprint"], 0) + 1
        traces = self.audit_store.traces()
        out = {
            "memories": len(recs), "by_kind": by_kind, "by_agent": by_agent,
            "redaction_events": [{k: e[k] for k in ("memory_id", "agent_id", "session_id", "kind", "fingerprint", "field")}
                                 for e in events],
            "repeated_leaks": {fp: n for fp, n in fp_counts.items() if n > 1},
            "stale": stale, "trace_count": len(traces),
            "tools_used": sorted({t["tool"] for t in traces}), "backend": self.backend.name,
        }
        self._trace("memory_audit", {}, {"memories": len(recs), "redactions": len(events)}, t0)
        return out
