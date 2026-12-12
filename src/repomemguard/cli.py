"""``rmg`` command-line interface."""
from __future__ import annotations

import argparse
import json
import os
import sys

from .engine import RepoMemGuard
from .records import KINDS
from .store_local import LocalStore


def build_engine(args) -> RepoMemGuard:
    audit = LocalStore(args.db)
    if args.backend == "meko":
        from .meko_client import MekoBackend, MekoMCPClient
        backend = MekoBackend(MekoMCPClient.from_env(), datapack_id=os.environ.get("MEKO_DATAPACK_ID"))
        return RepoMemGuard(backend, audit, agent_id=args.agent, session_id=args.session)
    return RepoMemGuard(audit, agent_id=args.agent, session_id=args.session)


def _csv(v: str | None) -> list[str]:
    return [x.strip() for x in v.split(",") if x.strip()] if v else []


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="rmg", description="RepoMemGuard: engineering memory for coding agents")
    p.add_argument("--db", default=os.environ.get("RMG_DB", ".rmg/memory.db"))
    p.add_argument("--backend", choices=["local", "meko"], default=os.environ.get("RMG_BACKEND", "local"))
    p.add_argument("--agent", default=os.environ.get("RMG_AGENT", "cli"))
    p.add_argument("--session", default=os.environ.get("RMG_SESSION", "cli-session"))
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("record")
    r.add_argument("kind", choices=KINDS)
    r.add_argument("title")
    r.add_argument("--body", default="")
    r.add_argument("--tags")
    r.add_argument("--files")
    r.add_argument("--confidence", type=float, default=0.8)

    q = sub.add_parser("recall")
    q.add_argument("query")
    q.add_argument("--limit", type=int, default=5)
    q.add_argument("--kinds")

    c = sub.add_parser("check")
    c.add_argument("proposal")
    c.add_argument("--files")

    b = sub.add_parser("brief")
    b.add_argument("--topic")

    sub.add_parser("audit")
    sub.add_parser("serve", help="run the MCP server on stdio")
    d = sub.add_parser("demo", help="run the deterministic two-session replay")
    d.add_argument("--json", action="store_true")

    args = p.parse_args(argv)
    if args.cmd == "demo":
        from .demo import run_demo
        report = run_demo(quiet=args.json)
        if args.json:
            print(json.dumps(report, indent=2))
        ok = report["verdicts"][:2] == ["BLOCK", "BLOCK"] and not report["secrets_in_store"]
        return 0 if ok else 1

    if args.db != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(args.db)), exist_ok=True)
    eng = build_engine(args)
    if args.cmd == "serve":
        from .mcp_server import StdioMCPServer
        StdioMCPServer(eng).serve()
        return 0
    if args.cmd == "record":
        out = eng.record(args.kind, args.title, args.body, tags=_csv(args.tags), files=_csv(args.files),
                         confidence=args.confidence)
    elif args.cmd == "recall":
        out = eng.recall(args.query, limit=args.limit, kinds=_csv(args.kinds) or None)
    elif args.cmd == "check":
        out = eng.check_deadends(args.proposal, files=_csv(args.files) or None)
    elif args.cmd == "brief":
        out = eng.handoff_brief(args.topic)
        print(out["brief"])
        return 0
    else:
        out = eng.audit()
    print(json.dumps(out, indent=2, sort_keys=True))
    return 2 if args.cmd == "check" and out["verdict"] == "BLOCK" else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
