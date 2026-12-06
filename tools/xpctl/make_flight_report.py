# -*- coding: utf-8 -*-
import csv, math, os, sys
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import Patch

BASE = os.path.dirname(os.path.abspath(__file__))
INFILE = sys.argv[1] if len(sys.argv) > 1 else "flight_log.csv"
OUTFILE = sys.argv[2] if len(sys.argv) > 2 else "two_airport_flight.png"
SUBTITLE = sys.argv[3] if len(sys.argv) > 3 else "50 Hz 闭环，实时约 28 分钟"
FONT = None
for cand in [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"]:
    if os.path.exists(cand):
        FONT = cand
        break
if FONT:
    fp = font_manager.FontProperties(fname=FONT)
    plt.rcParams["font.family"] = fp.get_name()
    plt.rcParams["axes.unicode_minus"] = False

rows = []
with open(os.path.join(BASE, INFILE), encoding="utf-8-sig") as f:
    for r in csv.DictReader(f):
        rows.append({k: float(v) for k, v in r.items()})

LOWL_LAT, LOWL_LON, LOWL_HDG = 48.232529, 14.167662, 86.90
t = [r["t"] / 1000.0 for r in rows]
dist = [r["dist_nm"] for r in rows]
alt = [r["alt_m"] for r in rows]
agl = [r["agl_m"] for r in rows]
ias = [r["ias"] for r in rows]
thr = [r["thr"] for r in rows]
xt = [r["xt_m"] for r in rows]
ph = [int(r["phase"]) for r in rows]

# reconstruct track for phase >= 3 (xt is LOWL-frame)
h = math.radians(LOWL_HDG)
lats, lons = [], []
for r in rows:
    if int(r["phase"]) < 3:
        continue
    along = -r["dist_nm"] * 1852.0
    x = r["xt_m"]
    east = along * math.sin(h) + x * math.cos(h)
    north = along * math.cos(h) - x * math.sin(h)
    lat = LOWL_LAT + north / 111132.0
    lon = LOWL_LON + east / (111320.0 * math.cos(math.radians(LOWL_LAT)))
    lats.append(lat)
    lons.append(lon)

fig = plt.figure(figsize=(13.5, 9.2))
gs = fig.add_gridspec(2, 2, height_ratios=[1.05, 1])

# (a) map
ax = fig.add_subplot(gs[0, 0])
ax.plot(lons, lats, color="#1f77b4", lw=2, label="飞行轨迹（巡航→下降→进近）")
ax.plot([12.9967], [47.8048], "o", color="#d62728", ms=9, label="LOWS 萨尔茨堡（起飞）")
ax.plot([LOWL_LON], [LOWL_LAT], "s", color="#2ca02c", ms=9, label="LOWL 林茨（降落）")
ax.plot([12.9967, lons[0]], [47.8048, lats[0]], ":", color="gray", lw=1)
ax.annotate("LOWS", (12.9967, 47.8048), textcoords="offset points", xytext=(6, -12), fontsize=9)
ax.annotate("LOWL 08", (LOWL_LON, LOWL_LAT), textcoords="offset points", xytext=(-55, 6), fontsize=9)
ax.set_xlabel("经度 (°E)")
ax.set_ylabel("纬度 (°N)")
ax.set_title("(a) LOWS → LOWL 地面航迹（约 54 NM）")
ax.grid(alpha=0.3)
ax.legend(fontsize=8, loc="upper left")
ax.set_aspect(1 / math.cos(math.radians(48.0)))

# (b) altitude profile vs distance
ax = fig.add_subplot(gs[0, 1])
ax.plot(dist, alt, color="#d62728", lw=2, label="实际高度 MSL")
dd = [x for x in dist]
path = [LOWL_LAT * 0 + 295.3 + 0.0524 * max(0.0, x * 1852.0) for x in dist]
ax.plot(dist, path, "--", color="#7f7f7f", lw=1.2, label="3° 下降剖面")
ax.axhline(295.3, color="#2ca02c", lw=0.8, ls=":")
ax.set_xlim(50, -0.6)
ax.set_xlabel("距 LOWL 08 入口距离 (NM)")
ax.set_ylabel("高度 (m MSL)")
ax.set_title("(b) 高度剖面：6500 ft 巡航 → 3° 下降")
ax.grid(alpha=0.3)
ax.legend(fontsize=8, loc="upper right")

# (c) IAS / throttle vs time with phase bands
ax = fig.add_subplot(gs[1, 0])
phase_names = {1: "滑跑", 2: "爬升", 3: "巡航", 4: "下降", 5: "进近", 6: "拉平", 7: "滑出"}
colors = {1: "#f2c14e", 2: "#9dd9a3", 3: "#9ecae1", 4: "#fdd0a2", 5: "#f4a6a6", 6: "#d9b3ff", 7: "#c7c7c7"}
start = 0
for p in range(1, 8):
    idx = [i for i, v in enumerate(ph) if v == p]
    if not idx:
        continue
    ax.axvspan(t[idx[0]], t[idx[-1]], color=colors[p], alpha=0.35, lw=0)
    ax.text((t[idx[0]] + t[idx[-1]]) / 2, 128, phase_names[p], ha="center", fontsize=7, color="#333333")
ax.plot(t, ias, color="#1f77b4", lw=1.8, label="IAS (kt)")
ax.set_ylim(0, 135)
ax.set_xlabel("时间 (s)")
ax.set_ylabel("IAS (kt)", color="#1f77b4")
ax2 = ax.twinx()
ax2.plot(t, [x * 100 for x in thr], color="#ff7f0e", lw=1.2, alpha=0.9, label="油门 (%)")
ax2.set_ylim(0, 110)
ax2.set_ylabel("油门 (%)", color="#ff7f0e")
ax.set_title("(c) 空速与油门（分段状态机）")
ax.grid(alpha=0.25)
lines = ax.get_legend_handles_labels()
lines2 = ax2.get_legend_handles_labels()
ax.legend(lines[0] + lines2[0], lines[1] + lines2[1], fontsize=8, loc="lower right")

# (d) approach cross-track
ax = fig.add_subplot(gs[1, 1])
sel = [i for i in range(len(rows)) if 0 <= dist[i] <= 10 and ph[i] >= 4]
ax.plot([dist[i] for i in sel], [xt[i] for i in sel], color="#2ca02c", lw=2, label="侧偏 (m)")
ax.axhline(0, color="gray", lw=0.8)
ax.axhline(22.5, color="red", ls=":", lw=1)
ax.axhline(-22.5, color="red", ls=":", lw=1)
ax.set_xlim(10, -0.6)
ax.set_ylim(-80, 1250)
ax.set_xlabel("距 LOWL 08 入口距离 (NM)")
ax.set_ylabel("侧偏 (m)")
ax.set_title("(d) 最后 10 NM 侧偏：2 NM 内收敛到 <10 m（红线 = 跑道半宽）")
ax.grid(alpha=0.3)
ax.legend(fontsize=8, loc="lower left")

fig.suptitle("C172 自动转场：LOWS 15 起飞 → LOWL 08 降落（" + SUBTITLE + "）", fontsize=13)
fig.tight_layout(rect=[0, 0, 1, 0.96])
fig.savefig(os.path.join(BASE, OUTFILE), dpi=150)
print("saved", OUTFILE)
