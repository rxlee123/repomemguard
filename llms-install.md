# Install repomemguard

Cross-session engineering memory and dead-end prevention for coding agents. The local stdio server requires no API keys.

## Run with Docker

With Docker running and access to GHCR, start the server with the following command. The named volume keeps local memory across sessions. Use a different volume name for each isolated workspace. Meko is optional.

```bash
docker run -i --rm -v repomemguard-data:/home/mcp -w /home/mcp ghcr.io/rxlee123/repomemguard:1.0.2
```

For an MCP client, skip the manual start. Merge the entry into your existing settings and restart the client. The client launches Docker and sends JSON-RPC over stdio.

## Claude Desktop, Cursor and Cline

Use `claude_desktop_config.json` for Claude Desktop, `.cursor/mcp.json` for Cursor or `cline_mcp_settings.json` for Cline.

```json
{
  "mcpServers": {
    "repomemguard": {
      "command": "docker",
      "args": [
        "run",
        "-i",
        "--rm",
        "-v",
        "repomemguard-data:/home/mcp",
        "-w",
        "/home/mcp",
        "ghcr.io/rxlee123/repomemguard:1.0.2"
      ]
    }
  }
}
```

## VS Code

Save the server in `.vscode/mcp.json` and start it from the MCP server list.

```json
{
  "servers": {
    "repomemguard": {
      "type": "stdio",
      "command": "docker",
      "args": [
        "run",
        "-i",
        "--rm",
        "-v",
        "repomemguard-data:/home/mcp",
        "-w",
        "/home/mcp",
        "ghcr.io/rxlee123/repomemguard:1.0.2"
      ]
    }
  }
}
```

## Run from source

From the repository root with Python 3.10+ in a virtual environment, run the following commands.

```bash
python -m pip install .
rmg serve
```

## Verify discovery

The client's tool list should include `memory_record`, `memory_recall`, `memory_check_deadends`, `memory_handoff_brief`, `memory_audit`.
