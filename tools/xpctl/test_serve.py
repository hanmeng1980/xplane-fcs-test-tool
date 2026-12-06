#!/usr/bin/env python3
"""test_serve.py —— 无 X-Plane 端到端验证 xpctl serve（用 mock_xplane 代替 X-Plane）。

验证：/health、/state、UDP State 流(8092)、Controls 回写(8091)→DREF、/mission、/command。
"""
import json
import socket
import subprocess
import sys
import time
import urllib.request

ROOT = r"F:\模拟飞行\tools\xpctl"
PY = sys.executable


def http(method, path, body=None, timeout=5):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request("http://127.0.0.1:8090" + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode())


def main():
    mock = subprocess.Popen([PY, "mock_xplane.py"], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    serve = subprocess.Popen(["xpctl.exe", "serve"], cwd=ROOT,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    try:
        print("waiting for serve ready ...")
        ok = False
        for _ in range(60):
            time.sleep(1.0)
            try:
                s, h = http("GET", "/health")
                if s == 200 and h.get("ok"):
                    ok = True
                    break
            except Exception:
                pass
        assert ok, "serve /health not ready in 60s; out:\n" + (serve.stdout.read(4000) if serve.stdout else "")

        s, st = http("GET", "/state")
        assert st["xplane"] == "ready" and st["schema_version"] == 1, st
        print("state ok: phase=%s fps=%s on_ground=%s" % (st["phase"], st["fps"], st["on_ground"]))

        # UDP State 流
        lis = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        lis.bind(("127.0.0.1", 8092))
        lis.settimeout(5)
        data, _ = lis.recvfrom(65536)
        frame = json.loads(data.decode("utf-8").strip().split("\n")[0])
        assert frame.get("t") == "state" and "seq" in frame, frame
        print("udp state ok: seq=%s" % frame.get("seq"))
        lis.close()

        # Controls 回写 → DREF（mock 落盘 mock_dref.log）
        out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ctrl = {"t": "ctrl", "seq": frame.get("seq", 1), "ail": 0.1, "elev": 0.2, "rud": 0.3,
                "thr": 0.55, "flap": 0.0, "gear": 1, "brake": 0.0, "phase": "TEST"}
        out.sendto(json.dumps(ctrl).encode(), ("127.0.0.1", 8091))
        time.sleep(0.6)
        lines = open(ROOT + "\\mock_dref.log", encoding="utf-8").read().splitlines()
        thr = [l for l in lines if "throttle_ratio" in l]
        assert thr and abs(float(thr[-1].split("\t")[1]) - 0.55) < 0.01, thr[-10:]
        print("dref write ok: %s" % thr[-1])

        # /mission + /command
        s, msn = http("POST", "/mission", {"request_id": "t1", "origin": {"airport": "LOWS", "runway": "15"},
                                           "destination": {"airport": "LOWL", "runway": "08"}, "cruise_alt_ft": 6500})
        assert s == 202 and "mission_id" in msn, msn
        print("mission ok: %s" % msn["mission_id"])
        s, cmd = http("POST", "/command", {"request_id": "c1", "type": "set_target", "alt_ft": 7000})
        assert s == 200 and cmd.get("ok") is True, cmd
        print("command ok")

        s, ev = http("GET", "/events?since=0")
        assert isinstance(ev.get("events"), list), ev
        print("events ok: %d events" % len(ev["events"]))
    finally:
        serve.terminate()
        mock.terminate()
    print("TEST_SERVE OK — full IO path verified without X-Plane")


if __name__ == "__main__":
    main()
