#!/usr/bin/env python3
"""mock_xplane.py —— 模拟 X-Plane 的 UDP(RREF/DREF) + Web API(v3)，用于无 X-Plane 验证 xpctl serve。

  · UDP 127.0.0.1:49000：RREF 订阅回传（~50 Hz）、DREF 写入落盘到 mock_dref.log
  · HTTP 127.0.0.1:8086：/api/v3 的子集（flight / datarefs / value / commands / command）
"""
import json
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

REF_VALUES = {
    "sim/flightmodel/position/latitude": 47.8046,
    "sim/flightmodel/position/longitude": 12.9968,
    "sim/flightmodel/position/elevation": 430.0,
    "sim/flightmodel/position/psi": 157.0,
    "sim/flightmodel/position/theta": 0.0,
    "sim/flightmodel/position/phi": 0.0,
    "sim/flightmodel/position/phi_dot": 0.0,
    "sim/flightmodel/position/psi_dot": 0.0,
    "sim/flightmodel/position/hpath": 157.0,
    "sim/flightmodel/position/theta_dot": 0.0,
    "sim/flightmodel/position/indicated_airspeed": 0.0,
    "sim/flightmodel/position/groundspeed": 0.0,
    "sim/flightmodel/position/vh_ind_fpm": 0.0,
    "sim/flightmodel/failures/onground_any": 1.0,
    "sim/flightmodel/controls/ldruddef": 0.0,
    "sim/flightmodel/controls/rdruddef": 0.0,
    "sim/flightmodel/controls/lail1def": 0.0,
    "sim/cockpit2/engine/actuators/throttle_ratio[0]": 0.0,
    "sim/cockpit2/engine/indicators/engine_speed_rpm[0]": 0.0,
    "sim/cockpit2/controls/parking_brake_ratio": 1.0,
    "sim/cockpit2/controls/flap_handle_request_ratio": 0.0,
    "sim/cockpit2/controls/wheel_brake_ratio": 0.0,
    "sim/cockpit2/gauges/indicators/radio_altimeter_height_ft_pilot": 0.0,
    "sim/flightmodel/controls/parkbrake": 1.0,
    "sim/time/sim_speed": 1.0,
    "sim/flightmodel/position/beta": 0.0,
    "sim/time/framerate_period": 0.016667,
    "sim/weather/aircraft/wind_now_speed_msc": 6.17,
    "sim/weather/aircraft/wind_now_direction_degt": 120.0,
    "sim/weather/temperature_ambient_c": 12.0,
}

NAME_TO_ID = {}
ID_TO_NAME = {}
LOG = "mock_dref.log"


def _assign(names):
    for n in names:
        if n not in NAME_TO_ID:
            NAME_TO_ID[n] = len(NAME_TO_ID) + 1
            ID_TO_NAME[NAME_TO_ID[n]] = n


def udp_loop():
    recv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    recv.bind(("127.0.0.1", 49000))
    recv.settimeout(0.02)
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    subs = {}   # name -> index
    reply_addr = None
    last = 0.0
    while True:
        try:
            data, addr = recv.recvfrom(8192)
            if data[:4] == b"RREF" and len(data) >= 13:
                idx = struct.unpack("<i", data[9:13])[0]
                name = data[13:].split(b"\0", 1)[0].decode("ascii", "ignore")
                subs[name] = idx
                reply_addr = addr
            elif data[:4] == b"DREF" and len(data) >= 13:
                val = struct.unpack("<f", data[5:9])[0]
                name = data[9:].split(b"\0", 1)[0].decode("ascii", "ignore")
                with open(LOG, "a", encoding="utf-8") as f:
                    f.write(f"{name}\t{round(val, 4)}\n")
        except socket.timeout:
            pass
        now = time.time()
        if reply_addr and now - last > 0.02:
            last = now
            pkt = b"RREF\0"
            for name, idx in subs.items():
                pkt += struct.pack("<i", idx) + struct.pack("<f", REF_VALUES.get(name, 0.0))
            try:
                sender.sendto(pkt, reply_addr)
            except Exception:
                pass


class H(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        b = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path
        q = parse_qs(u.query)
        if path == "/api/v3/datarefs":
            names = q.get("filter[name]", [])
            _assign(names)
            self._send(200, {"data": [{"id": NAME_TO_ID[n], "name": n} for n in names]})
            return
        if path.startswith("/api/v3/datarefs/") and path.endswith("/value"):
            try:
                did = int(path.split("/")[4])
                name = ID_TO_NAME.get(did)
                self._send(200, {"data": REF_VALUES.get(name, 0.0)})
            except Exception:
                self._send(404, {"error": "bad id"})
            return
        if path == "/api/v3/commands":
            name = q.get("filter[name]", ["sim/flight_controls/park_brake_release"])[0]
            self._send(200, {"data": [{"id": 900, "name": name}]})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        path = u.path
        if path == "/api/v3/flight":
            n = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(n)
            self._send(200, {"data": {}})
            return
        if path.startswith("/api/v3/command/") and path.endswith("/activate"):
            n = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(n)
            self._send(200, {"ok": True})
            return
        self._send(404, {"error": "not found"})

    def log_message(self, *a):
        pass


def main():
    threading.Thread(target=udp_loop, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", 8086), H).serve_forever()


if __name__ == "__main__":
    main()
