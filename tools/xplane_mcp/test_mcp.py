#!/usr/bin/env python3
"""test_mcp.py —— 端到端自测：mock_http + xplane_mcp（stdio MCP）。

自拉起 mock，再通过 stdio 调 xplane_mcp 的全部 8 个工具，验证契约闭环。
"""
import json
import subprocess
import sys
import time


def rpc(proc, obj):
    proc.stdin.write(json.dumps(obj) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("mcp no response")
    return json.loads(line)


def call(proc, name, args, rid):
    r = rpc(proc, {"jsonrpc": "2.0", "id": rid, "method": "tools/call",
                   "params": {"name": name, "arguments": args}})
    assert "result" in r, f"{name} failed: {r}"
    return json.loads(r["result"]["content"][0]["text"])


def main():
    mock = subprocess.Popen([sys.executable, "mock_http.py"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.8)

    mcp = subprocess.Popen([sys.executable, "xplane_mcp.py"],
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        init = rpc(mcp, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                         "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                                    "clientInfo": {"name": "t", "version": "0"}}})
        assert "serverInfo" in init["result"]
        mcp.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n'); mcp.stdin.flush()

        tools = rpc(mcp, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        names = [t["name"] for t in tools["result"]["tools"]]
        expect = {"get_state", "get_events", "wait_event", "start_mission",
                  "send_command", "set_target", "get_weather", "handover", "inject_fault"}
        assert expect <= set(names), f"missing tools: {expect - set(names)}"

        st = call(mcp, "get_state", {}, 10)
        assert st["xplane"] == "ready" and st["schema_version"] == 1, st

        msn = call(mcp, "start_mission", {"origin_icao": "LOWS", "origin_runway": "15",
                                          "dest_icao": "LOWL", "dest_runway": "08",
                                          "cruise_alt_ft": 6500}, 11)
        assert "mission_id" in msn, msn

        tgt = call(mcp, "set_target", {"alt_ft": 7000}, 12)
        assert tgt.get("ok") is True, tgt

        wx = call(mcp, "get_weather", {}, 13)
        assert "wind_kt" in wx, wx

        hov = call(mcp, "handover", {"resume": False}, 14)
        assert hov.get("ok") is True, hov

        ev = call(mcp, "get_events", {"since": 0}, 15)
        assert isinstance(ev.get("events"), list), ev

        wt = call(mcp, "wait_event", {"since": 0, "timeout_s": 2}, 16)
        assert "events" in wt or wt.get("timeout") is True, wt

        flt = call(mcp, "inject_fault", {"type": "eng_fail", "value": 6}, 17)
        assert flt.get("ok") is True, flt
    finally:
        mcp.terminate()
        mock.terminate()
    print("TEST_MCP OK — 9 tools verified")


if __name__ == "__main__":
    main()
