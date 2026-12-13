"""A stdlib MCP client for Meko over Streamable HTTP, plus a Meko memory backend.

Endpoints and auth follow https://docs.mekodata.ai/reference/mcp-server/:
  * Cloud MCP URL: ``https://mcp.mekodata.ai/mcp``; open-source local: ``http://127.0.0.1:7778/mcp``
  * ``Authorization: Bearer mko_tkn_...`` and a ``User-Agent`` header are both required.
Tools used: memory_add, memory_search, memory_get_all, conversation_create,
conversation_add_message, track_token_usage.
"""
from __future__ import annotations

import itertools
import json
import os
import urllib.error
import urllib.request

from .records import MemoryRecord, TAG

DEFAULT_MCP_URL = "https://mcp.mekodata.ai/mcp"
LOCAL_MCP_URL = "http://127.0.0.1:7778/mcp"
PROTOCOL_VERSION = "2025-06-18"
USER_AGENT = "repomemguard/0.1 (+mcp)"


class MekoError(RuntimeError):
    pass


def _parse_sse(body: str, want_id) -> dict | None:
    """Return the JSON-RPC message with id == want_id from an SSE stream."""
    data_lines: list[str] = []
    found = None
    for line in body.splitlines() + [""]:
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        elif line == "" and data_lines:
            try:
                msg = json.loads("\n".join(data_lines))
            except json.JSONDecodeError:
                msg = None
            data_lines = []
            if isinstance(msg, dict) and msg.get("id") == want_id:
                found = msg
    return found


class MekoMCPClient:
    def __init__(self, url: str = DEFAULT_MCP_URL, api_key: str | None = None, *,
                 timeout: float = 20.0, user_agent: str = USER_AGENT):
        if not api_key:
            raise MekoError("Meko API key missing: set MEKO_API_KEY (Settings > API Keys in the Meko portal)")
        self.url = url
        self._api_key = api_key
        self.timeout = timeout
        self.user_agent = user_agent
        self.session_id: str | None = None
        self.protocol_version: str | None = None
        self._ids = itertools.count(1)
        self.server_info: dict = {}

    def __repr__(self) -> str:  # never leak the key
        return f"MekoMCPClient(url={self.url!r}, api_key='mko_***')"

    @classmethod
    def from_env(cls, env: dict | None = None) -> "MekoMCPClient":
        env = os.environ if env is None else env
        return cls(env.get("MEKO_MCP_URL", DEFAULT_MCP_URL), env.get("MEKO_API_KEY"))

    # ---- transport -----------------------------------------------------
    def _headers(self) -> dict:
        h = {
            "Authorization": f"Bearer {self._api_key}",
            "User-Agent": self.user_agent,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        if self.protocol_version:
            h["MCP-Protocol-Version"] = self.protocol_version
        return h

    def _post(self, payload: dict) -> dict | None:
        req = urllib.request.Request(self.url, data=json.dumps(payload).encode(), headers=self._headers(),
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                sid = resp.headers.get("Mcp-Session-Id")
                if sid:
                    self.session_id = sid
                raw = resp.read().decode("utf-8", "replace")
                ctype = resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            raise MekoError(f"HTTP {e.code} from Meko MCP: {detail}") from None
        except urllib.error.URLError as e:
            raise MekoError(f"cannot reach Meko MCP at {self.url}: {e.reason}") from None
        if "id" not in payload:
            return None  # notification
        if "text/event-stream" in ctype:
            msg = _parse_sse(raw, payload["id"])
        else:
            msg = json.loads(raw) if raw.strip() else None
        if msg is None:
            raise MekoError("empty MCP response")
        if "error" in msg:
            raise MekoError(f"MCP error {msg['error'].get('code')}: {msg['error'].get('message')}")
        return msg.get("result", {})

    def request(self, method: str, params: dict | None = None) -> dict:
        return self._post({"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": params or {}})

    def initialize(self) -> dict:
        res = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "repomemguard", "version": "0.1.0"},
        })
        self.protocol_version = res.get("protocolVersion", PROTOCOL_VERSION)
        self.server_info = res.get("serverInfo", {})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return res

    def _ensure(self) -> None:
        if self.protocol_version is None:
            self.initialize()

    def list_tools(self) -> list[dict]:
        self._ensure()
        return self.request("tools/list").get("tools", [])

    def tool_names(self) -> set[str]:
        return {tool.get("name", "") for tool in self.list_tools()}

    def call_tool(self, name: str, arguments: dict):
        self._ensure()
        args = {k: v for k, v in arguments.items() if v is not None}
        # Tool contracts differ between Meko Cloud and local OSS. Restrict payloads
        # to properties advertised by this server, avoiding invalid-argument failures.
        tools = self.list_tools()
        spec = next((t for t in tools if t.get("name") == name), None)
        if spec is not None:
            properties = spec.get("inputSchema", {}).get("properties")
            if isinstance(properties, dict):
                args = {k: v for k, v in args.items() if k in properties}
        res = self.request("tools/call", {"name": name, "arguments": args})
        payload = res.get("structuredContent")
        # MCP implementations vary: structuredContent may wrap the actual tool
        # result under `result`, encoded either as an object or JSON string.
        if payload is None:
            texts = [c.get("text", "") for c in res.get("content", []) if c.get("type") == "text"]
            joined = "\n".join(texts)
            try:
                payload = json.loads(joined) if joined else {}
            except json.JSONDecodeError:
                payload = {"text": joined}
        for _ in range(3):
            if not isinstance(payload, dict) or "result" not in payload:
                break
            payload = payload["result"]
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except json.JSONDecodeError:
                    payload = {"text": payload}
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = {"text": payload}
        error_detail = (isinstance(payload, dict) and isinstance(payload.get("detail"), dict)
                        and any(key in payload["detail"] for key in ("error", "code", "message")))
        if res.get("isError") or (isinstance(payload, dict) and (payload.get("error") or error_detail)):
            raise MekoError(f"{name} failed: {json.dumps(payload)[:300]}")
        return payload


def _results(payload) -> list[dict]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("results", "memories", "items", "data"):
            v = payload.get(key)
            if isinstance(v, list):
                return v
            if isinstance(v, dict):
                return _results(v)
    return []


def _first_id(payload) -> str | None:
    if isinstance(payload, dict):
        for key in ("id", "memory_id", "conversation_id"):
            if isinstance(payload.get(key), str):
                return payload[key]
        for item in _results(payload):
            got = _first_id(item)
            if got:
                return got
    return None


class MekoBackend:
    """Stores RepoMemGuard records as Meko memories in one datapack, shared by every connected agent."""

    name = "meko"

    def __init__(self, client: MekoMCPClient, datapack_id: str | None = None):
        self.client = client
        self.datapack_id = datapack_id
        self._conversations: dict[str, str] = {}

    def _conversation(self, session: str = "repomemguard", agent_id: str = "repomemguard") -> str:
        conv = self._conversations.get(session)
        if session in {"repomemguard-search", "repomemguard-audit"} and self._conversations:
            return next(reversed(self._conversations.values()))
        if conv is None:
            payload = self.client.call_tool("conversation_create", {
                "agent_id": agent_id, "session_id": session, "datapack_id": self.datapack_id,
                "title": f"{TAG} session {session}",
            })
            conv = _first_id(payload) or session
            self._conversations[session] = conv
        return conv

    def add(self, rec: MemoryRecord) -> str:
        tool = "memory_add"
        args = {
            "content": rec.to_meko_text(), "workspace": self.datapack_id,
            "metadata": rec.to_metadata(), "memory_type": rec.kind,
            "confidence": rec.confidence, "agent_id": rec.agent_id,
            "run_id": rec.session_id, "datapack_id": self.datapack_id,
            "text": rec.to_meko_text(), "conversation_id": self._conversation(rec.session_id or "repomemguard", rec.agent_id),
        }
        # Local OSS Meko identifies its shared space as a workspace; Cloud versions
        # use datapack_id. call_tool filters arguments to the live schema when known.
        payload = self.client.call_tool(tool, args)
        return _first_id(payload) or rec.id

    def _to_records(self, items: list[dict]) -> list[MemoryRecord]:
        out = []
        for it in items:
            text = it.get("memory") or it.get("text") or it.get("content") or it.get("data") or ""
            rec = MemoryRecord.from_meko(text, it.get("metadata") or {}, agent_id=it.get("agent_id"),
                                         memory_id=it.get("id"))
            if rec is not None:
                out.append(rec)
        return out

    def search(self, query: str, limit: int = 50) -> list[MemoryRecord]:
        payload = self.client.call_tool("memory_search", {
            "query": query, "limit": limit, "workspace": self.datapack_id,
            "datapack_id": self.datapack_id, "agent_id": "repomemguard",
            "conversation_id": self._conversation("repomemguard-search", "repomemguard"),
        })
        return self._to_records(_results(payload))

    def all_records(self, kind: str | None = None) -> list[MemoryRecord]:
        recs: list[MemoryRecord] = []
        page = 1
        while True:
            payload = self.client.call_tool("memory_get_all", {
                "datapack_id": self.datapack_id, "page": page, "page_size": 100, "agent_id": "repomemguard",
                "conversation_id": self._conversation("repomemguard-audit", "repomemguard"),
            })
            recs.extend(self._to_records(_results(payload)))
            total_pages = payload.get("total_pages", 1) if isinstance(payload, dict) else 1
            if page >= int(total_pages or 1):
                break
            page += 1
        recs = [r for r in recs if kind is None or r.kind == kind]
        return sorted(recs, key=lambda r: r.created_at)

    def get(self, memory_id: str) -> MemoryRecord | None:
        for r in self.all_records():
            if r.id == memory_id:
                return r
        return None

    def trace(self, event: dict) -> None:
        """Mirror a tool call into a Meko conversation so it appears in the portal's decision traces."""
        session = event["session_id"]
        conv = self._conversation(session, event["agent_id"])
        self.client.call_tool("conversation_add_message", {
            "conversation_id": conv, "agent_id": event["agent_id"], "datapack_id": self.datapack_id,
            "input": event["input_text"], "output": event["output_text"],
            "reasoning": event.get("reasoning"), "plan": event.get("plan"), "seed": event.get("seed"),
        })
        if event.get("tokens") and "track_token_usage" in self.client.tool_names():
            self.client.call_tool("track_token_usage", {
                "conversation_id": conv, "name": event["tool"], "input_tokens": event["tokens"],
                "output_tokens": 0, "total_tokens": event["tokens"], "model": "repomemguard-context",
                "datapack_id": self.datapack_id,
            })
