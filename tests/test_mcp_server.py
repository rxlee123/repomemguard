import io
import json
import os
import subprocess
import sys
import unittest

from tests.helpers import engine
from repomemguard.mcp_server import StdioMCPServer

SRC = os.path.join(os.path.dirname(__file__), "..", "src")


def call(srv, mid, method, params=None):
    return srv.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})


class MCPServerTests(unittest.TestCase):
    def setUp(self):
        self.srv = StdioMCPServer(engine())

    def test_initialize_negotiates_version(self):
        for version in ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"):
            result = call(self.srv, 1, "initialize", {"protocolVersion": version})["result"]
            self.assertEqual(result["protocolVersion"], version)
            self.assertIs(result["capabilities"]["tools"]["listChanged"], False)
            self.assertEqual(result["serverInfo"]["version"], "1.0.3")
        r = call(self.srv, 2, "initialize", {"protocolVersion": "1999-01-01"})
        self.assertEqual(r["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(r["result"]["serverInfo"]["name"], "repomemguard")

    def test_tools_list_has_five_tools(self):
        tools = call(self.srv, 1, "tools/list")["result"]["tools"]
        for tool in tools:
            query = tool["name"] != "memory_record"
            self.assertEqual(tool["annotations"], {
                "readOnlyHint": query, "idempotentHint": query,
                "destructiveHint": False, "openWorldHint": True})
            self.assertEqual(tool["inputSchema"]["type"], "object")
        names = {t["name"] for t in tools}
        self.assertEqual(names, {"memory_record", "memory_recall", "memory_check_deadends",
                                 "memory_handoff_brief", "memory_audit"})

    def test_notification_returns_none(self):
        self.assertIsNone(self.srv.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertTrue(self.srv.initialized)

    def test_unknown_method_and_tool(self):
        self.assertEqual(call(self.srv, 1, "foo/bar")["error"]["code"], -32601)
        r = call(self.srv, 2, "tools/call", {"name": "nope", "arguments": {}})
        self.assertEqual(r["error"]["code"], -32602)

    def test_invalid_request(self):
        self.assertEqual(self.srv.handle({"id": 1, "method": "ping"})["error"]["code"], -32600)

    def test_tool_error_is_reported_not_raised(self):
        r = call(self.srv, 1, "tools/call", {"name": "memory_record", "arguments": {"kind": "bogus", "title": "t"}})
        self.assertIs(r["result"]["isError"], True)
        self.assertIn("error", r["result"]["structuredContent"])
        audit = call(self.srv, 2, "tools/call", {"name": "memory_audit"})
        self.assertIs(audit["result"]["isError"], False)
        for response in (r, audit):
            result = response["result"]
            self.assertIsInstance(result["structuredContent"], dict)
            self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])

    def test_record_then_check_via_tools(self):
        call(self.srv, 1, "tools/call", {"name": "memory_record", "arguments": {
            "kind": "deadend", "title": "Increasing timeout does not fix flaky login test",
            "body": "tried increase timeout", "files": ["tests/test_login.py"]}})
        r = call(self.srv, 2, "tools/call", {"name": "memory_check_deadends", "arguments": {
            "proposal": "bump timeout on flaky login test", "files": ["tests/test_login.py"]}})
        self.assertEqual(r["result"]["structuredContent"]["verdict"], "BLOCK")
        self.assertEqual(json.loads(r["result"]["content"][0]["text"])["verdict"], "BLOCK")

    def test_serve_loop_parse_error_and_batch(self):
        inp = io.StringIO('not json\n[{"jsonrpc":"2.0","id":1,"method":"ping"},'
                          '{"jsonrpc":"2.0","method":"notifications/initialized"}]\n\n')
        out = io.StringIO()
        self.srv.serve(inp, out)
        lines = [json.loads(x) for x in out.getvalue().splitlines()]
        self.assertEqual(lines[0]["error"]["code"], -32700)
        self.assertEqual(lines[1], [{"jsonrpc": "2.0", "id": 1, "result": {}}])

    def test_stdio_subprocess_end_to_end(self):
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "memory_record", "arguments": {
                "kind": "fix", "title": "Use UTC", "body": "token=sk-proj-ABCDEFGHIJKLMNOPQRSTUV123"}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "memory_audit", "arguments": {}}},
        ]
        env = dict(os.environ, PYTHONPATH=os.path.abspath(SRC), PYTHONDONTWRITEBYTECODE="1")
        p = subprocess.run([sys.executable, "-m", "repomemguard", "--db", ":memory:", "serve"],
                           input="\n".join(json.dumps(m) for m in msgs) + "\n", capture_output=True,
                           text=True, env=env, timeout=30)
        out = [json.loads(x) for x in p.stdout.splitlines()]
        self.assertEqual([o["id"] for o in out], [1, 2, 3])
        self.assertNotIn("sk-proj-ABCDEFGHIJKLMNOPQRSTUV123", p.stdout)
        self.assertEqual(out[2]["result"]["structuredContent"]["redaction_events"][0]["kind"], "openai_key")


if __name__ == "__main__":
    unittest.main()
