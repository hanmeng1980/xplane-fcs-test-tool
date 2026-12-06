#!/usr/bin/env python3
"""test_ref_controller.py —— ref_controller 逻辑自测（不需 X-Plane）。

喂合成 State，验证：跑道参考捕获、TAKEOFF→CLIMB→CRUISE→APPROACH→FLARE→ROLLOUT
阶段迁移正确、控制量在合法范围。
"""
import sys

sys.path.insert(0, r"F:\模拟飞行\tools\xpctl")
import ref_controller as rc


def S(seq, on_ground, lat, lon, alt_ft, agl_ft, ias, gs_kt, vs, psi, theta=0.0, phi=0.0, track=None, mission=True):
    d = {
        "t": "state", "seq": seq, "on_ground": on_ground,
        "att": {"phi": phi, "theta": theta, "psi": psi, "p": 0.0, "q": 0.0, "r": 0.0},
        "pos": {"lat": lat, "lon": lon, "alt_msl_ft": alt_ft, "agl_ft": agl_ft},
        "vel": {"ias_kt": ias, "gs_kt": gs_kt, "vs_fpm": vs},
        "nav": {"heading_deg": psi, "track_deg": track if track is not None else psi},
        "target": {"mode": "MISSION", "alt_ft": 6500, "spd_kt": 110, "hdg_deg": None},
    }
    if mission:
        d["mission"] = {"origin": {"airport": "LOWS", "runway": "15"},
                        "destination": {"airport": "LOWL", "runway": "08"},
                        "cruise_alt_ft": 6500}
    return d


def bounds(c):
    assert -1.0 <= c["ail"] <= 1.0, c
    assert -1.0 <= c["elev"] <= 1.0, c
    assert -1.0 <= c["rud"] <= 1.0, c
    assert 0.0 <= c["thr"] <= 1.0, c
    assert 0.0 <= c["flap"] <= 1.0, c
    assert 0.0 <= c["brake"] <= 1.0, c


def main():
    ctrl = rc.Controller()
    phases = []

    # 0 无 mission → 保持 IDLE
    r = ctrl.step(S(0, True, 47.8046, 12.9968, 1411, 0, 0, 0, 0, 157.0, mission=False))
    assert r["phase"] == "IDLE" and r["thr"] == 0.0, r

    # 1 跑道参考捕获（中性）
    r = ctrl.step(S(1, True, 47.8046, 12.9968, 1411, 0, 0, 0, 0, 157.0))
    assert r["phase"] == "TAKEOFF" and r["thr"] == 0.0, r
    phases.append(r["phase"])

    # 2 地面滑跑
    r = ctrl.step(S(2, True, 47.8046, 12.9968, 1411, 0, 45, 23, 0, 157.0))
    assert r["phase"] == "TAKEOFF" and r["thr"] == 1.0, r
    bounds(r); phases.append(r["phase"])

    # 3 离地 → 爬升
    r = ctrl.step(S(3, False, 47.8100, 12.9990, 1600, 190, 75, 38, 600, 160.0, theta=6.0))
    assert r["phase"] == "CLIMB", r
    bounds(r); phases.append(r["phase"])

    # 4 爬升到巡航高度 → 巡航
    r = ctrl.step(S(4, False, 47.9000, 13.2000, 6500, 5000, 110, 56, 0, 60.0, theta=2.0))
    assert r["phase"] == "CRUISE", r
    bounds(r); phases.append(r["phase"])

    # 5 靠近 LOWL → 下降/进近
    r = ctrl.step(S(5, False, 48.232529, 14.1500, 900, 300, 70, 36, -500, 86.9, theta=0.0))
    assert r["phase"] in ("DESCENT", "APPROACH"), r
    assert r["flap"] >= 0.3, ("flap not set in approach", r)
    bounds(r); phases.append(r["phase"])

    # 6 五边低空 → 拉平
    r = ctrl.step(S(6, False, 48.232529, 14.1670, 310, 15, 65, 33, -200, 86.9, theta=3.0))
    assert r["phase"] == "FLARE", r
    bounds(r); phases.append(r["phase"])

    # 7 接地 → 滑跑
    r = ctrl.step(S(7, True, 48.232529, 14.1670, 300, 0, 50, 26, 0, 86.9, theta=1.0))
    assert r["phase"] == "ROLLOUT", r
    bounds(r); phases.append(r["phase"])

    # 8 复飞：空中 GO_AROUND → 回到 CLIMB
    g = dict(S(8, False, 48.232529, 14.1670, 1500, 1000, 75, 38, 500, 86.9, theta=6.0))
    g["target"]["mode"] = "GO_AROUND"
    r = ctrl.step(g)
    assert r["phase"] == "CLIMB", ("go_around failed", r)
    bounds(r); phases.append(r["phase"])

    # 9 动态目标高度：alt_ft=8000 时，2000m 尚未到巡航 → 仍 CLIMB
    g = dict(S(9, False, 48.232529, 14.1670, 6562, 5000, 75, 38, 500, 86.9, theta=6.0))
    g["target"]["mode"] = "MISSION"; g["target"]["alt_ft"] = 8000
    r = ctrl.step(g)
    assert r["phase"] == "CLIMB", ("dynamic alt failed", r)

    # 10 动态目标高度：8202ft(2500m) 超过 8000ft 门限，且远离 LOWL → CRUISE
    g = dict(S(10, False, 47.9, 13.2, 8202, 5000, 75, 38, 0, 86.9, theta=2.0))
    g["target"]["mode"] = "MISSION"; g["target"]["alt_ft"] = 8000
    r = ctrl.step(g)
    assert r["phase"] == "CRUISE", ("dynamic alt cruise failed", r)

    # 11 发动机失效 → 最佳滑翔 ENG_OUT（油门 0）；巡航 104kt 应抬头减速
    g = dict(S(11, False, 47.9, 13.2, 6000, 4000, 104, 36, -300, 60.0, theta=0.0))
    g["faults"] = {"eng_fail": 6}
    r = ctrl.step(g)
    assert r["phase"] == "ENG_OUT" and r["thr"] == 0.0, ("eng_out failed", r)
    assert r["elev"] > 0, ("too fast should pitch up to bleed speed", r)
    bounds(r); phases.append(r["phase"])

    # 12 发动机失效且太慢(55kt) → 低头增速
    g = dict(S(12, False, 47.9, 13.2, 6000, 4000, 55, 36, -300, 60.0, theta=0.0))
    g["faults"] = {"eng_fail": 6}
    r = ctrl.step(g)
    assert r["elev"] < 0, ("too slow should pitch down to gain speed", r)
    bounds(r)

    print("TEST_REF_CONTROLLER OK — phases:", " -> ".join(phases))


if __name__ == "__main__":
    main()
