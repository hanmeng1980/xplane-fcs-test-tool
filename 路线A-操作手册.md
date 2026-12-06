# X-Plane 12 飞控验证测试工具 V1 —— 操作手册

> v1 代码已就绪并自测通过；剩下的是**运行时联调**，需启动 X-Plane +（可选）重载 DSH。

## 1. 已就绪

- `tools/xpctl/xpctl.exe`（`serve` 模式已编译：REST 8090 + UDP 8091/8092 + 看门狗 + 松手刹 + `serve_log.csv`）
- `tools/xpctl/ref_controller.py`（完整 mission：LOWS 15 → LOWL 08 全阶段，逻辑自测通过）
- `tools/xplane_mcp/xplane_mcp.py`（8 工具，端到端自测通过）
- `skills/xplane-pilot/SKILL.md`、`contract/`、`本机配置清单.md`
- DSH profile 已写入 `xplane-mcp` 行（YAML 已验证），**重载 DSH 后生效**

## 2. 启动顺序

```powershell
# 1. 启动 X-Plane（等它加载完）
Start-Process "steam://rungameid/2014780"

# 2. 确认 X-Plane Settings → Network → Web API(8086) / Accept incoming connections 已开

# 3. 启动 IO 基座（会复位到 LOWS 15、松手刹、override_joystick=1）
cd F:\模拟飞行\tools\xpctl
.\xpctl.exe serve          # 看到 "serve ready on 8090/8091/8092" 即就绪

# 4. 启动外部参考控制器（收 state@8092，回 controls@8091，自动飞 LOWS→LOWL）
python ref_controller.py
```

- `xpctl serve` 启动时会先 `StartRunwayFlight` + `WaitLoaded(90)`（首次加载可能 ~1 分钟）。
- `ref_controller.py` 用 DSH 自带 Python 跑（或用任意 Python 3）。

## 3. 验证里程碑

| # | 动作 | 期望 |
|---|---|---|
| M1 | `curl http://127.0.0.1:8090/health` | `{"ok":true,"schema_version":1}` |
| M2 | `curl http://127.0.0.1:8090/state` | 含 `phase`/`fps`/`xplane:"ready"` |
| M3 | 观察 `xpctl serve` 控制台 | 阶段 TAKEOFF→CLIMB→CRUISE→…→ROLLOUT |
| M4 | 观察 `serve_log.csv` | 50 Hz 记录，`ctrl_lost` 列恒 0 |
| M5 | 落地后 | `ref_controller` 无输出、`serve` 事件含 STOPPED |

## 4. DSH 一句话飞行（P4 验收）

DSH 重载后工具名 `mcp__xplane__*`。在聊天说：

> “在 LOWS 15 起飞，飞 LOWL 08 降落，巡航 6500 英尺，侧风自己修。”

Agent 会：`get_state`/`get_weather` → `start_mission(...)` → 循环 `wait_event` 汇报 → 落地写 CCG 复盘。

## 5. 干预（HTTP / MCP 通用）

| 意图 | HTTP `POST /command` | DSH 自然语言 |
|---|---|---|
| 复飞 | `{"type":"go_around"}` | “复飞” |
| 中止 | `{"type":"abort"}` | “中止”（需确认） |
| 平飞 | `{"type":"hold"}` | “暂停” |
| 人工接管 | `{"type":"handover","resume":false}` | “我来” |
| 恢复自动 | `{"type":"handover","resume":true}` | “你继续” |
| 改高度 | `{"type":"set_target","alt_ft":7000}` | “爬到 7000” |
| 复位 | `{"type":"reset"}` | “重新开始” |

## 6. 故障注入（v2）

HTTP `POST /fault` 或 DSH 工具 `mcp__xplane__inject_fault`：

| 故障 | type | dataref | value |
|---|---|---|---|
| 发动机失效 | `eng_fail` | `rel_bird_strike_eng1` | 6 失效 / 0 清除 |
| 副翼卡死 | `ail_jam` | `rel_ail_L/R_jam` | 同上 |
| 升降舵卡死 | `elv_jam` | `rel_elv_L/R_jam` | 同上 |
| 方向舵卡死 | `rud_jam` | `rel_rud_L/R_jam` | 同上 |
| 空速管堵塞 | `pitot_block` | `rel_pitot` | 同上 |
| 风切变 | `wind_shear` | `rel_wind_shear` | 同上 |
| 襟翼失效 | `flap_fail` | `rel_flap_act` | 同上 |

- 注入：`curl -X POST http://127.0.0.1:8090/fault -d "{\"type\":\"eng_fail\",\"value\":6}"`
- 清除：`value` 改 0；回读：`/state` 的 `faults` 字段。
- 带时序的用例（阶段/条件/延时触发）+ 判据：见 `run_testcase.py` 与《自然语言用例演示.md》。
- 坏控制律对照：`ref_controller_bad.py`（无失效处理）vs `ref_controller.py`（转最佳滑翔）。
- ⚠️ **XP12 故障 dataref 稳定性**（实测）：
  - `eng_fail`（`rel_bird_strike_eng1`）✅ 稳定，推荐用于真机回归；
  - `wind_shear`（`rel_wind_shear`）✅ 可用——控制律能穿越微下击暴流，但接地侧偏会恶化（实测 xt 143m）；
  - `pitot_block`（`rel_pitot`）⚠️ 空速永久冻结（`fix_all_systems` 清不掉，需重启 X-Plane）；
  - `ail_jam`（`rel_ail_L/R_jam`）❌ 导致 X-Plane 12 崩溃；
  - 其余（elv_jam/rud_jam/flap_fail）未充分验证，使用前先小规模试。
- serve 启动已自动清全部故障 dataref（防跨用例泄漏）。

## 7. 排查表

| 现象 | 原因/处理 |
|---|---|
| `curl` 连不上 8090 | xpctl serve 未起 / 端口被占 |
| `/state` 的 `xplane:"down"` | X-Plane 未起 / UDP 49000 未通 / RREF 未订阅 |
| 控制器收不到 State | ref_controller 未起 / 绑错 8092 |
| 看门狗 `ctrl_lost`=1 | 控制器掉线/超 250 ms；查 ref_controller 是否在跑 |
| MCP 工具报 `xpctl unreachable` | xpctl serve 未起 |
| `mcp__xplane__*` 不出现 | DSH 未重载；重启 DSH 后确认 |
| 中文乱码 | 确认 `PYTHONUTF8=1`（MCP 行已配） |
| fps < 20 | DEBUG 图形档没生效；切 1280×720/30fps |

## 8. 验收对照（contract §9）

- 全程起降不坠机、着陆 |xt| ≤ 10 m；
- 控制周期 p95 ≤ 25 ms（`serve_log.csv` 的 loop_ms）；
- DEBUG ≥ 30 fps / ACCEPT ≥ 60 fps；
- 非法指令 409；LLM 断链 120 s 保持目标 / 300 s 平飞。
