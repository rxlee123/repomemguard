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

_STR_LIST = {"type": "array", "items": {"type": "string"}}

# Queries leave operational traces but do not mutate engineering memories.
# All tools can access a remote Meko datapack.
_QUERY = {"readOnlyHint": True, "destructiveHint": False,
          "idempotentHint": True, "openWorldHint": True}

TOOLS = [
    {
        "name": "memory_record",
        "annotations": {**_QUERY, "readOnlyHint": False, "idempotentHint": False},
        "description": "Persist an engineering memory (decision/ADR, dead end, fix, runbook, handoff, standard) "
                       "to the shared datapack. Secrets and PII are redacted before anything is stored.",
        "inputSchema": {"type": "object", "required": ["kind", "title"], "properties": {
            "kind": {"type": "string", "enum": list(KINDS)}, "title": {"type": "string"},
            "body": {"type": "string"}, "tags": _STR_LIST, "files": _STR_LIST,
            "confidence": {"type": "number", "minimum": 0, "maximum": 1}, "related": _STR_LIST}},
    },
    {
        "name": "memory_recall",
        "annotations": _QUERY,
        "description": "Ranked recall of prior engineering memory, with provenance and confidence decay.",
        "inputSchema": {"type": "object", "required": ["query"], "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            "kinds": {"type": "array", "items": {"type": "string", "enum": list(KINDS)}}, "files": _STR_LIST}},
    },
    {
        "name": "memory_check_deadends",
        "annotations": _QUERY,
        "description": "Call BEFORE trying a fix. Returns BLOCK/WARN/CLEAR if any agent already proved "
                       "this approach fails, plus the known working fix.",
        "inputSchema": {"type": "object", "required": ["proposal"], "properties": {
            "proposal": {"type": "string"}, "files": _STR_LIST}},
    },
    {
        "name": "memory_handoff_brief",
        "annotations": _QUERY,
        "description": "Compact markdown brief of standards, decisions, dead ends, and fixes for a new session.",
        "inputSchema": {"type": "object", "properties": {
            "topic": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 50}}},
    },
    {
        "name": "memory_audit",
        "annotations": _QUERY,
        "description": "Audit memory hygiene: counts by kind and agent, redaction events (fingerprints only), "
                       "stale memories, and the trace count.",
        "inputSchema": {"type": "object", "properties": {}},
    },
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
