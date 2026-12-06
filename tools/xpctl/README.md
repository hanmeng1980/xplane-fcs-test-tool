# X-Plane 12 飞控验证测试工具 V1 —— xpctl（IO 基座）

单文件 C#（.NET Framework 4.8），通过 UDP RREF/DREF 读取状态、写入模拟摇杆轴，用本地 Web API（8086）做飞行初始化。

## 用法

```powershell
cd F:\模拟飞行\tools\xpctl

.\xpctl.exe state      # 读 UDP 遥测（不改变状态）
.\xpctl.exe watch 10   # 连续 10 秒打印 lat/lon/psi/ias/油门/转速/刹车
.\xpctl.exe reset      # 通过 Web API v3 复位到 LOWS 15，等待加载完成
.\xpctl.exe latency    # 测 DREF 指令 → 舵面 >1° 的延时，写 latency.csv
.\xpctl.exe takeoff    # 自动起飞 → 爬升 → 1000 ft 改平保持；写 takeoff_log.csv
.\xpctl.exe land       # LOWL 08 三海里进近 → 拉平 → 着陆；写 land_log.csv
.\xpctl.exe nav 2      # 完整转场 LOWS 15 → LOWL 08；2 倍巡航加速；写 flight_log.csv
.\xpctl.exe steer      # 地面转向测试（低速，较危险，仅供调试）
.\xpctl.exe air        # 空中方向舵符号/权限测试
```

> 天气写在 `StartRunwayFlight()` / `StartAirFlightAt()` 的 JSON 里：当前为 12 kt/120° 阵风 5、3000 ft 16 kt、6500 ft 20 kt、降雨 0.4、能见度 8 km、湿跑道。改回晴好天气就把 `wind`/`clouds` 清空、`precipitation_ratio` 设 0、`terrain_state` 设 `dry`。

编译：

```powershell
$csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$ref = "C:\Program Files (x86)\Reference Assemblies\Microsoft\Framework\.NETFramework\v4.8"
& $csc /nologo /optimize+ /out:xpctl.exe /r:"$ref\System.Net.Http.dll" xpctl.cs
```

## 协议要点

- RREF 订阅包 413 字节：`"RREF" 0x00 int32 freq int32 index char[400]`（名字定长 400，补 0）。
- RREF 回包：`"RREF" 0x00` + 重复 `int32 index, float value`。
- DREF 写包 509 字节：`"DREF" 0x00 float value name 0x00 ... 补 0 到 509`。
- 数组元素用 `name[0]`。

## 控制思路

`override_joystick=1` → 每 20 ms 写 `yoke_heading_ratio`（方向舵）、`yoke_pitch_ratio`（升降舵）、`yoke_roll_ratio`（副翼）、`throttle_ratio[0]`。

- 横向：航路用 L1（航线侧偏），五边用跑道延长线 L1；侧风时用 `hpath` 地速航迹做偏流前馈 `crab = ψ − hpath`；接地后回舵、按侧偏修正。
- 纵向：爬升按空速定俯仰；巡航/下降/进近按 3° 剖面和高度误差定俯仰；油门 PI 保持目标空速（110/95/70 kt）。
- 阶段：滑跑 → 抬轮（52 kt）→ 爬升 → 巡航 6500 ft → 下降 → 五边 → 拉平 → 滑跑停车。

详见仓库根目录 `REPORT.md`。
