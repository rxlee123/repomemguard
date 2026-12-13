import gc
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout

from tests.helpers import *  # noqa: F401,F403
from repomemguard.cli import main
from repomemguard.demo import run_demo


class DemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Finalize SQLite connections left by earlier CLI tests before timing the demo.
        gc.collect()
        with tempfile.TemporaryDirectory() as d:
            cls.report = run_demo(os.path.join(d, "demo.db"), quiet=True)

    def test_session2_blocks_both_deadends_and_clears_new_work(self):
        self.assertEqual(self.report["verdicts"], ["BLOCK", "BLOCK", "CLEAR"])
        self.assertEqual(self.report["blocked_prior_by"], "claude-code")

    def test_session2_recalls_fix_under_10ms(self):
        self.assertIn("timezone-aware UTC", self.report["recall_top_title"])
        self.assertLess(self.report["recall_latency_ms"], 10.0)
        self.assertLess(self.report["check_latency_ms"], 10.0)

    def test_no_secret_reaches_store(self):
        self.assertFalse(self.report["secrets_in_store"])
        self.assertEqual(self.report["redaction_kinds"], ["aws_access_key", "email", "openai_key"])

    def test_brief_smaller_than_transcript(self):
        self.assertGreater(self.report["token_reduction_pct"], 50.0)
        self.assertEqual(self.report["audit"]["by_agent"], {"claude-code": 5, "cursor": 1})

    def test_demo_is_deterministic(self):
        with tempfile.TemporaryDirectory() as d:
            again = run_demo(os.path.join(d, "demo.db"), quiet=True)
        for k in ("verdicts", "similarities", "brief_tokens", "baseline_context_tokens"):
            self.assertEqual(again[k], self.report[k])


class CLITests(unittest.TestCase):
    def run_cli(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(list(argv))
        return code, buf.getvalue()

    def test_record_check_brief_audit(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "sub", "m.db")
            code, out = self.run_cli("--db", db, "record", "deadend", "Increasing timeout does not fix flaky api test",
                                     "--body", "tried increase timeout", "--files", "t.py")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["kind"], "deadend")
            code, out = self.run_cli("--db", db, "check", "bump timeout on flaky api test", "--files", "t.py")
            self.assertEqual((code, json.loads(out)["verdict"]), (2, "BLOCK"))
            code, out = self.run_cli("--db", db, "brief")
            self.assertIn("DO NOT RETRY", out)
            code, out = self.run_cli("--db", db, "audit")
            self.assertEqual(json.loads(out)["memories"], 1)

    def test_recall_kinds_filter(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "m.db")
            self.run_cli("--db", db, "record", "fix", "Fix login flake with UTC")
            self.run_cli("--db", db, "record", "runbook", "Login runbook")
            _, out = self.run_cli("--db", db, "recall", "login", "--kinds", "runbook")
            self.assertEqual([r["kind"] for r in json.loads(out)["results"]], ["runbook"])

    def test_demo_json_exit_code(self):
        code, out = self.run_cli("demo", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["verdicts"][:2], ["BLOCK", "BLOCK"])


if __name__ == "__main__":
    unittest.main()
