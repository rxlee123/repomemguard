# RepoMemGuard

<img src="assets/logo-400.png" alt="RepoMemGuard logo" width="96" height="96">

[![Glama](https://glama.ai/mcp/servers/rxlee123/repomemguard/badges/score.svg)](https://glama.ai/mcp/servers/rxlee123/repomemguard)

[Glama server page](https://glama.ai/mcp/servers/rxlee123/repomemguard)

**Coding agents stop repeating each other's failed fixes.** RepoMemGuard is a cross-session, cross-agent engineering memory built on the **Meko Context Engine** (by YugabyteDB). It records architecture decisions, dead ends, verified fixes, runbooks, and handoffs. Before any agent (Claude Code, Cursor, or Codex) tries a fix, RepoMemGuard checks whether another agent already proved that fix fails. Every credential and email is redacted before it reaches shared memory.

Built for **ContextCon: Remember Everything**, Challenge 01 "One Memory, Every Coding Agent".

```
 Claude Code ─┐                      ┌─────────────── Meko datapack (shared) ───────────────┐
 Cursor ──────┼─ MCP stdio ─► rmg ───┤ memory_add / memory_search / memory_get_all          │
 Codex ───────┘   5 tools     │      │ conversation_create / conversation_add_message (trace)│
                              │      │ optional track_token_usage (when server supports it)  │
                 ┌────────────┴───┐  └──────────── YugabyteDB: SQL · vector · full-text ────┘
                 │ redact() FIRST │
                 │ BM25 + decay   │  local SQLite: redaction audit log + tool traces
                 │ dead-end guard │  (also the full offline backend for judging, no account)
                 └────────────────┘
```

## Why
Each agent session starts from zero. In Session 1 an agent spends 40 minutes learning that "increase the timeout" and "add a retry decorator" do **not** fix a flaky test. In Session 2 a different agent tries both again. RepoMemGuard turns those lessons into typed, decaying, provenance-tagged memories in one Meko datapack that every agent shares.

## Official MCP Registry and Docker

Official MCP Registry ID: `io.github.rxlee123/repomemguard` (image: `ghcr.io/rxlee123/repomemguard:1.0.3`). Configure a local MCP client with this one-line entry:

```json
{"mcpServers":{"repomemguard":{"command":"docker","args":["run","--rm","-i","-e","MEKO_API_KEY","-e","MEKO_DATAPACK_ID","ghcr.io/rxlee123/repomemguard:1.0.3"]}}
```

Explore the [RannyX tools](https://rxlee123.github.io/tools/), [services](https://rxlee123.github.io/#services), and the [$39 RannyX Suite](https://rxlee3.gumroad.com/l/qklfjg).

## MCP tools (stdio JSON-RPC 2.0)
| Tool | What it does |
|---|---|
| `memory_record` | Persists a `decision` / `deadend` / `fix` / `runbook` / `handoff` / `standard` record. Secrets and PII are redacted **before** the write, and each redaction is logged as a fingerprint. |
| `memory_recall` | Ranks recall with BM25 and confidence decay (each kind has its own half-life). Every hit carries provenance: agent and session. |
| `memory_check_deadends` | Call before trying a fix. Returns **BLOCK / WARN / CLEAR** with the prior dead end, who found it, and the known working fix. |
| `memory_handoff_brief` | A compact brief for a new session: standards, ADRs, dead ends (DO NOT RETRY), fixes, and handoffs. |
| `memory_audit` | Counts by kind and agent, redaction events, repeated leaks (the same secret fingerprint seen twice), stale memories, and traces. |

## How it uses Meko
| Meko primitive | RepoMemGuard use |
|---|---|
| Datapack | One project datapack shared by every coding agent (`MEKO_DATAPACK_ID`) |
| `memory_add` | Each record is stored as text with a `[repomemguard:<kind>] title` header, plus structured `metadata` (kind, files, confidence, related ids, session) |
| `memory_search` | Pulls candidates through Meko's hybrid semantic, keyword, and entity search. RepoMemGuard then re-ranks them with decay and dead-end similarity. |
| `memory_get_all` | Paged listing for briefs and audits |
| `conversation_create` / `conversation_add_message` | Every tool call is mirrored into a per-session conversation with `reasoning` and a deterministic `seed`, so it appears in Meko's decision traces |
| `track_token_usage` | Attributes context tokens when the connected Meko server exposes this optional tool; local OSS builds may omit it. |

## Quick start (offline, no account; this is what the tests and demo use)
```bash
git clone <this repo> && cd repomemguard
python3 -m venv .venv && . .venv/bin/activate && pip install -e .   # zero runtime dependencies
rmg demo                       # deterministic two-session replay
python -m unittest discover -s tests -t .
```

## Live Meko setup
1. Create a free account at https://cloud.mekodata.ai/signup (the Free plan needs no credit card). You can also run open-source Meko locally with `curl -fsSL https://mekodata.ai/install.sh | sh`, which serves MCP at `http://127.0.0.1:7777/mcp`.
2. Create a datapack and copy its ID. Create an API key in **Settings > API Keys**.
3. Export the settings and use the Meko backend:
```bash
export MEKO_API_KEY=mko_tkn_...            # sent only as "Authorization: Bearer ..." (plus a User-Agent), as Meko requires
export MEKO_DATAPACK_ID=<datapack id>
export MEKO_MCP_URL=https://mcp.mekodata.ai/mcp   # default; use http://127.0.0.1:7778/mcp for local Meko
rmg --backend meko --agent claude-code --session s1 record deadend "Increasing timeout does not fix flaky checkout test"
rmg --backend meko --agent cursor --session s2 check "bump the checkout test timeout"
```
4. Register the MCP server with your agents. Use the same datapack for each, alongside Meko's own MCP endpoint:
```json
{ "mcpServers": { "repomemguard": { "command": "rmg",
  "args": ["--backend", "meko", "--agent", "claude-code", "serve"],
  "env": { "MEKO_API_KEY": "${MEKO_API_KEY}", "MEKO_DATAPACK_ID": "${MEKO_DATAPACK_ID}" } } } }
```

## Demo: two agents, one memory (`rmg demo`, full output in `docs/demo-output.txt`)
Session 1 (`claude-code`) records two dead ends, the verified fix, ADR-007, and a handoff in which a pasted `OPENAI_API_KEY` is redacted. Session 2 (`cursor`) starts as a new process with no transcript:

| Session-2 proposal | Verdict | Similarity |
|---|---|---|
| "Bump the pytest timeout on test_eu_vat_invoice to 120 seconds" | **BLOCK**: prior dead end by claude-code, plus the working fix | 0.95 |
| "Add a retry decorator so the flaky test_eu_vat_invoice reruns 5 times" | **BLOCK** | 0.84 |
| "Round VAT with decimal.ROUND_HALF_EVEN in billing/vat.py" | CLEAR (new work) | 0.00 |

Measured numbers. These are deterministic apart from latency, which is from one run on a shared 2-vCPU VPS with the local backend:
- `check_deadends` takes ≈1 ms and `recall` ≈0.3 ms. A test asserts both stay under 10 ms.
- Context needed by Session 2: the brief is **352 tokens**, against **1,706 tokens** for replaying the Session-1 transcript including its pytest output. That is **79.4% fewer**, using the same ~4 chars/token estimate on both sides.
- Secrets that reached storage: **0**. Redacted kinds: `openai_key`, `aws_access_key`, `email`.

The transcript is synthetic and scripted, so the replay is reproducible. Live-Meko latency includes the network round-trip to Meko and is not included in these numbers.

## Tests
75 unit and integration tests (stdlib `unittest`, no dependencies). They cover redaction (15 secret/PII cases), scoring and decay, the engine, the MCP protocol (including a real stdio subprocess), the Meko Streamable-HTTP client against an in-process fake MCP server (JSON and SSE responses, 401 handling, session header, and distinction between error-shaped detail and a successful empty search), the CLI, and demo determinism.

## Design notes
- **Redaction comes first.** The text is redacted before `memory_add`, so a raw secret never leaves the process. Fingerprints (`sha256[:8]`) let an auditor see that the same key leaked twice without storing the key.
- **Confidence decays by kind.** Half-lives: standards 730 days, ADRs and runbooks 365, fixes 180, dead ends 120, handoffs 14. Old handoffs fall out of briefs automatically.
- **Dead-end similarity is two-way.** It is an IDF-weighted match of the proposal against the dead end, combined with the proposal's coverage of the dead end's headline. Engineering synonyms are mapped first (bump, raise, and extend become increase; rerun and retries become retry).

MIT licensed.
