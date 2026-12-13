"""Integration tests against an in-process fake of Meko's MCP Streamable HTTP endpoint."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.helpers import counter_clock
from repomemguard.engine import RepoMemGuard
from repomemguard.meko_client import MekoBackend, MekoError, MekoMCPClient, _parse_sse
from repomemguard.store_local import LocalStore

KEY = "mko_tkn_testkey123456"


class FakeMeko:
    def __init__(self, sse=False):
        self.sse = sse
        self.search_response = None
        self.memories, self.calls, self.headers = [], [], []
        self.require_conversation = False
        self.nested_result = False
        self.conversations, self.messages = {}, []

    def tool(self, name, a):
        self.calls.append((name, a))
        if name == "memory_add":
            mid = f"mem-{len(self.memories) + 1}"
            self.memories.append({"id": mid, "memory": a["text"], "metadata": a.get("metadata"),
                                  "agent_id": a.get("agent_id")})
            return {"results": [{"id": mid, "event": "ADD"}]}
        if name == "memory_search":
            if self.search_response is not None:
                return self.search_response
            q = set(a["query"].lower().split())
            hits = [m for m in self.memories if q & set(m["memory"].lower().split())]
            return {"results": [dict(m, score=0.5) for m in hits][: a.get("limit", 10)]}
        if name == "memory_get_all":
            page, size = a.get("page", 1), a.get("page_size", 20)
            total_pages = max(1, -(-len(self.memories) // size))
            return {"results": self.memories[(page - 1) * size: page * size], "total_pages": total_pages}
        if name == "conversation_create":
            cid = self.conversations.setdefault(a["session_id"], f"conv-{len(self.conversations) + 1}")
            return {"id": cid}
        if name == "conversation_add_message":
            self.messages.append(a)
            return {"id": f"msg-{len(self.messages)}"}
        if name == "track_token_usage":
            return {"ok": True}
        return {"error": "unknown tool"}


def make_server(fake):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            fake.headers.append(dict(self.headers))
            if self.headers.get("Authorization") != f"Bearer {KEY}" or not self.headers.get("User-Agent"):
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b'{"error":"invalid_token"}')
                return
            msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "id" not in msg:
                self.send_response(202)
                self.end_headers()
                return
            if msg["method"] == "initialize":
                result = {"protocolVersion": "2025-06-18", "serverInfo": {"name": "fake-meko"}, "capabilities": {}}
            elif msg["method"] == "tools/call":
                name, arguments = msg["params"]["name"], msg["params"]["arguments"]
                if fake.require_conversation and name in {"memory_add", "memory_search", "memory_get_all"} and not arguments.get("conversation_id"):
                    payload = {"error": "conversation_id required"}
                else:
                    payload = fake.tool(name, arguments)
                structured = {"result": json.dumps(payload)} if fake.nested_result else payload
                result = {"structuredContent": structured,
                          "content": [{"type": "text", "text": json.dumps(payload)}],
                          "isError": "error" in payload}
            elif msg["method"] == "tools/list":
                result = {"tools": [
                    {"name": "memory_add", "inputSchema": {"properties": {
                        "text": {}, "content": {}, "agent_id": {}, "run_id": {}, "metadata": {},
                        "datapack_id": {}, "workspace": {}, "memory_type": {}, "confidence": {}, "conversation_id": {},
                    }}},
                    {"name": "memory_search", "inputSchema": {"properties": {
                        "query": {}, "limit": {}, "datapack_id": {}, "workspace": {}, "agent_id": {}, "conversation_id": {},
                    }}},
                    {"name": "memory_get_all", "inputSchema": {"properties": {"page": {}, "page_size": {}, "datapack_id": {}, "agent_id": {}, "conversation_id": {}}}},
                    {"name": "conversation_create", "inputSchema": {"properties": {
                        "agent_id": {}, "session_id": {}, "datapack_id": {}, "title": {},
                    }}},
                    {"name": "conversation_add_message", "inputSchema": {"properties": {
                        "conversation_id": {}, "agent_id": {}, "datapack_id": {}, "input": {}, "output": {},
                        "reasoning": {}, "plan": {}, "seed": {},
                    }}},
                ]}
            else:
                result = {"tools": []}
            body = json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result})
            self.send_response(200)
            self.send_header("Mcp-Session-Id", "sess-1")
            if fake.sse:
                self.send_header("Content-Type", "text/event-stream")
                data = f"event: message\ndata: {body}\n\n".encode()
            else:
                self.send_header("Content-Type", "application/json")
                data = body.encode()
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/mcp"


class MekoBackendTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMeko()
        self.srv, self.url = make_server(self.fake)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def eng(self, agent="claude-code", session="s1"):
        backend = MekoBackend(MekoMCPClient(self.url, KEY), datapack_id="dp-1")
        return RepoMemGuard(backend, LocalStore(), agent_id=agent, session_id=session, clock=counter_clock())

    def test_missing_key_rejected(self):
        with self.assertRaises(MekoError):
            MekoMCPClient(self.url, None)

    def test_repr_masks_key(self):
        self.assertNotIn(KEY, repr(MekoMCPClient(self.url, KEY)))

    def test_bad_key_surfaces_401(self):
        with self.assertRaises(MekoError) as cm:
            MekoMCPClient(self.url, "mko_tkn_wrong000000").initialize()
        self.assertIn("401", str(cm.exception))

    def test_session_header_and_user_agent(self):
        c = MekoMCPClient(self.url, KEY)
        c.initialize()
        c.call_tool("memory_search", {"query": "x"})
        self.assertEqual(c.session_id, "sess-1")
        self.assertEqual(self.fake.headers[-1].get("Mcp-Session-Id"), "sess-1")
        self.assertTrue(self.fake.headers[-1].get("User-Agent").startswith("repomemguard"))

    def test_record_uses_memory_add_with_metadata_and_redaction(self):
        out = self.eng().record("fix", "Use UTC", "key sk-proj-ABCDEFGHIJKLMNOPQRSTUV123", files=["a.py"])
        name, args = [c for c in self.fake.calls if c[0] == "memory_add"][0]
        self.assertEqual(out["id"], "mem-1")
        self.assertEqual(args["datapack_id"], "dp-1")
        self.assertEqual(args["metadata"]["rmg_kind"], "fix")
        self.assertNotIn("sk-proj-ABCDEFGHIJKLMNOPQRSTUV123", json.dumps(self.fake.calls))

    def test_traces_mirrored_to_meko_conversation(self):
        e = self.eng()
        e.record("decision", "ADR-1 UTC", "b")
        e.recall("UTC")
        names = [c[0] for c in self.fake.calls]
        self.assertEqual(names.count("conversation_create"), 1)
        self.assertEqual(names.count("conversation_add_message"), 2)
        # Local OSS Meko omits token-usage tracking; the trace still persists.
        self.assertNotIn("track_token_usage", names)
        self.assertEqual(len({m["seed"] for m in self.fake.messages}), 2)

    def test_nested_string_result_and_conversation_required(self):
        self.fake.require_conversation = True
        self.fake.nested_result = True
        e = self.eng()
        e.record("fix", "conversation wrapper works", "b")
        self.assertTrue(e.recall("conversation wrapper")["results"])
        self.assertGreaterEqual(e.audit()["memories"], 1)
        self.assertTrue(self.fake.conversations)
        memory_calls = [a for name, a in self.fake.calls if name in {"memory_add", "memory_search", "memory_get_all"}]
        self.assertTrue(all(a.get("conversation_id") for a in memory_calls))

    def test_search_error_shaped_detail_is_not_treated_as_no_results(self):
        for detail in ({"error": "datapack unavailable"}, {"code": "quota_exceeded"},
                       {"message": "search failed"}):
            with self.subTest(detail=detail):
                self.fake.search_response = {"detail": detail}
                with self.assertRaises(MekoError):
                    self.eng().recall("anything")

    def test_search_empty_results_is_a_successful_empty_search(self):
        self.fake.search_response = {"results": []}
        out = self.eng().recall("anything")
        self.assertEqual(out["results"], [])

    def test_cross_agent_deadend_block_via_meko(self):
        self.eng("claude-code", "s1").record("deadend", "increase timeout does not fix flaky checkout test",
                                             "tried increase timeout", files=["t.py"])
        out = self.eng("cursor", "s2").check_deadends("increase timeout flaky checkout test", files=["t.py"])
        self.assertEqual(out["verdict"], "BLOCK")
        self.assertEqual(out["matches"][0]["provenance"]["agent_id"], "claude-code")

    def test_audit_pages_memory_get_all(self):
        e = self.eng()
        for i in range(3):
            e.record("runbook", f"runbook {i}", "x")
        self.assertEqual(e.audit()["memories"], 3)

    def test_sse_transport(self):
        self.fake.sse = True
        self.assertEqual(self.eng().record("fix", "sse works", "b")["id"], "mem-1")

    def test_parse_sse_picks_matching_id(self):
        body = 'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\ndata: {"jsonrpc":"2.0","id":7,"result":{}}\n\n'
        self.assertEqual(_parse_sse(body, 7)["id"], 7)
        self.assertIsNone(_parse_sse(body, 8))

    def test_unreachable_server(self):
        with self.assertRaises(MekoError):
            MekoMCPClient("http://127.0.0.1:9/mcp", KEY, timeout=2).initialize()

    def test_from_env_defaults_to_cloud_url(self):
        c = MekoMCPClient.from_env({"MEKO_API_KEY": KEY})
        self.assertEqual(c.url, "https://mcp.mekodata.ai/mcp")


if __name__ == "__main__":
    unittest.main()
