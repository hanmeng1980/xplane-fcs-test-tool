#!/usr/bin/env python3
"""judge.py —— 飞控测试判据库（读 serve_log.csv，输出通过/失败与指标）。

serve_log.csv 列：seq,sim_t,phase,ias,alt_msl_ft,agl_ft,hdg,vs,thr,loop_ms,ctrl_lost,phi,lat,lon

用法：
  python judge.py <serve_log.csv> [--max-bank 40] [--max-xt 25] [--ias-min 45] [--ias-max 120]
                   [--require-land 0] [--fault-time 600]
"""
import csv
import math
import sys

LOWL_LAT = 48.232529
LOWL_LON = 14.167662
LOWL_HDG = 86.90
D2R = math.pi / 180.0


def runway_xt(lat, lon):
    mlat = 111132.0
    mlon = 111320.0 * math.cos(LOWL_LAT * D2R)
    east = (lon - LOWL_LON) * mlon
    north = (lat - LOWL_LAT) * mlat
    h = LOWL_HDG * D2R
    return east * math.cos(h) - north * math.sin(h)


def load(path):
    data = []
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            d = {}
            for k, v in row.items():
                if v == "" or v is None:
                    d[k] = 0.0
                else:
                    try:
                        d[k] = float(v)
                    except Exception:
                        d[k] = v  # 非数值列（如 phase）保留字符串
            data.append(d)
    return data


def recover_time(data, fault_time, metric, lo, hi, hold=5):
    """故障后 metric 连续 hold 帧回到 [lo,hi] 所需秒数；未恢复返回 None。"""
    if fault_time is None:
        return None
    run = 0
    for d in data:
        if d["sim_t"] < fault_time:
            continue
        if lo <= d[metric] <= hi:
            run += 1
            if run >= hold:
                return d["sim_t"] - fault_time
        else:
            run = 0
    return None


def judge(data, max_bank=40, max_xt=25, ias_min=45, ias_max=120, require_land=True, fault_time=None):
    if not data:
        return False, {"checks": ["no data"]}
    banks = [abs(d["phi"]) for d in data]
    airborne = [d["ias"] for d in data if d.get("onground", 0) == 0]
    ias = airborne if airborne else [0.0]
    xts = [abs(runway_xt(d["lat"], d["lon"])) for d in data if d["phase"] in ("APPROACH", "FLARE", "ROLLOUT")]
    phases = [d["phase"] for d in data]
    landed = "ROLLOUT" in phases
    rec = recover_time(data, fault_time, "ias", 55, 105)

    report = {
        "n_rows": len(data),
        "max_bank_deg": round(max(banks), 1),
        "max_xt_m": round(max(xts), 1) if xts else 0.0,
        "ias_min_kt": round(min(ias), 1),
        "ias_max_kt": round(max(ias), 1),
        "max_pitch_deg": round(max(abs(d.get("theta", 0.0)) for d in data), 1),
        "max_abs_vs_fpm": round(max(abs(d["vs"]) for d in data), 1),
        "recover_ias_s": round(rec, 1) if rec is not None else None,
        "landed": landed,
        "end_phase": phases[-1] if phases else "?",
    }
    if fault_time is not None:
        post = [d for d in data if d["sim_t"] >= fault_time]
        if post:
            report["post_fault_max_bank_deg"] = round(max(abs(d["phi"]) for d in post), 1)
            report["post_fault_ias_min_kt"] = round(min(d["ias"] for d in post), 1)

    checks = []
    if report["max_bank_deg"] > max_bank:
        checks.append("max_bank %.1f>%.0f" % (report["max_bank_deg"], max_bank))
    if xts and report["max_xt_m"] > max_xt:
        checks.append("max_xt %.1f>%.0f" % (report["max_xt_m"], max_xt))
    if report["ias_min_kt"] < ias_min:
        checks.append("ias_min %.1f<%.0f" % (report["ias_min_kt"], ias_min))
    if report["ias_max_kt"] > ias_max:
        checks.append("ias_max %.1f>%.0f" % (report["ias_max_kt"], ias_max))
    if require_land and not landed:
        checks.append("not landed")
    report["checks"] = checks
    return (len(checks) == 0), report


def main():
    if len(sys.argv) < 2:
        print("usage: judge.py <serve_log.csv> [options]")
        sys.exit(2)
    path = sys.argv[1]
    kw = {}
    args = sys.argv[2:]
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--max-bank", "--max-xt", "--ias-min", "--ias-max", "--fault-time") and i + 1 < len(args):
            kw[a[2:].replace("-", "_")] = float(args[i + 1])
            i += 2
        elif a == "--require-land" and i + 1 < len(args):
            kw["require_land"] = args[i + 1] != "0"
            i += 2
        else:
            i += 1
    data = load(path)
    ok, report = judge(data, **kw)
    print("PASS" if ok else "FAIL")
    for k, v in report.items():
        print("  %s: %s" % (k, v))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
