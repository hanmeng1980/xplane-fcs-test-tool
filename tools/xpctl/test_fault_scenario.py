#!/usr/bin/env python3
"""test_fault_scenario.py —— 故障场景：飞行中注入故障，落地后判据。

流程：起 serve + ref_controller → 等巡航 → 注入故障 → 等落地/停止/超时 → judge serve_log.csv。
用法：python test_fault_scenario.py [fault_type] [fault_value]
"""
import json
import subprocess
import sys
import time
import urllib.request

ROOT = r"F:\模拟飞行\tools\xpctl"
PY = sys.executable


def get_state():
    return json.loads(urllib.request.urlopen("http://127.0.0.1:8090/state", timeout=5).read().decode())


def post(path, body):
    req = urllib.request.Request("http://127.0.0.1:8090" + path,
                                 data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=5).read().decode()


def main():
    fault = sys.argv[1] if len(sys.argv) > 1 else "eng_fail"
    fval = float(sys.argv[2]) if len(sys.argv) > 2 else 6.0

    serve = subprocess.Popen(["xpctl.exe", "serve"], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1)
    rc = subprocess.Popen([PY, "ref_controller.py"], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    fault_time = None
    try:
        # 等 serve ready
        for _ in range(60):
            time.sleep(2)
            try:
                get_state()
                break
            except Exception:
                pass
        # 下发 mission（触发起飞）
        post("/mission", {"request_id": "fault-scenario",
                          "origin": {"airport": "LOWS", "runway": "15"},
                          "destination": {"airport": "LOWL", "runway": "08"},
                          "cruise_alt_ft": 6500})
        print("MISSION_SENT", flush=True)
        # 等巡航
        for _ in range(300):
            time.sleep(2)
            s = get_state()
            if s["phase"] == "CRUISE":
                break
        # 注入故障
        post("/fault", {"type": fault, "value": fval})
        fault_time = get_state()["sim_t"]
        print(f"FAULT_INJECTED {fault}={fval} at sim_t={fault_time:.0f}", flush=True)

        # 等落地/停止/超时
        deadline = time.time() + 35 * 60
        end = "timeout"
        while time.time() < deadline:
            time.sleep(4)
            s = get_state()
            if s["on_ground"] and s["vel"]["gs_kt"] < 2.0:
                end = "stopped"
                break
        print(f"END {end} sim_t={get_state()['sim_t']:.0f}", flush=True)
    finally:
        serve.terminate()
        rc.terminate()

    # 判据
    sys.path.insert(0, ROOT)
    import judge
    data = judge.load(ROOT + "\\serve_log.csv")
    ok, report = judge.judge(data, require_land=False, fault_time=fault_time)
    print("JUDGE " + ("PASS" if ok else "FAIL"))
    for k, v in report.items():
        print("  %s: %s" % (k, v))


if __name__ == "__main__":
    main()
