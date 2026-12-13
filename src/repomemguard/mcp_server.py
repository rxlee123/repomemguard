"""MCP server over stdio (newline-delimited JSON-RPC 2.0). Exposes the five RepoMemGuard tools.

Register it in Claude Code, Cursor, or Codex next to Meko's own MCP endpoint. The agent then
gets dead-end checks and secret-safe recording, and everything it records lands in the
shared Meko datapack.
"""
from __future__ import annotations

import json
import sys
from typing import IO

from . import __version__
from .engine import RepoMemGuard
from .records import KINDS, RecordError

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

# Reads can leave operational traces without changing engineering memories.
_QUERY = {"readOnlyHint": True, "destructiveHint": False,
          "idempotentHint": True, "openWorldHint": True}


def _field(kind, description, example, **constraints):
    return {"type": kind, "description": description, "examples": [example], **constraints}


def _strings(description, item_description, example, **constraints):
    return _field("array", description, [example],
                  items=_field("string", item_description, example, **constraints))


def _tool(name, description, properties, required=None):
    example = {key: field["examples"][0] for key, field in properties.items()}
    schema = {"type": "object", "properties": properties, "examples": [example]}
    if required:
        schema["required"] = required
    annotations = _QUERY.copy()
    if name == "memory_record":
        annotations.update(readOnlyHint=False, idempotentHint=False)
    return {"name": name, "description": description, "annotations": annotations,
            "inputSchema": schema}


TOOLS = [
    _tool(
        "memory_record",
        "Persist a new engineering memory in the configured local store or shared Meko datapack. "
        "For example, save a failed cache change as a deadend with supporting evidence. "
        "Repeated calls can create duplicates. Omit sensitive data even with automatic redaction. "
        "Returns id, kind, stored_title and redactions. Use memory_recall to search first.",
        {
            "kind": _field("string", "Category used for filtering and confidence decay.", "deadend", enum=list(KINDS)),
            "title": _field("string", "Short, searchable summary of the outcome.", "Disabling cache increased latency"),
            "body": _field("string", "Context, evidence and follow-up steps.", "Median latency doubled in staging."),
            "tags": _strings("Searchable labels for this memory.", "One topic or component.", "cache"),
            "files": _strings("Files affected by this finding.", "One repository path.", "src/cache.py"),
            "confidence": _field("number", "Initial confidence from 0 to 1 before age decay. Defaults to 0.8.",
                                 0.9, minimum=0, maximum=1),
            "related": _strings("Links to other memories, such as a verified fix.", "One related memory ID.", "fix-42"),
        },
        ["kind", "title"],
    ),
    _tool(
        "memory_recall",
        "Search existing memories without adding a record. For example, look up cache latency "
        "and restrict results to dead ends. Returns ranked results with provenance, scores and "
        "effective confidence. Use memory_check_deadends for a verdict on a specific proposal.",
        {
            "query": _field("string", "Keywords or a question describing the context to retrieve.", "cache latency"),
            "limit": _field("integer", "Maximum results from 1 to 50. Defaults to 5.", 5, minimum=1, maximum=50),
            "kinds": _strings("Restrict results to these categories. Omit for all kinds.",
                              "One stored memory category.", "deadend", enum=list(KINDS)),
            "files": _strings("Boost records sharing these paths without excluding others.",
                              "Exact path used when recording a memory.", "src/cache.py"),
        },
        ["query"],
    ),
    _tool(
        "memory_check_deadends",
        "Before trying a change, compare it with recorded failures. For example, check whether "
        "disabling the cache failed before. Returns an advisory BLOCK, WARN or CLEAR verdict, "
        "top_similarity, matches and known_fixes. CLEAR cannot guarantee success. This check "
        "neither runs the change nor records a new failure.",
        {
            "proposal": _field("string", "Concrete approach to compare with past dead ends.", "Disable cache to reduce latency"),
            "files": _strings("Overlapping files increase similarity to previous failures.",
                              "One repository path the proposal would change.", "src/cache.py"),
        },
        ["proposal"],
    ),
    _tool(
        "memory_handoff_brief",
        "Prepare a Markdown summary for a new session. Pass a topic such as cache latency to "
        "focus the brief, or omit it for a general handoff. Returns brief, items and an estimated "
        "tokens count. To persist a handoff, call memory_record with kind handoff separately.",
        {
            "topic": _field("string", "Search phrase for selecting relevant memories.", "cache latency"),
            "limit": _field("integer", "Maximum items per section from 1 to 50. Defaults to 8.", 3, minimum=1, maximum=50),
        },
    ),
    _tool(
        "memory_audit",
        "Call with {} to inspect memory hygiene across the store. Returns memories, by_kind "
        "and by_agent counts, stale entries, redaction_events with fingerprints, repeated_leaks "
        "and trace_count. It does not delete stale records. Use memory_recall for topic searches.",
        {},
    ),
]


class StdioMCPServer:
    def __init__(self, engine: RepoMemGuard):
        self.engine = engine
        self.initialized = False

    def _call(self, name: str, args: dict) -> dict:
        e = self.engine
        if name == "memory_record":
            return e.record(args["kind"], args["title"], args.get("body", ""), tags=args.get("tags"),
                            files=args.get("files"), confidence=float(args.get("confidence", 0.8)),
                            related=args.get("related"))
        if name == "memory_recall":
            return e.recall(args["query"], limit=int(args.get("limit", 5)), kinds=args.get("kinds"),
                            files=args.get("files"))
        if name == "memory_check_deadends":
            return e.check_deadends(args["proposal"], files=args.get("files"))
        if name == "memory_handoff_brief":
            return e.handoff_brief(args.get("topic"), limit=int(args.get("limit", 8)))
        if name == "memory_audit":
            return e.audit()
        raise KeyError(name)

    def handle(self, msg) -> dict | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
            return _err(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")
        mid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
        is_notification = "id" not in msg
        if method == "notifications/initialized":
            self.initialized = True
            return None
        if is_notification:
            return None
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
            return _ok(mid, {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                             "serverInfo": {"name": "repomemguard", "version": __version__},
                             "instructions": "Call memory_check_deadends before attempting any fix; "
                                             "call memory_handoff_brief at session start."})
        if method == "ping":
            return _ok(mid, {})
        if method == "tools/list":
            return _ok(mid, {"tools": TOOLS})
        if method == "tools/call":
            name = params.get("name")
            if name not in {t["name"] for t in TOOLS}:
                return _err(mid, -32602, f"Unknown tool: {name}")
            try:
                args = params.get("arguments", {})
                if not isinstance(args, dict):
                    raise TypeError("arguments must be an object")
                result = self._call(name, args)
                failed = False
            except (KeyError, TypeError, ValueError, RecordError) as exc:
                result = {"error": f"{type(exc).__name__}: {exc}"}
                failed = True
            return _ok(mid, {"content": [{"type": "text", "text": json.dumps(result, sort_keys=True)}],
                             "structuredContent": result, "isError": failed})
        return _err(mid, -32601, f"Method not found: {method}")

    def serve(self, stdin: IO[str] = sys.stdin, stdout: IO[str] = sys.stdout) -> None:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                resp = _err(None, -32700, "Parse error")
            else:
                if isinstance(msg, list):
                    resps = [r for r in (self.handle(m) for m in msg) if r is not None]
                    resp = resps or None
                else:
                    resp = self.handle(msg)
            if resp is not None:
                stdout.write(json.dumps(resp) + "\n")
                stdout.flush()


def _ok(mid, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _err(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}
