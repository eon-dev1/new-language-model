# NLM Database MCP Server

MCP (Model Context Protocol) server exposing the app's database to Claude Code/Desktop for AI-assisted dictionary generation, grammar analysis, and translation verification.

## Setup

`mcp` is a pinned dependency in the repo-root `pyproject.toml`; `uv sync` installs it. uv must be on `PATH` for the committed `.mcp.json`. See the [repo root README](../../README.md) for full setup instructions.

## Running the Server

```bash
# From back_end directory
uv run -m mcp_server.server
```

## Claude Code Configuration

Add to your project-level `.mcp.json` or `~/.claude.json`:

```json
{
  "mcpServers": {
    "nlm-database": {
      "command": "uv",
      "args": ["run", "-m", "mcp_server.server"],
      "cwd": "/path/to/back_end"
    }
  }
}
```
Or for VS Code, add to `.vscode/mcp.json`:

```json
{
  "servers": {
    "nlm-database": {
      "command": "uv",
      "args": ["run", "-m", "mcp_server.server"],
      "cwd": "${workspaceFolder}/back_end"
    }
  }
}
```

## Common Parameters

- `language_code`: Language identifier (e.g., 'english', 'heb', 'kope')

## Testing

```bash
pytest tests/unit/mcp_server/ -v
```
