#!/usr/bin/env python3
"""xplane_mcp.py —— X-Plane 12 飞控验证测试工具 V1 的 MCP server（stdio）。

把 DSH 的 mcp__xplane__* 工具调用翻译成 xpctl 的 HTTP（127.0.0.1:8090）。
契约见 F:/模拟飞行/contract/README.md；无第三方依赖。
"""
import json
import sys
import urllib.error
import urllib.request

for _s in (sys.stdin, sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE = "http://127.0.0.1:8090"
SERVER_NAME = "xplane"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSION = "2024-11-05"


def http(method, path, body=None, timeout=5):
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")
    except urllib.error.URLError as e:
        return 0, json.dumps({"error": f"xpctl unreachable: {e.reason}"})


TOOLS = [
    {"name": "get_state", "description": "读取飞机完整状态（姿态/位置/速度/风/目标/fps）。",
     "inputSchema": {"type": "object", "properties": {}, "required": []}},
    {"name": "get_events", "description": "按 seq 取增量事件（阶段变化/告警/接地等）。",
     "inputSchema": {"type": "object",
                     "properties": {"since": {"type": "integer", "description": "上次看到的 seq，默认 0"},
                                    "limit": {"type": "integer", "description": "条数上限，默认 50"}},
                     "required": []}},
    {"name": "wait_event", "description": "阻塞等待新事件（≤30 秒）或超时返回当前状态。",
     "inputSchema": {"type": "object",
                     "properties": {"since": {"type": "integer", "description": "上次看到的 seq"},
                                    "timeout_s": {"type": "integer", "description": "等待秒数，默认 10，最大 30"}},
                     "required": ["since"]}},
    {"name": "start_mission", "description": "下发完整飞行任务（起飞→航线→进近→着陆）。",
     "inputSchema": {"type": "object", "required": ["origin_icao", "origin_runway"],
                     "properties": {
                         "origin_icao": {"type": "string"}, "origin_runway": {"type": "string"},
                         "dest_icao": {"type": "string"}, "dest_runway": {"type": "string"},
                         "cruise_alt_ft": {"type": "number"}, "climb_ias_kt": {"type": "number"},
                         "cruise_ias_kt": {"type": "number"}, "descent_ias_kt": {"type": "number"},
                         "approach_ias_kt": {"type": "number"}, "auto_land": {"type": "boolean"},
                         "pattern": {"type": "boolean"}, "pattern_alt_agl_ft": {"type": "number"},
                         "pattern_dir": {"type": "string", "enum": ["left", "right"]},
                          "wind_kt": {"type": "number"}, "wind_dir_deg": {"type": "number"},
                          "rain": {"type": "number"}, "visibility_km": {"type": "number"}, "turb": {"type": "number"}}}},
    {"name": "send_command", "description": "干预：go_around / abort / hold / handover / reset。",
     "inputSchema": {"type": "object", "required": ["type"],
                     "properties": {
                         "type": {"type": "string", "enum": ["go_around", "abort", "hold", "handover", "reset"]},
                         "resume": {"type": "boolean"},
                         "airport": {"type": "string"}, "runway": {"type": "string"}}}},
    {"name": "set_target", "description": "增量修改目标：高度/速度/航向。",
     "inputSchema": {"type": "object",
                     "properties": {"alt_ft": {"type": "number"}, "spd_kt": {"type": "number"},
                                    "hdg_deg": {"type": "number"}}, "required": []}},
    {"name": "get_weather", "description": "读取当前环境（风/湍流/温度）。",
     "inputSchema": {"type": "object", "properties": {}, "required": []}},
    {"name": "handover", "description": "释放 override（人工接管）或恢复自动控制。",
     "inputSchema": {"type": "object",
                     "properties": {"resume": {"type": "boolean", "description": "true=恢复自动控制，false=人工接管"}},
                     "required": ["resume"]}},
    {"name": "inject_fault", "description": "注入故障：eng_fail/ail_jam/elv_jam/rud_jam/pitot_block/wind_shear/flap_fail；value=6 失效、0 清除。",
     "inputSchema": {"type": "object", "required": ["type"],
                     "properties": {"type": {"type": "string", "enum": ["eng_fail", "ail_jam", "elv_jam", "rud_jam", "pitot_block", "wind_shear", "flap_fail"]},
                                    "value": {"type": "number", "description": "6=失效，0=清除，默认 6"}}}},
]


def _text(obj, is_error=False):
    return {"content": [{"type": "text", "text": json.dumps(obj, ensure_ascii=False)}], "isError": is_error}


def call_tool(name, args):
    if name == "get_state":
        s, t = http("GET", "/state")
        return _text(json.loads(t), is_error=(s != 200))
    if name == "get_events":
        since = int(args.get("since", 0)); limit = int(args.get("limit", 50))
        s, t = http("GET", f"/events?since={since}&limit={limit}")
        return _text(json.loads(t), is_error=(s != 200))
    if name == "wait_event":
        since = int(args["since"]); timeout = min(int(args.get("timeout_s", 10)), 30)
        s, t = http("GET", f"/wait?since={since}&timeout={timeout}")
        return _text(json.loads(t), is_error=(s != 200))
    if name == "start_mission":
        mission = {
            "request_id": f"mcp-{int(__import__('time').time()*1000)}",
            "origin": {"airport": args["origin_icao"], "runway": args["origin_runway"]},
            "destination": ({"airport": args["dest_icao"], "runway": args.get("dest_runway", "")}
                            if args.get("dest_icao") else None),
            "pattern": ({"airport": args["origin_icao"], "runway": args["origin_runway"],
                         "alt_agl_ft": args.get("pattern_alt_agl_ft", 1500),
                         "direction": args.get("pattern_dir", "left")}
                        if args.get("pattern") else None),
            "cruise_alt_ft": args.get("cruise_alt_ft", 6500),
            "climb_ias_kt": args.get("climb_ias_kt", 75),
            "cruise_ias_kt": args.get("cruise_ias_kt", 110),
            "descent_ias_kt": args.get("descent_ias_kt", 95),
            "approach_ias_kt": args.get("approach_ias_kt", 70),
            "auto_land": args.get("auto_land", True),
            "weather": {"wind_kt": args.get("wind_kt"), "wind_dir_deg": args.get("wind_dir_deg"), "rain": args.get("rain"), "visibility_km": args.get("visibility_km"), "turb": args.get("turb")},
        }
        s, t = http("POST", "/mission", mission)
        return _text(json.loads(t), is_error=(s not in (200, 202)))
    if name == "send_command":
        cmd = {"request_id": f"cmd-{int(__import__('time').time()*1000)}", "type": args["type"],
               "resume": args.get("resume"), "airport": args.get("airport"), "runway": args.get("runway")}
        s, t = http("POST", "/command", cmd)
        return _text(json.loads(t), is_error=(s != 200))
    if name == "set_target":
        cmd = {"request_id": f"tgt-{int(__import__('time').time()*1000)}", "type": "set_target",
               "alt_ft": args.get("alt_ft"), "spd_kt": args.get("spd_kt"), "hdg_deg": args.get("hdg_deg")}
        s, t = http("POST", "/command", cmd)
        return _text(json.loads(t), is_error=(s != 200))
    if name == "get_weather":
        s, t = http("GET", "/state")
        st = json.loads(t)
        return _text(st.get("env", {}), is_error=(s != 200))
    if name == "handover":
        cmd = {"request_id": f"hov-{int(__import__('time').time()*1000)}",
               "type": "handover", "resume": bool(args["resume"])}
        s, t = http("POST", "/command", cmd)
        return _text(json.loads(t), is_error=(s != 200))
    if name == "inject_fault":
        ft = args["type"]; fv = args.get("value", 6)
        s, t = http("POST", "/fault", {"type": ft, "value": fv})
        return _text(json.loads(t), is_error=(s != 200))
    return _text({"error": f"unknown tool {name}"}, is_error=True)


def handle(msg):
    rid = msg.get("id"); method = msg.get("method"); params = msg.get("params") or {}
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        try:
            r = call_tool(params.get("name"), params.get("arguments") or {})
            return {"jsonrpc": "2.0", "id": rid, "result": r}
        except Exception as e:
            return {"jsonrpc": "2.0", "id": rid,
                    "result": _text({"error": str(e)}, is_error=True)}
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown {method}"}}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if msg.get("id") is None:  # notification
            continue
        out = handle(msg)
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
