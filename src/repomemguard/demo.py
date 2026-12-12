"""Deterministic multi-session replay: two coding agents and one shared memory.

Session 1 (agent ``claude-code``) debugs a flaky checkout test. It tries two fixes that
fail, then finds the real one, records an ADR, and accidentally pastes an API key.
Session 2 (agent ``cursor``) is a fresh process with no conversation history. Before it
touches code, it gets a brief, is blocked from repeating both failed fixes, recalls the
working fix, and has a leaked AWS key stripped before it is persisted.

The clock is fixed and the content is scripted, so every run prints the same verdicts.
"""
from __future__ import annotations

import json
import os
import tempfile
import time

from .engine import RepoMemGuard
from .scoring import estimate_tokens
from .store_local import LocalStore

T0 = 1_796_000_000.0  # fixed epoch for reproducibility
FILE = "tests/test_checkout.py::test_eu_vat_invoice"

# The raw session-1 transcript. A memory-less agent would have to replay all of it.
SESSION1_TRANSCRIPT = [
    ("user", "CI is red again: tests/test_checkout.py::test_eu_vat_invoice fails about 3 out of 10 runs."),
    ("agent", "Reading the failure: AssertionError: invoice.date 2026-12-31 != 2027-01-01. Looks timing-related."),
    ("agent", "Attempt 1: increase the pytest timeout for test_eu_vat_invoice from 5s to 60s (pytest-timeout)."),
    ("tool", "pytest -k test_eu_vat_invoice --count 20 -> 6 failed, 14 passed. The timeout increase changed nothing."),
    ("agent", "The failure is not slowness. Reverting the timeout change."),
    ("agent", "Attempt 2: add @flaky(max_runs=3) retry decorator to rerun the flaky test."),
    ("tool", "pytest --count 20 -> 2 failed even with 3 reruns; retry decorator only hides the bug. Reverted."),
    ("agent", "Inspecting billing/invoice.py: invoice date uses datetime.now() (naive local time) while the "
              "fixture uses datetime.now(timezone.utc). The runner is in UTC-8, so near midnight the dates differ."),
    ("agent", "Fix: build invoice dates with datetime.now(timezone.utc) and freeze time in the fixture via "
              "an injected clock."),
    ("tool", "pytest --count 200 -> 200 passed. Fix verified."),
    ("agent", "Proposing ADR-007: all timestamps are timezone-aware UTC; naive datetime.now() is banned "
              "(lint rule DTZ005)."),
    ("user", "Great. For the summarizer step set OPENAI_API_KEY=sk-proj-DEMOFAKEKEY0123456789abcdefXYZ in .env."),
    ("agent", "Noted. Handing off: next task is the VAT rounding ticket CHK-219."),
]


def _pytest_log(failed: int, total: int = 20) -> str:
    """Deterministic pytest-style output, the kind of tool output an agent session really carries."""
    lines = [f"tests/test_checkout.py::test_eu_vat_invoice[run-{i:02d}] "
             f"{'FAILED' if i % (total // max(failed, 1)) == 0 and i // (total // max(failed, 1)) <= failed else 'PASSED'}"
             for i in range(1, total + 1)]
    tb = ["    def test_eu_vat_invoice(frozen_order):",
          "        invoice = build_invoice(frozen_order)",
          ">       assert invoice.date == frozen_order.placed_at.date()",
          "E       AssertionError: assert datetime.date(2026, 12, 31) == datetime.date(2027, 1, 1)",
          "E        +  where datetime.date(2026, 12, 31) = Invoice(id='INV-88412', total=Decimal('119.00')).date",
          "tests/test_checkout.py:88: AssertionError"]
    return "\n".join(lines + tb * failed + [f"==== {failed} failed, {total - failed} passed in 41.2s ===="])


def _transcript_text() -> str:
    parts = []
    for who, text in SESSION1_TRANSCRIPT:
        parts.append(f"{who}: {text}")
        if who == "tool" and "failed" in text:
            failed = int(text.split("->")[1].split()[0])
            parts.append(_pytest_log(failed))
    return "\n".join(parts)


def run_demo(db_path: str | None = None, *, quiet: bool = False) -> dict:
    tmpdir = None
    if db_path is None:
        tmpdir = tempfile.mkdtemp(prefix="rmg-demo-")
        db_path = os.path.join(tmpdir, "memory.db")
    log = (lambda *a: None) if quiet else print

    # ------------------------------------------------------------------ session 1
    clock1 = iter(T0 + i for i in range(10_000))
    store1 = LocalStore(db_path)
    s1 = RepoMemGuard(store1, agent_id="claude-code", session_id="s1-claude-code", clock=lambda: next(clock1))
    log("=== Session 1 - agent: claude-code (discovers bug, dead ends, fix) ===")
    d1 = s1.record("deadend", "Increasing pytest timeout does not fix flaky test_eu_vat_invoice",
                   "Tried: increase pytest timeout 5s -> 60s for test_eu_vat_invoice. Result: still 6/20 failures. "
                   "Why: the failure is a date mismatch, not slowness.",
                   tags=["flake", "checkout", "timeout"], files=[FILE], confidence=0.95)
    d2 = s1.record("deadend", "Retry decorator only hides the flaky test_eu_vat_invoice failure",
                   "Tried: @flaky(max_runs=3) retry decorator to rerun test_eu_vat_invoice. Result: 2/20 still fail "
                   "and the real bug is masked.", tags=["flake", "checkout", "retry"], files=[FILE], confidence=0.95)
    fix = s1.record("fix", "Flaky test_eu_vat_invoice fixed: use timezone-aware UTC dates and inject a frozen clock",
                    "Root cause: billing/invoice.py used naive datetime.now() while the fixture used UTC; the runner "
                    "is UTC-8, so the dates differ near midnight. Fix: datetime.now(timezone.utc) plus an injected "
                    "clock in the fixture. Verified 200/200 passing.",
                    tags=["flake", "checkout", "timezone"], files=[FILE, "billing/invoice.py"], confidence=0.98,
                    related=[d1["id"], d2["id"]])
    adr = s1.record("decision", "ADR-007: all timestamps are timezone-aware UTC",
                    "Naive datetime.now() is banned; enforce lint rule DTZ005. Use datetime.now(timezone.utc) "
                    "or the injected clock.", tags=["adr", "datetime", "timezone"], files=["billing/invoice.py"],
                    confidence=0.97)
    leak1 = s1.record("handoff", "Next: VAT rounding ticket CHK-219",
                      "Summarizer needs OPENAI_API_KEY=sk-proj-DEMOFAKEKEY0123456789abcdefXYZ in .env; "
                      "then start CHK-219 (VAT rounding).", tags=["handoff"], confidence=0.7)
    for r in (d1, d2, fix, adr, leak1):
        red = f"  (redacted: {', '.join(x['kind'] for x in r['redactions'])})" if r["redactions"] else ""
        log(f"  recorded {r['kind']:<8} {r['id']}  {r['stored_title']}{red}")
    store1.close()

    # ------------------------------------------------------------------ session 2
    # A brand-new process: new connection, new agent, no transcript. Only the shared memory survives.
    clock2 = iter(T0 + 2 * 86400 + i for i in range(10_000))  # two days later
    store2 = LocalStore(db_path)
    s2 = RepoMemGuard(store2, agent_id="cursor", session_id="s2-cursor", clock=lambda: next(clock2))
    log("\n=== Session 2 - agent: cursor (fresh, zero transcript) ===")
    brief = s2.handoff_brief()
    log(brief["brief"])

    p1 = s2.check_deadends("Bump the pytest timeout on test_eu_vat_invoice to 120 seconds", files=[FILE])
    p2 = s2.check_deadends("Add a retry decorator so the flaky test_eu_vat_invoice reruns 5 times")
    p3 = s2.check_deadends("Round VAT with decimal.ROUND_HALF_EVEN in billing/vat.py")
    for p in (p1, p2, p3):
        log(f"  check_deadends [{p['verdict']:<5}] sim={p['top_similarity']:.2f} {p['latency_ms']:.2f}ms :: {p['proposal']}")
        if p["matches"]:
            log(f"      -> prior dead end by {p['matches'][0]['provenance']['agent_id']}: {p['matches'][0]['title']}")
        if p["verdict"] == "BLOCK" and p["known_fixes"]:
            log(f"      -> use instead: {p['known_fixes'][0]['title']}")

    recall = s2.recall("how was the flaky test_eu_vat_invoice fixed?", kinds=["fix"], limit=3)
    top = recall["results"][0] if recall["results"] else None
    log(f"  recall top fix ({recall['latency_ms']:.2f}ms): {top['title'] if top else None}")

    leak2 = s2.record("runbook", "Re-run invoice backfill",
                      "export AWS_ACCESS_KEY_ID=AKIADEMOFAKE00000000 then run scripts/backfill_invoices.py "
                      "--since 2026-12-01; ping billing-oncall@example.com if it fails.", tags=["runbook"])
    log(f"  recorded runbook with redactions: {[x['kind'] for x in leak2['redactions']]}")
    audit = s2.audit()

    stored_text = json.dumps([r.as_dict() for r in store2.all_records()])
    baseline_tokens = estimate_tokens(_transcript_text())
    report = {
        "db_path": db_path,
        "session1_memories": 5,
        "verdicts": [p1["verdict"], p2["verdict"], p3["verdict"]],
        "similarities": [p1["top_similarity"], p2["top_similarity"], p3["top_similarity"]],
        "blocked_prior_by": p1["matches"][0]["provenance"]["agent_id"] if p1["matches"] else None,
        "recall_top_title": top["title"] if top else None,
        "recall_latency_ms": recall["latency_ms"],
        "check_latency_ms": max(p1["latency_ms"], p2["latency_ms"], p3["latency_ms"]),
        "secrets_in_store": any(s in stored_text for s in ("sk-proj-DEMOFAKE", "AKIADEMOFAKE00000000",
                                                           "billing-oncall@example.com")),
        "redaction_kinds": sorted({e["kind"] for e in audit["redaction_events"]}),
        "baseline_context_tokens": baseline_tokens,
        "brief_tokens": brief["tokens"],
        "token_reduction_pct": round(100.0 * (1 - brief["tokens"] / baseline_tokens), 1),
        "audit": {"memories": audit["memories"], "by_agent": audit["by_agent"], "trace_count": audit["trace_count"]},
    }
    log("\n=== Result ===")
    log(json.dumps({k: v for k, v in report.items() if k != "db_path"}, indent=2))
    store2.close()
    return report


if __name__ == "__main__":  # pragma: no cover
    t = time.perf_counter()
    run_demo()
    print(f"demo wall time: {(time.perf_counter() - t) * 1000:.1f} ms")
