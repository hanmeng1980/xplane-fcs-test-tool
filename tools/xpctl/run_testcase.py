#!/usr/bin/env python3
"""run_testcase.py —— 通用测试用例运行器。

用法：
  python run_testcase.py <testcase.json>           # 真机跑（起 serve+ref_controller，执行 mission+故障，judge）
  python run_testcase.py <testcase.json> --dry-run # 离线：judge 现有 serve_log.csv + 生成报告

用例 JSON 字段：
  name, description,
  mission: {origin_icao, origin_runway, dest_icao, dest_runway, cruise_alt_ft},
  faults: [{type, value, at_phase?|at_sim_t?}],
  judge: {max_bank_deg, max_xt_m, ias_min_kt, ias_max_kt, require_land},
  timeout_min
"""
import datetime
import json
import subprocess
import sys
import time
import urllib.request

ROOT = r"F:\模拟飞行\tools\xpctl"
PY = sys.executable
sys.path.insert(0, ROOT)
import judge as judgemod


def get_state():
    return json.loads(urllib.request.urlopen("http://127.0.0.1:8090/state", timeout=5).read().decode())


def post(path, body):
    req = urllib.request.Request("http://127.0.0.1:8090" + path,
                                 data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=5).read().decode()


def metric_value(s, m):
    if m == "agl_ft":
        return s["pos"]["agl_ft"]
    if m == "alt_msl_ft":
        return s["pos"]["alt_msl_ft"]
    if m == "ias_kt":
        return s["vel"]["ias_kt"]
    if m == "gs_kt":
        return s["vel"]["gs_kt"]
    if m == "vs_fpm":
        return s["vel"]["vs_fpm"]
    if m == "bank_deg":
        return abs(s["att"]["phi"])
    if m == "sim_t":
        return s["sim_t"]
    return 0.0


def trigger_hit(f, s):
    if "at_phase" in f:
        return s["phase"] == f["at_phase"]
    if "at_sim_t" in f:
        return s["sim_t"] >= f["at_sim_t"]
    w = f.get("when")
    if w:
        v = metric_value(s, w["metric"])
        t = w["threshold"]
        op = w.get("op", ">=")
        if op == ">=":
            return v >= t
        if op == "<=":
            return v <= t
        if op == ">":
            return v > t
        if op == "<":
            return v < t
        if op == "==":
            return abs(v - t) < 1e-6
    return False


def judge_cfg(cfg, fault_time):
    kw = {
        "max_bank": cfg.get("max_bank_deg", 40),
        "max_xt": cfg.get("max_xt_m", 25),
        "ias_min": cfg.get("ias_min_kt", 45),
        "ias_max": cfg.get("ias_max_kt", 120),
        "require_land": cfg.get("require_land", True),
        "fault_time": fault_time,
    }
    data = judgemod.load(ROOT + "\\serve_log.csv")
    ok, rep = judgemod.judge(data, **kw)
    return ok, rep


def run(tc):
    mission = tc["mission"]
    faults = tc.get("faults", [])
    timeout_min = tc.get("timeout_min", 35)

    serve = subprocess.Popen(["xpctl.exe", "serve"], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1)
    ctl = tc.get("controller", "ref_controller.py")
    rc = subprocess.Popen([PY, ctl], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    fault_events = []
    try:
        for _ in range(60):
            time.sleep(2)
            try:
                get_state()
                break
            except Exception:
                pass
        post("/mission", {"request_id": "tc-" + tc.get("name", "unnamed"),
                          "origin": {"airport": mission["origin_icao"], "runway": mission["origin_runway"]},
                          "destination": {"airport": mission["dest_icao"], "runway": mission["dest_runway"]},
                          "cruise_alt_ft": mission.get("cruise_alt_ft", 6500)})
        pending = [dict(f) for f in faults]
        for f in pending:
            f["_armed"] = False
            f["_armed_at"] = 0.0
        deadline = time.time() + timeout_min * 60
        while pending and time.time() < deadline:
            time.sleep(2)
            s = get_state()
            for f in list(pending):
                if not f["_armed"]:
                    if trigger_hit(f, s):
                        f["_armed"] = True
                        f["_armed_at"] = time.time()
                        if f.get("delay_s", 0) <= 0:
                            post("/fault", {"type": f["type"], "value": f["value"]})
                            fault_events.append({"type": f["type"], "value": f["value"], "sim_t": s["sim_t"]})
                            pending.remove(f)
                else:
                    if time.time() - f["_armed_at"] >= f.get("delay_s", 0):
                        post("/fault", {"type": f["type"], "value": f["value"]})
                        fault_events.append({"type": f["type"], "value": f["value"], "sim_t": s["sim_t"]})
                        pending.remove(f)
        end = "timeout"
        while time.time() < deadline:
            time.sleep(4)
            s = get_state()
            if s["on_ground"] and s["vel"]["gs_kt"] < 2.0:
                end = "stopped"
                break
    finally:
        serve.terminate()
        rc.terminate()

    fault_time = min((e["sim_t"] for e in fault_events), default=None)
    ok, rep = judge_cfg(tc.get("judge", {}), fault_time)
    return {"testcase": tc.get("name"), "result": "PASS" if ok else "FAIL",
            "end": end, "faults": fault_events, "judge": rep}


def write_report(tc, res):
    with open(ROOT + "\\report.json", "w", encoding="utf-8") as f:
        json.dump({"testcase": tc, "result": res, "generated_at": datetime.datetime.now().isoformat()},
                  f, ensure_ascii=False, indent=2)
    lines = ["# 测试报告：%s" % tc.get("name", "unnamed"), "",
             "- 结果：**%s**" % res["result"], "- 结束方式：%s" % res["end"], ""]
    if res.get("faults"):
        lines.append("## 注入的故障")
        for e in res["faults"]:
            lines.append("- %s=%s @ sim_t %.0f" % (e["type"], e["value"], e["sim_t"]))
        lines.append("")
    lines.append("## 判据指标")
    for k, v in res["judge"].items():
        lines.append("- %s: %s" % (k, v))
    with open(ROOT + "\\report.md", "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def main():
    if len(sys.argv) < 2:
        print("usage: run_testcase.py <testcase.json> [--dry-run]")
        sys.exit(2)
    tc = json.load(open(sys.argv[1], encoding="utf-8"))
    if "--dry-run" in sys.argv:
        ok, rep = judge_cfg(tc.get("judge", {}), None)
        res = {"testcase": tc.get("name"), "result": "PASS" if ok else "FAIL",
               "end": "dry-run", "faults": [], "judge": rep}
    else:
        res = run(tc)
    write_report(tc, res)
    print("RESULT " + res["result"])
    for k, v in res["judge"].items():
        print("  %s: %s" % (k, v))


if __name__ == "__main__":
    main()
