# -*- coding: utf-8 -*-
import csv, os, statistics
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager

BASE = os.path.dirname(os.path.abspath(__file__))
FONT = None
for cand in [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\simhei.ttf"]:
    if os.path.exists(cand):
        FONT = cand
        break
if FONT:
    fp = font_manager.FontProperties(fname=FONT)
    plt.rcParams["font.family"] = fp.get_name()
    plt.rcParams["axes.unicode_minus"] = False

def load(name):
    rows = []
    with open(os.path.join(BASE, name), encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            rows.append({k: float(v) if v not in ("", None) else 0.0 for k, v in r.items()})
    return rows

d = load("takeoff_log.csv")
lat = load("latency.csv")

t = [r["t_ms"] / 1000.0 for r in d]
ias = [r["ias"] for r in d]
alt_ft = [r["alt_agl"] * 3.28084 for r in d]
xt = [r["xt_m"] for r in d]
he = [r["he"] for r in d]
ong = [r["onground"] for r in d]
dt = [r["dt_ms"] for r in d]
age = [r["age_ms"] for r in d]

# first liftoff / level-off
t_lift = next((t[i] for i, v in enumerate(ong) if v < 0.5), None)
t_level = next((t[i] for i, r in enumerate(d) if int(r["phase"]) == 4), None)
# first time above 100 m for annotation
t_100 = next((t[i] for i, a in enumerate(alt_ft) if a > 100), None)

fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(11, 7.2), sharex=True,
                               gridspec_kw={"height_ratios": [1.15, 1]})
ax1.plot(t, ias, color="#1f77b4", lw=2, label="指示空速 IAS (kt)")
ax1.set_ylabel("IAS (kt)", color="#1f77b4")
ax1.tick_params(axis="y", labelcolor="#1f77b4")
ax1.grid(alpha=0.25)
ax1b = ax1.twinx()
ax1b.plot(t, alt_ft, color="#d62728", lw=2, label="离地高度 AGL (ft)")
ax1b.set_ylabel("高度 AGL (ft)", color="#d62728")
ax1b.tick_params(axis="y", labelcolor="#d62728")
lines1, labels1 = ax1.get_legend_handles_labels()
lines2, labels2 = ax1b.get_legend_handles_labels()
ax1.legend(lines1 + lines2, labels1 + labels2, loc="upper left", fontsize=9)
if t_lift is not None:
    ax1.axvline(t_lift, color="green", ls="--", lw=1)
    ax1.text(t_lift + 1.5, 12, "离地 %.1f kt" % ias[next(i for i, v in enumerate(ong) if v < 0.5)],
             color="green", fontsize=9)
if t_level is not None:
    ax1.axvline(t_level, color="purple", ls="--", lw=1)
    ax1.text(t_level + 1.5, 40, "改平 1000 ft", color="purple", fontsize=9)
ax1.set_title("C172 LOWS 15 自动起飞 → 爬升 → 1000 ft 改平保持（50 Hz 闭环）", fontsize=12)

ax2.axhline(0, color="gray", lw=0.8)
ax2.plot(t, xt, color="#2ca02c", lw=2, label="跑道中心线侧偏 (m)")
ax2.axhline(22.5, color="red", ls=":", lw=1)
ax2.axhline(-22.5, color="red", ls=":", lw=1)
ax2.set_ylabel("侧偏 (m)", color="#2ca02c")
ax2.tick_params(axis="y", labelcolor="#2ca02c")
ax2.grid(alpha=0.25)
ax2b = ax2.twinx()
ax2b.plot(t, he, color="#ff7f0e", lw=1.6, label="航向偏差 (deg)")
ax2b.set_ylabel("航向偏差 (°)", color="#ff7f0e")
ax2b.tick_params(axis="y", labelcolor="#ff7f0e")
lines1, labels1 = ax2.get_legend_handles_labels()
lines2, labels2 = ax2b.get_legend_handles_labels()
ax2.legend(lines1 + lines2, labels1 + labels2, loc="upper left", fontsize=9)
ax2.set_xlabel("时间 (s)")
ax2.set_title("滑跑段侧偏始终 < 4 m（红虚线为 45 m 跑道半宽；空中最大 11 m）", fontsize=11)
fig.tight_layout()
fig.savefig(os.path.join(BASE, "flight_profile.png"), dpi=150)

# timing figure
fig2, (ax3, ax4) = plt.subplots(1, 2, figsize=(11, 3.9))
ax3.hist(dt, bins=40, color="#4c72b0", edgecolor="white")
med = statistics.median(dt)
p95 = sorted(dt)[int(len(dt) * 0.95)]
ax3.axvline(med, color="red", ls="--", lw=1.2, label="中位数 %.1f ms" % med)
ax3.axvline(p95, color="orange", ls="--", lw=1.2, label="p95 %.1f ms" % p95)
ax3.set_xlabel("控制周期 dt (ms)")
ax3.set_ylabel("次数")
ax3.set_title("闭环控制周期（目标 20 ms / 50 Hz）")
ax3.legend(fontsize=8)
ax3.grid(alpha=0.25)

latms = [r["latency_ms"] for r in lat]
ax4.hist(latms, bins=12, color="#dd8452", edgecolor="white")
med2 = statistics.median(latms)
p952 = sorted(latms)[int(len(latms) * 0.95)]
ax4.axvline(med2, color="red", ls="--", lw=1.2, label="中位数 %.1f ms" % med2)
ax4.axvline(p952, color="orange", ls="--", lw=1.2, label="p95 %.1f ms" % p952)
ax4.axvline(50, color="black", ls=":", lw=1, label="50 ms 目标线")
ax4.set_xlabel("DREF 指令 → 舵面偏转 >1° (ms)")
ax4.set_ylabel("次数")
ax4.set_title("指令-响应延时（25 次阶跃）")
ax4.legend(fontsize=8)
ax4.grid(alpha=0.25)
fig2.tight_layout()
fig2.savefig(os.path.join(BASE, "timing.png"), dpi=150)

print("dt p50=%.1f p95=%.1f max=%.1f" % (med, p95, max(dt)))
print("age p50=%.1f p95=%.1f" % (statistics.median(age), sorted(age)[int(len(age) * 0.95)]))
print("lat p50=%.1f p95=%.1f max=%.1f" % (med2, p952, max(latms)))
print("ground max |xt| = %.2f m" % max(abs(r["xt_m"]) for r in d if r["onground"] > 0.5))
print("air max |xt| = %.2f m" % max(abs(r["xt_m"]) for r in d if r["onground"] < 0.5))
print("liftoff t=%.2f s ias=%.1f kt" % (t_lift, ias[next(i for i, v in enumerate(ong) if v < 0.5)]))
if t_level is not None:
    lv = [r for r in d if int(r["phase"]) == 4]
    print("level alt ft: %.0f..%.0f" % (min(r["alt_agl"] for r in lv) * 3.28084, max(r["alt_agl"] for r in lv) * 3.28084))
print("saved: flight_profile.png timing.png")
