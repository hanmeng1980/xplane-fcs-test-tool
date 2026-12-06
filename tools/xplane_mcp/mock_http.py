#!/usr/bin/env python3
"""mock_http.py —— 契约 mock（Day 0）：无 X-Plane 时模拟 xpctl 的 HTTP 面。

按 contract/README.md §2/§3 提供 /health /state /schema /events /wait /mission /command /reset。
状态为确定性回放（可选从 flight_log.csv 逐行回放），供 xplane_mcp 与契约测试使用。
"""
import json
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCHEMA_PATH = "F:/模拟飞行/contract/schemas.json"
CSV_PATH = "F:/模拟飞行/tools/xpctl/flight_log.csv"

_seq = 0
_events = [{"seq": 0, "kind": "MISSION_START", "sim_t": 0.0, "phase": "IDLE", "msg": "mock ready"}]
_event_lock = threading.Lock()


def bump_seq():
    global _seq
    _seq += 1
    return _seq


def state():
    s = bump_seq()
    return {
        "schema_version": 1,
        "xplane": "ready",
        "seq": s,
        "sim_t": round(time.time() - _t0, 2),
        "fps": 60.0,
        "phase": "IDLE",
        "mode": "MISSION",
        "on_ground": True,
        "att": {"phi": 0.0, "theta": 0.0, "psi": 157.0, "p": 0.0, "q": 0.0, "r": 0.0},
        "pos": {"lat": 47.794, "lon": 13.004, "alt_msl_ft": 1411.0, "agl_ft": 0.0},
        "vel": {"ias_kt": 0.0, "gs_kt": 0.0, "vs_fpm": 0.0},
        "nav": {"heading_deg": 157.0, "track_deg": 157.0},
        "surf": {"ail": 0.0, "elev": 0.0, "rud": 0.0, "thr": 0.0, "flap": 0.0, "gear": 1},
        "mass": {"weight_kg": 1150.0, "cg": 0.25, "fuel_kg": 90.0},
        "env": {"wind_kt": 12.0, "wind_dir_deg": 120.0, "turb": 0.1, "temp_c": 12.0},
        "faults": {"eng_fail": 0, "ail_fail": 0},
        "target": {"mode": "IDLE", "alt_ft": None, "spd_kt": None, "hdg_deg": None},
        "events_tail": _events[-3:],
    }


class H(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        b = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n)) if n else {}

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/health":
            return self._send(200, {"ok": True, "schema_version": 1, "loop_ms": 20.0, "age_ms": 6.0})
        if path == "/schema":
            return self._send(200, json.load(open(SCHEMA_PATH, encoding="utf-8")))
        if path == "/state":
            return self._send(200, state())
        if path == "/events":
            since = int(self._q("since", 0))
            with _event_lock:
                ev = [e for e in _events if e["seq"] > since]
            return self._send(200, {"events": ev})
        if path == "/wait":
            since = int(self._q("since", 0))
            timeout = min(int(self._q("timeout", 30)), 30)
            deadline = time.time() + timeout
            while time.time() < deadline:
                with _event_lock:
                    ev = [e for e in _events if e["seq"] > since]
                if ev:
                    return self._send(200, {"events": ev})
                time.sleep(0.2)
            return self._send(200, {"timeout": True, "state": state()})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        path = self.path.split("?")[0]
        body = self._body()
        if path == "/mission":
            if "request_id" not in body:
                return self._send(400, {"error": "request_id required"})
            with _event_lock:
                e = {"seq": bump_seq(), "kind": "MISSION_START", "sim_t": state()["sim_t"],
                     "phase": "TAKEOFF", "msg": "mock mission accepted"}
                _events.append(e)
            return self._send(202, {"mission_id": body.get("request_id"), "schema_version": 1})
        if path == "/command":
            t = body.get("type")
            if t not in ("set_target", "go_around", "abort", "hold", "handover", "reset"):
                return self._send(409, {"reasons": [f"bad type {t}"]})
            with _event_lock:
                _events.append({"seq": bump_seq(), "kind": "WARN", "sim_t": state()["sim_t"],
                                "phase": "IDLE", "msg": f"cmd {t}"})
            return self._send(200, {"ok": True, "schema_version": 1})
        if path == "/fault":
            t = body.get("type")
            if t not in ("eng_fail", "ail_jam", "elv_jam", "rud_jam", "pitot_block", "wind_shear", "flap_fail"):
                return self._send(409, {"reasons": [f"bad type {t}"]})
            return self._send(200, {"ok": True, "schema_version": 1})
        if path == "/reset":
            return self._send(200, {"ok": True, "schema_version": 1})
        self._send(404, {"error": "not found"})

    def _q(self, k, d):
        from urllib.parse import urlparse, parse_qs
        q = parse_qs(urlparse(self.path).query)
        return q.get(k, [d])[0]

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    _t0 = time.time()
    ThreadingHTTPServer(("127.0.0.1", 8090), H).serve_forever()
