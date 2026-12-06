#!/usr/bin/env python3
"""probe.py —— 对 stdio MCP server 做协议自测（不动 DSH 进程）。

用法：python probe.py <server.py>
验证：initialize / notifications/initialized / tools/list / tools/call。
"""
import json
import subprocess
import sys


def rpc_call(proc, obj):
    proc.stdin.write(json.dumps(obj) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("no response (server exited?)")
    return json.loads(line)


def main():
    server = sys.argv[1] if len(sys.argv) > 1 else "echo_mcp.py"
    proc = subprocess.Popen(
        [sys.executable, server],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8",
    )

    init = rpc_call(proc, {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "probe", "version": "0"}},
    })
    print("initialize:", json.dumps(init, ensure_ascii=False))
    assert "result" in init and "serverInfo" in init["result"], "initialize failed"

    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
    proc.stdin.flush()

    listed = rpc_call(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    print("tools/list:", json.dumps(listed, ensure_ascii=False))
    tools = listed["result"]["tools"]
    names = [t["name"] for t in tools]
    assert "echo" in names, f"echo tool missing: {names}"

    called = rpc_call(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                             "params": {"name": "echo", "arguments": {"text": "day0-ok"}}})
    print("tools/call:", json.dumps(called, ensure_ascii=False))
    text = called["result"]["content"][0]["text"]
    assert "day0-ok" in text, f"echo content mismatch: {text}"

    proc.terminate()
    print("PROBE OK")


if __name__ == "__main__":
    main()
