#!/usr/bin/env python3
"""test_fault.py —— 离线验证 xpctl 的 /fault 注入与 state.faults 反映（用 mock_xplane）。"""
import json
import subprocess
import sys
import time
import urllib.request

ROOT = r"F:\模拟飞行\tools\xpctl"
PY = sys.executable


def http(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request("http://127.0.0.1:8090" + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, json.loads(r.read().decode())


def main():
    mock = subprocess.Popen([PY, "mock_xplane.py"], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1)
    serve = subprocess.Popen(["xpctl.exe", "serve"], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ok = False
        for _ in range(50):
            time.sleep(2)
            try:
                s, _ = http("GET", "/health")
                if s == 200:
                    ok = True
                    break
            except Exception:
                pass
        assert ok, "serve not ready"

        faults = ["eng_fail", "ail_jam", "elv_jam", "rud_jam", "pitot_block", "wind_shear", "flap_fail"]
        for ft in faults:
            s, _ = http("POST", "/fault", {"type": ft, "value": 6})
            assert s == 200, ft
            v = 0
            for _ in range(25):  # /state 是 ≤20ms 缓存，轮询到反映
                time.sleep(0.02)
                _, st = http("GET", "/state")
                v = st["faults"].get(ft)
                if v == 6:
                    break
            print(f"{ft} -> {v}")
            assert v == 6, (ft, v)

        http("POST", "/fault", {"type": "eng_fail", "value": 0})
        _, st = http("GET", "/state")
        assert st["faults"]["eng_fail"] == 0, st["faults"]
        print("TEST_FAULT OK")
    finally:
        serve.terminate()
        mock.terminate()


if __name__ == "__main__":
    main()
