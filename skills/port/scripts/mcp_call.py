import json
import os
import sys
import tomllib
import urllib.request
from pathlib import Path


def _claude_server(name: str) -> dict | None:
    try:
        return json.loads((Path.home() / ".claude.json").read_text())["mcpServers"][name]
    except (OSError, KeyError, json.JSONDecodeError):
        return None


def _codex_server(name: str) -> dict | None:
    config = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "config.toml"
    try:
        srv = tomllib.loads(config.read_text())["mcp_servers"][name]
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return None
    return {"url": srv.get("url"), "headers": srv.get("http_headers", {})}


def server_config(name: str) -> tuple[str, dict[str, str]]:
    url = os.environ.get("BOT_PLATFORM_MCP_URL")
    token = os.environ.get("BOT_PLATFORM_MCP_TOKEN")
    if url and token:
        return url, {"Authorization": f"Bearer {token}"}
    for srv in (_claude_server(name), _codex_server(name)):
        if srv and srv.get("url"):
            return srv["url"], srv.get("headers") or {}
    raise SystemExit(
        f"HTTP-сервер MCP {name!r} не найден ни в ~/.claude.json, ни в $CODEX_HOME/config.toml: "
        "подключи платформу по references/setup.md"
    )


def _post(url: str, headers: dict[str, str], body: dict) -> tuple[dict | None, dict[str, str]]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **headers},
    )
    with urllib.request.urlopen(req, timeout=900) as resp:
        raw = resp.read().decode()
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
    if not raw.strip():
        return None, hdrs
    if hdrs.get("content-type", "").startswith("text/event-stream"):
        data = [line[5:].strip() for line in raw.splitlines() if line.startswith("data:")]
        return json.loads(data[-1]), hdrs
    return json.loads(raw), hdrs


def call_tool(tool: str, arguments: dict) -> dict:
    url, headers = server_config(os.environ.get("BOT_PLATFORM_MCP_SERVER", "bot-platform"))
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "repo-to-scheme", "version": "0"}}}
    _, hdrs = _post(url, headers, init)
    if sid := hdrs.get("mcp-session-id"):
        headers = {**headers, "Mcp-Session-Id": sid}
    _post(url, headers, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    reply, _ = _post(url, headers, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": tool, "arguments": arguments}})
    if reply is None or "error" in reply:
        raise RuntimeError(reply)
    result = reply["result"]
    if result.get("isError"):
        raise RuntimeError(result["content"])
    if "structuredContent" in result:
        return result["structuredContent"]
    return json.loads(result["content"][0]["text"])


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: mcp_call.py <tool> [args.json]")
    args = json.loads(Path(sys.argv[2]).read_text()) if len(sys.argv) > 2 else {}
    print(json.dumps(call_tool(sys.argv[1], args), ensure_ascii=False, indent=2))
