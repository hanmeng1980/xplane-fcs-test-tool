# -*- coding: utf-8 -*-
"""生成飞行测试报告的数据曲线（读 serve_log.csv，输出 report/charts/*.png）。"""
import csv
import math
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "report", "charts")
os.makedirs(OUT, exist_ok=True)

# 中文字体
FONT = None
for cand in [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\simhei.ttf"]:
    if os.path.exists(cand):
        FONT = cand
        break
if FONT:
    fp = font_manager.FontProperties(fname=FONT)
    plt.rcParams["font.family"] = fp.get_name()
    plt.rcParams["axes.unicode_minus"] = False

# LOWL 跑道 08 坐标（侧偏计算）
LOWL_LAT, LOWL_LON, LOWL_HDG = 48.232529, 14.167662, 86.90
D2R = math.pi / 180.0


def runway_xt(lat, lon):
    mlat, mlon = 111132.0, 111320.0 * math.cos(LOWL_LAT * D2R)
    east = (lon - LOWL_LON) * mlon
    north = (lat - LOWL_LAT) * mlat
    h = LOWL_HDG * D2R
    return east * math.cos(h) - north * math.sin(h)


def load(path):
    rows = []
    with open(path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            d = {}
            for k, v in r.items():
                try:
                    d[k] = float(v)
                except Exception:
                    d[k] = v if v not in ("", None) else 0.0
            rows.append(d)
    return rows


def main():
    d = load(os.path.join(BASE, "serve_log.csv"))
    t = [r["sim_t"] for r in d]
    alt = [r["alt_msl_ft"] for r in d]
    ias = [r["ias"] for r in d]
    vs = [r["vs"] for r in d]
    phi = [r["phi"] for r in d]
    theta = [r["theta"] for r in d]
    xt = [runway_xt(r["lat"], r["lon"]) for r in d]

    # 1. 高度剖面
    fig, ax = plt.subplots(figsize=(9, 4), dpi=110)
    ax.plot(t, alt, lw=1.2, color="#1f77b4")
    ax.set_xlabel("时间 sim_t (s)")
    ax.set_ylabel("气压高度 alt_msl (ft)")
    ax.set_title("高度剖面（LOWS → LOWL，巡航 6500 ft，巡航段注入风切变）")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "altitude.png"))
    plt.close(fig)

    # 2. 空速 + 垂直速度
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(9, 6), dpi=110, sharex=True)
    a1.plot(t, ias, lw=1.0, color="#2ca02c")
    a1.set_ylabel("指示空速 ias (kt)")
    a1.set_title("空速与垂直速度")
    a1.grid(alpha=0.3)
    a2.plot(t, vs, lw=1.0, color="#d62728")
    a2.set_ylabel("垂直速度 vs (fpm)")
    a2.set_xlabel("时间 sim_t (s)")
    a2.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "speed.png"))
    plt.close(fig)

    # 3. 姿态（坡度 + 俯仰）
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(9, 6), dpi=110, sharex=True)
    a1.plot(t, phi, lw=1.0, color="#9467bd")
    a1.set_ylabel("坡度 phi (deg)")
    a1.set_title("姿态")
    a1.grid(alpha=0.3)
    a2.plot(t, theta, lw=1.0, color="#8c564b")
    a2.set_ylabel("俯仰 theta (deg)")
    a2.set_xlabel("时间 sim_t (s)")
    a2.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "attitude.png"))
    plt.close(fig)

    # 4. 侧偏（相对 LOWL 08 跑道中心线）
    fig, ax = plt.subplots(figsize=(9, 4), dpi=110)
    ax.plot(t, xt, lw=1.0, color="#e377c2")
    ax.axhline(0, color="gray", lw=0.6)
    ax.set_xlabel("时间 sim_t (s)")
    ax.set_ylabel("侧偏 xt (m，正=右偏)")
    ax.set_title("进近段侧偏（相对 LOWL 08 中心线）")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "crosstrack.png"))
    plt.close(fig)

    print("charts written to", OUT)
    print("rows:", len(d), "sim_t range:", min(t), "->", max(t))


if __name__ == "__main__":
    main()
