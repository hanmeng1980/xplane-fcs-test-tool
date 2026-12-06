#!/usr/bin/env python3
"""ref_controller.py —— 外部参考控制器（X-Plane 12 飞控验证测试工具 V1，黄金基线）。

把原 xpctl.cs 的 Nav() 内环控制律移植为外部 UDP 进程：
  · 收 State：127.0.0.1:8092（xpctl 每 20 ms 推）
  · 回 Controls：127.0.0.1:8091（含 phase 上报，xpctl 据此发 PHASE 事件）

任务：LOWS 15 起飞 → 爬升 6500 ft → 巡航 → 下降 → 进近 LOWL 08 → 拉平 → 滑跑停住。
单位与 xpctl BuildState 一致（ft/kt/fpm/deg），内部几何用米。契约 F:/模拟飞行/contract/README.md §6。
"""
import json
import math
import socket

STATE_ADDR = ("127.0.0.1", 8092)
CTRL_ADDR = ("127.0.0.1", 8091)

D2R = math.pi / 180.0
LOWL_LAT = 48.232529
LOWL_LON = 14.167662
LOWL_ELEV = 295.3      # m MSL
LOWL_HDG = 86.90       # deg
CRUISE_M = 1981.2      # 6500 ft MSL
KT2MS = 0.514444


def num(v, d=0.0):
    return d if v is None else float(v)


def wrap180(d):
    while d > 180:
        d -= 360
    while d < -180:
        d += 360
    return d


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def bearing(lat1, lon1, lat2, lon2):
    p1, p2 = lat1 * D2R, lat2 * D2R
    dl = (lon2 - lon1) * D2R
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.atan2(y, x) / D2R + 360.0) % 360.0


def dest_point(lat, lon, brg, dist_m):
    R = 6371000.0
    br = brg * D2R
    p1, l1 = lat * D2R, lon * D2R
    p2 = math.asin(math.sin(p1) * math.cos(dist_m / R) + math.cos(p1) * math.sin(dist_m / R) * math.cos(br))
    l2 = l1 + math.atan2(math.sin(br) * math.sin(dist_m / R) * math.cos(p1), math.cos(dist_m / R) - math.sin(p1) * math.sin(p2))
    return p2 / D2R, l2 / D2R


def line_offset(lat, lon, lat0, lon0, course):
    m_per_deg_lat = 111132.0
    m_per_deg_lon = 111320.0 * math.cos(lat0 * D2R)
    east = (lon - lon0) * m_per_deg_lon
    north = (lat - lat0) * m_per_deg_lat
    h = course * D2R
    along = east * math.sin(h) + north * math.cos(h)
    xt = east * math.cos(h) - north * math.sin(h)
    return along, xt


def runway_offset(lat, lon):
    return line_offset(lat, lon, LOWL_LAT, LOWL_LON, LOWL_HDG)


IAF_LAT, IAF_LON = dest_point(LOWL_LAT, LOWL_LON, LOWL_HDG + 180.0, 15 * 1852.0)


class Controller:
    def __init__(self):
        self.ref = None
        self.phase = 1
        self.last_he = 0.0
        self.spd_int = 0.0
        self.crab_f = 0.0
        self.crab_to = 0.0
        self.touched = False
        self.flare_latched = False
        self.flaps_set = False
        self.flap_cmd = 0.0
        self.last_mode = "MISSION"

    def step(self, s):
        """每帧处理：读状态 → 阶段迁移 → 横/纵向控制 → 返回控制量。"""
        # 等待编排层下发 mission 再起飞（否则 idle）
        if not s.get("mission"):
            return {"ail": 0, "elev": 0, "rud": 0, "thr": 0, "flap": 0, "gear": 1, "brake": 0, "phase": "IDLE"}

        att = s.get("att") or {}
        pos = s.get("pos") or {}
        vel = s.get("vel") or {}
        nav = s.get("nav") or {}

        lat = pos.get("lat")
        lon = pos.get("lon")
        elev_m = num(pos.get("alt_msl_ft")) * 0.3048
        radio_ft = pos.get("agl_ft")
        psi = num(att.get("psi"))
        theta = num(att.get("theta"))
        phi = num(att.get("phi"))
        p_dot = num(att.get("p"))
        q_dot = num(att.get("q"))
        r_dot = num(att.get("r"))
        ias = num(vel.get("ias_kt"))
        gs_ms = num(vel.get("gs_kt")) * KT2MS
        vs = num(vel.get("vs_fpm"))
        hpath = nav.get("track_deg")
        hpath = psi if hpath is None else float(hpath)
        ground = bool(s.get("on_ground", True))

        # 发动机失效：转最佳滑翔（65kt、改平、保持航向），不再按阶段机爬升/保高度
        if (s.get("faults") or {}).get("eng_fail", 0) != 0 and not ground:
            # 速度→俯仰目标（快→抬头减速，慢→低头增速），-3° 为最佳滑翔配平姿态
            pitch_target = clamp(-3.0 + 0.8 * (ias - 65.0), -8.0, 6.0)
            pitch = clamp(0.18 * (pitch_target - theta) - 0.03 * q_dot, -0.8, 0.8)
            roll = clamp(-0.5 * phi - 0.025 * p_dot, -0.7, 0.7)
            he = wrap180(LOWL_HDG - psi)
            rud = clamp(0.12 * he - 0.03 * r_dot, -0.5, 0.5)
            return {"ail": roll, "elev": pitch, "rud": rud, "thr": 0.0,
                    "flap": self.flap_cmd, "gear": 1, "brake": 0.0, "phase": "ENG_OUT"}

        crab = wrap180(psi - hpath)
        self.crab_f = 0.92 * self.crab_f + 0.08 * crab

        agl_m = elev_m - LOWL_ELEV
        if radio_ft is not None and 1 < float(radio_ft) < 3000:
            agl_m = float(radio_ft) / 3.28084

        # 捕获跑道参考（首帧有效位置）
        if self.ref is None:
            if lat is not None and lon is not None:
                self.ref = (lat, lon, psi, bearing(lat, lon, IAF_LAT, IAF_LON))
            return {"ail": 0, "elev": 0, "rud": 0, "thr": 0, "flap": 0, "gear": 1, "brake": 0, "phase": "TAKEOFF"}

        lat0, lon0, psi0, course = self.ref
        _, xt0 = line_offset(lat, lon, lat0, lon0, psi0)
        _, xt_c = line_offset(lat, lon, lat0, lon0, course)
        along_r, xt_r = runway_offset(lat, lon)
        dist = -along_r
        dist_nm = dist / 1852.0
        dt = 0.02  # 50 Hz

        # 编排层指令：中止 / 复飞 / 动态目标
        tgt = s.get("target") or {}
        mode = tgt.get("mode", "MISSION")
        cruise_m = num(tgt.get("alt_ft"), 6500.0) * 0.3048
        spd_t = num(tgt.get("spd_kt"), 110.0)
        if mode == "ABORT":
            return {"ail": 0, "elev": 0, "rud": 0, "thr": 0, "flap": 0, "gear": 1, "brake": 1, "phase": "ABORT"}
        if mode == "GO_AROUND" and self.last_mode != "GO_AROUND" and not ground:
            self.phase = 2
            self.flare_latched = False
            self.touched = False
            self.flaps_set = False
            self.flap_cmd = 0.0
        self.last_mode = mode

        # 阶段迁移：1=TAKEOFF 2=CLIMB 3=CRUISE 4=DESCENT 5=APPROACH 6=FLARE 7=ROLLOUT
        if self.phase == 1 and not ground:
            self.phase = 2
        if self.phase == 2 and elev_m >= cruise_m - 30:
            self.phase = 3
        if self.phase == 3 and dist_nm < 18.5:
            self.phase = 4
        if self.phase == 4 and dist_nm < 10.0:
            self.phase = 5
        if self.phase == 5 and agl_m < 10.0:
            self.flare_latched = True
            self.phase = 6
        if self.phase == 6 and ground:
            self.crab_to = self.crab_f
            self.touched = True
            self.phase = 7

        hdg_cmd = psi0
        pitch = 0.0
        roll = 0.0
        rud = 0.0
        thr = 1.0
        brake = 0.0

        # ---- 横向 ----
        if self.phase == 1:
            he = wrap180(psi - psi0)
            he_dot = (he - self.last_he) / dt
            self.last_he = he
            rud = clamp(-(0.070 * he + 0.045 * xt0 + 0.040 * he_dot) + 0.25 * clamp(1.0 - ias / 12.0, 0, 1), -0.6, 0.6)
            hdg_cmd = psi0
        elif self.phase == 2:
            if agl_m > 80:
                hdg_cmd = course - clamp(math.atan2(xt_c, 1200.0) / D2R, -35, 35) + clamp(self.crab_f, -12, 12)
            else:
                hdg_cmd = psi0
            rud = 0.0
        elif self.phase <= 4:
            if dist_nm > 18.5:
                hdg_cmd = course - clamp(math.atan2(xt_c, 1200.0) / D2R, -35, 35) + clamp(self.crab_f, -12, 12)
            else:
                hdg_cmd = LOWL_HDG - clamp(math.atan2(xt_r, max(180.0, 0.20 * max(100.0, dist))) / D2R, -28, 28) + clamp(self.crab_f, -12, 12)
        elif self.phase <= 6:
            hdg_cmd = LOWL_HDG - clamp(math.atan2(xt_r, max(180.0, 0.20 * max(100.0, dist))) / D2R, -28, 28) + clamp(self.crab_f, -12, 12)

        if 2 <= self.phase <= 6:
            he = wrap180(hdg_cmd - psi)
            max_bank = 20 if self.phase in (2, 3) else 15
            phi_cmd = clamp(1.5 * he, -max_bank, max_bank)
            roll = clamp(0.06 * (phi_cmd - phi) - 0.025 * p_dot, -0.7, 0.7)
            rud = clamp(0.004 * phi_cmd - 0.03 * r_dot, -0.3, 0.3)
        elif self.phase == 7:
            roll = 0.0

        # ---- 纵向 / 油门 ----
        if self.phase == 1:
            pitch_target = 0.0
            if ias >= 52:
                pitch_target = clamp((ias - 52) * 0.8, 0, 8)
            pitch = clamp(0.18 * (pitch_target - theta) - 0.03 * q_dot, -0.8, 0.8)
            thr = 1.0
        elif self.phase == 2:
            pitch_target = clamp(9.0 - 0.10 * (ias - 75.0), 4.0, 12.0)
            pitch = clamp(0.18 * (pitch_target - theta) - 0.03 * q_dot, -0.8, 0.8)
            thr = 1.0
        elif self.phase == 3:
            alt_err_ft = (cruise_m - elev_m) * 3.28084
            pitch_target = clamp(2.5 + 0.020 * alt_err_ft - 0.003 * vs, -3.0, 8.0)
            pitch = clamp(0.18 * (pitch_target - theta) - 0.03 * q_dot, -0.8, 0.8)
            spd_err = spd_t - ias
            self.spd_int = clamp(self.spd_int + spd_err * dt, -100, 100)
            thr = clamp(0.50 + 0.018 * spd_err + 0.003 * self.spd_int, 0.0, 1.0)
        elif self.phase == 4:
            alt_target = min(cruise_m, LOWL_ELEV + 0.0524 * max(0.0, dist))
            alt_err_ft = (alt_target - elev_m) * 3.28084
            vs_cmd = -0.0524 * gs_ms * 196.85
            pitch_target = clamp(2.0 + 0.03 * alt_err_ft + 0.004 * (vs_cmd - vs), -6.0, 10.0)
            pitch = clamp(0.18 * (pitch_target - theta) - 0.03 * q_dot, -0.8, 0.8)
            spd_err = 95.0 - ias
            self.spd_int = clamp(self.spd_int + spd_err * dt, -100, 100)
            thr = clamp(0.45 + 0.018 * spd_err + 0.003 * self.spd_int, 0.0, 1.0)
        elif self.phase == 5:
            alt_target = LOWL_ELEV + 0.0524 * max(0.0, dist)
            alt_err_ft = (alt_target - elev_m) * 3.28084
            vs_cmd = -0.0524 * gs_ms * 196.85
            pitch_target = clamp(2.0 + 0.03 * alt_err_ft + 0.004 * (vs_cmd - vs), -6.0, 10.0)
            pitch = clamp(0.18 * (pitch_target - theta) - 0.03 * q_dot, -0.8, 0.8)
            spd_err = 70.0 - ias
            self.spd_int = clamp(self.spd_int + spd_err * dt, -100, 100)
            thr = clamp(0.42 + 0.020 * spd_err + 0.004 * self.spd_int, 0.0, 1.0)
            if not self.flaps_set:
                self.flap_cmd = 0.33
                self.flaps_set = True
        elif self.phase == 6:
            thr = 0.0
            pitch_target = 4.0 if agl_m > 1.5 else 2.5
            if vs > 150:
                pitch_target = 1.0
            pitch = clamp(0.18 * (pitch_target - theta) - 0.03 * q_dot, -0.8, 0.8)
        elif self.phase == 7:
            thr = 0.0
            hdg_cmd = LOWL_HDG + clamp(0.3 * self.crab_to, -3, 3)
            he = wrap180(hdg_cmd - psi)
            rud = clamp(0.15 * he - 0.10 * xt_r, -0.7, 0.7)
            pitch = clamp(-0.15 * theta - 0.02 * q_dot, -0.6, 0.6)
            gs_kt = gs_ms * 1.94384
            brake = clamp((gs_kt - 5.0) / 60.0, 0, 0.7)

        phase_name = {1: "TAKEOFF", 2: "CLIMB", 3: "CRUISE", 4: "DESCENT",
                      5: "APPROACH", 6: "FLARE", 7: "ROLLOUT"}[self.phase]
        return {"ail": round(roll, 4), "elev": round(pitch, 4), "rud": round(rud, 4),
                "thr": round(thr, 4), "flap": round(self.flap_cmd, 4), "gear": 1,
                "brake": round(brake, 4), "phase": phase_name}


def main():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(STATE_ADDR)
    sock.settimeout(0.5)
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    out.sendto(json.dumps({"t": "hello", "recv_port": 8092}).encode("utf-8"), CTRL_ADDR)

    ctrl = Controller()
    buf = b""
    while True:
        try:
            data, _ = sock.recvfrom(65536)
        except socket.timeout:
            continue
        buf += data
        lines = buf.split(b"\n")
        buf = lines.pop()
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                s = json.loads(line)
            except Exception:
                continue
            if s.get("t") != "state":
                continue
            c = ctrl.step(s)
            c["t"] = "ctrl"
            c["seq"] = s.get("seq", 0)
            out.sendto(json.dumps(c).encode("utf-8"), CTRL_ADDR)


if __name__ == "__main__":
    main()
