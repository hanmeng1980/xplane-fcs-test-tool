#!/usr/bin/env python3
"""monitor_flight.py —— 监控飞行，落地后输出接地指标并退出。

轮询 /state，记录阶段迁移；ROLLOUT 接地时抓 ias/vs/xt；gs<2 kt 视为停住。
"""
import json
import math
import time
import urllib.request

LOWL_LAT = 48.232529
LOWL_LON = 14.167662
LOWL_HDG = 86.90
D2R = math.pi / 180.0


def runway(lat, lon):
    mlat = 111132.0
    mlon = 111320.0 * math.cos(LOWL_LAT * D2R)
    east = (lon - LOWL_LON) * mlon
    north = (lat - LOWL_LAT) * mlat
    h = LOWL_HDG * D2R
    along = east * math.sin(h) + north * math.cos(h)
    xt = east * math.cos(h) - north * math.sin(h)
    return -along, xt


def get_state():
    return json.loads(urllib.request.urlopen("http://127.0.0.1:8090/state", timeout=3).read())


def main():
    last = None
    td = None
    deadline = time.time() + 40 * 60
    down = 0
    while time.time() < deadline:
        try:
            s = get_state()
        except Exception:
            time.sleep(5)
            continue
        ph = s["phase"]
        alt = s["pos"]["alt_msl_ft"]
        ias = s["vel"]["ias_kt"]
        vs = s["vel"]["vs_fpm"]
        gs = s["vel"]["gs_kt"]
        ong = s["on_ground"]
        if ph != last:
            print("[%ds] %s alt=%.0f ias=%.1f vs=%.0f on_ground=%s" % (s["sim_t"], ph, alt, ias, vs, ong), flush=True)
            last = ph
        if ph == "ROLLOUT" and ong and td is None:
            dist, xt = runway(s["pos"]["lat"], s["pos"]["lon"])
            td = (s["sim_t"], ias, vs, xt, dist)
            print("TOUCHDOWN ias=%.1f vs=%.0f xt=%.1fm dist=%.0fm" % (ias, vs, xt, dist), flush=True)
        if ph == "ROLLOUT" and ong and gs < 2.0:
            print("STOPPED sim_t=%ds gs=%.1f" % (s["sim_t"], gs), flush=True)
            break
        if s.get("xplane") != "ready":
            down += 1
            if down >= 5:
                print("XPLANE DOWN", flush=True)
                break
        else:
            down = 0
        time.sleep(4)
    print("MONITOR_DONE", flush=True)


if __name__ == "__main__":
    main()
