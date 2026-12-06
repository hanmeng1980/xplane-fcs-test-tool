#!/usr/bin/env python3
"""echo MCP server —— Day 0 spike：验证 stdio JSON-RPC 2.0 协议与工具注册。

只暴露一个 echo 工具，用于验证 DSH 的 MCP client 能否：
  1. spawn 本进程（stdio transport）
  2. 完成 initialize / tools/list / tools/call
  3. 工具命名 mcp__<serverName>__<tool>
无第三方依赖。
"""
import json
import sys

for _s in (sys.stdin, sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

SERVER_NAME = "xplane"
SERVER_VERSION = "0.0.1"
PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "echo",
        "description": "Echo the input text back. Day-0 spike tool to verify the MCP channel.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to echo."}
            },
            "required": ["text"],
        },
    }
]


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle_request(msg):
    req_id = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}

    if method == "initialize":
        send({
            "jsonrpc": "2.0", "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        })
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": req_id, "result": {}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "echo":
            text = str(args.get("text", ""))
            send({
                "jsonrpc": "2.0", "id": req_id,
                "result": {"content": [{"type": "text", "text": "echo: " + text}], "isError": False},
            })
        else:
            send({
                "jsonrpc": "2.0", "id": req_id,
                "error": {"code": -32602, "message": f"unknown tool: {name}"},
            })
    else:
        send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"unknown method: {method}"}})


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "method" in msg and msg.get("id") is None:
            # notification (e.g. notifications/initialized) — no response
            continue
        handle_request(msg)


if __name__ == "__main__":
    main()
