# 路线 A 规划：LLM 高层决策 + 50 Hz 低层控制

> 目标：让 Claude/GPT/本地模型通过工具"决定去哪、多高、多快、何时进近"，由我们已有的 `xpctl` 以 50 Hz 执行舵面/油门。
> 定位：LLM 不碰内环；安全层在 `xpctl`，LLM 的指令必须经过校验和限幅。

---

## 1. 目标与非目标

### 目标
1. LLM 能读取完整飞行状态，发出**高层指令**（起飞、爬升、航向、高度、速度、航点、进近、着陆、复飞、中止）。
2. `xpctl` 以 20 ms 周期执行，**LLM 调用不阻塞控制回路**。
3. 完成一条演示航线：**LOWS 15 起飞 → 6500 ft 巡航 → LOWL 08 进近着陆**（可带侧风/降雨）。
4. 关键指标：控制周期 p95 ≤ 25 ms；着陆侧偏 |xt| ≤ 10 m；非法/超限指令 100% 拒绝；LLM 断线有安全兜底。

### 非目标（本轮不做）
- 不让 LLM 直接写 `yoke_*`、`throttle` 等 dataref；
- 不做 50 ms 内的 LLM 推理；
- 不做语音 ATC 通话（可后续接 `proatc` / `xplane-virtual-atc`）；
- 不做多机/ATC 交通。

---

## 2. 总体架构

```
┌────────────────────┐   MCP 或 HTTP    ┌─────────────────────────┐   50 Hz UDP    ┌───────────┐
│ LLM Agent          │ ───────────────▶ │ xpctl serve             │ ─────────────▶ │ X-Plane 12│
│ Claude/GPT/Ollama  │ ◀─────────────── │ C#：模式机 + 控制律 + 安全层 │ ◀───────────── │ RREF/DREF │
└────────────────────┘   状态 JSON       └─────────────────────────┘   20 ms 周期     └───────────┘
        │                                          │
        │ 工具：get_state / command / set_target    │ 审计日志：command_log.csv
        └──────────────────────────────────────────┘
```

三层职责：

| 层 | 负责 | 时间尺度 |
|---|---|---|
| LLM Agent | 选机场/跑道、定高度/速度、决定何时下降/进近、处理异常 | 1–5 s |
| `xpctl serve` | 模式机、L1/速度/姿态控制、限幅、失效保护 | 20 ms |
| X-Plane 12 | 飞行动力学、天气、碰撞 | 13–14 ms/帧 |

---

## 3. 接口设计

### 3.1 状态：`GET /state`

```json
{
  "phase": "CRUISE",
  "lat": 47.8123, "lon": 13.2456,
  "alt_msl_ft": 6512, "agl_ft": 4820,
  "ias_kt": 104, "gs_kt": 112,
  "heading_deg": 61.2, "track_deg": 58.0,
  "vs_fpm": -3, "bank_deg": 1.2, "pitch_deg": -1.0,
  "on_ground": false,
  "throttle": 0.91, "flaps": 0.0,
  "wind_kt": 12, "wind_dir_deg": 120,
  "target": { "mode": "GOTO", "alt_ft": 6500, "speed_kt": 110, "waypoint": "LOWL" },
  "dist_to_dest_nm": 38.5,
  "fuel_kg": 90.0,
  "loop_ms": 20.0, "age_ms": 6.0
}
```

### 3.2 指令：`POST /command`

| type | 参数 | 说明 |
|---|---|---|
| `takeoff` | `airport`, `runway` | 复位到跑道、松刹车、全油门、抬轮 |
| `climb` | `alt_ft`, `speed_kt` | 爬升并保持 |
| `goto` | `lat`, `lon` 或 `waypoint`, `alt_ft`, `speed_kt` | L1 飞向航点 |
| `hold` | `alt_ft`, `heading_deg`, `speed_kt` | 平飞保持 |
| `descend` | `alt_ft`, `vs_fpm`, `speed_kt` | 定下降率 |
| `approach` | `airport`, `runway`, `ias_kt` | 切入五边、3° 剖面 |
| `land` | — | 拉平、接地、刹车 |
| `go_around` | `alt_ft` | 复飞 |
| `abort` | — | 收油门、最大刹车/改平 |
| `set_target` | 任意子集 | 增量改目标（不换模式） |

示例：

```json
{"type":"goto","waypoint":"LOWL","alt_ft":6500,"speed_kt":110}
{"type":"approach","airport":"LOWL","runway":"08","ias_kt":70}
{"type":"set_target","alt_ft":7000}
```

### 3.3 模式与合法迁移

```
IDLE → TAKEOFF → CLIMB → CRUISE ⇄ HOLD
                         ↓
                      DESCENT → APPROACH → FLARE → ROLLOUT → DONE
                         ↓            ↓
                      GO_AROUND ←─────┘
任意 → ABORT（最高优先级）
```

- 非法迁移（如地面直接 `approach`）返回 `409 + reason`；
- 所有指令带 `id` 和 `ts`，`xpctl` 记录审计日志。

### 3.4 MCP 工具（可选层）

| 工具 | 作用 |
|---|---|
| `get_state()` | 返回上面的 JSON |
| `send_command(type, params)` | 发高层指令 |
| `set_target(field, value)` | 改单个目标 |
| `get_airport(icao)` | 跑道/标高/频率（读 apt.dat 缓存） |
| `get_weather()` | 风/雨/能见度 |
| `get_limits()` | 当前安全包线（给 LLM 的硬约束） |

> 也可以不用 MCP：Python Agent 直接 HTTP 调 `/state`、`/command`，更简单。MCP 的优点是 Claude Desktop/Code 可以直接用。

---

## 4. 低层改造（`xpctl.cs`）

### 4.1 新增 `serve` 模式
- `HttpListener` 监听 `127.0.0.1:8090`（只本机）；
- 两个线程：
  - **控制线程**：现有 50 Hz 循环，读 `CommandState`，跑模式机；
  - **HTTP 线程**：处理 `/state`、`/command`、`/health`，只改 `CommandState`（加锁）。
- 复用现有代码：
  - `Takeoff()` → `TAKEOFF` 模式；
  - `Nav()` 的 L1/速度 PI/3° 剖面 → `CLIMB/CRUISE/DESCENT/APPROACH`；
  - `RunApproach()` → `FLARE/ROLLOUT`。

### 4.2 安全层（优先于 LLM）
- **限幅**：高度 0–15,000 ft；IAS 50–130 kt；VS ±1,500 fpm；坡度 ±25°；航向 0–360。
- **拒绝**：地面发 `approach`、空中发 `takeoff`、目标机场不存在、超包线 → `409`。
- **失联兜底**：LLM 超过 120 s 无指令 → 保持当前目标；超过 300 s → `HOLD`（平飞）；关键阶段（<500 ft AGL）→ 不允许无人值守。
- **异常**：失速/超速/偏出跑道 → 自动改出/中止，并上报 `event`。
- **审计**：`command_log.csv`（时间、来源、指令、结果）。

### 4.3 状态输出
- `/state` 由控制循环每 100 ms 更新一次快照（不阻塞 50 Hz）；
- 附带 `loop_ms`、`age_ms`、`events[]`，方便 LLM 判断链路健康。

---

## 5. LLM Agent 层

### 5.1 Provider 抽象
- `AnthropicProvider`（Claude）、`OpenAIProvider`、`OllamaProvider`（本地）；
- 统一接口 `chat(messages, tools) -> tool_calls`；
- 低成本模型做常规决策，复杂规划用强模型（可配置）。

### 5.2 System Prompt 要点
- 角色：C172 自动驾驶"机长"，只发高层指令；
- 硬约束：不得要求超包线；不得在 <500 ft AGL 做大幅机动；必须监控 `events`；
- 程序：起飞→爬升→巡航→下降→进近→着陆；侧风时按 `wind` 调整；
- 输出：只允许调用工具，不允许自由文本控制；
- 异常：失速/超速/偏航/断链 → `abort`/`go_around`。

### 5.3 Agent 循环
```
每 2 s：
  state = get_state()
  if state.events 有告警：优先处理
  decision = LLM(state, history, limits)
  if decision.tool_call: 执行；记录
  if 模式完成（如 CRUISE 到 18.5 NM）：LLM 决定下一步
```
- 绝不允许"控制器空档"：`xpctl` 始终在跑，LLM 只是改目标；
- LLM 超时/失败：沿用最后目标，不影响飞行。

### 5.4 可测试性
- **MockLLM**：用规则脚本模拟 LLM（起飞→爬升→巡航→进近→着陆），先验证 API/模式机；
- **Replay**：把 `flight_log.csv` 的状态回放给 Agent，离线测试决策；
- **真实 LLM**：最后接入，跑 3 个场景。

---

## 6. 分阶段计划

| 阶段 | 工作 | 交付物 | 预计 |
|---|---|---|---|
| **P0 设计冻结** | 确认接口/模式/安全包线/演示脚本 | 本规划 + 接口 schema | 0.5 天 |
| **P1 低层 API** | `xpctl serve`、`CommandState`、模式机、限幅、审计 | `xpctl.exe serve` 可用；curl 能读状态/发指令 | 1–1.5 天 |
| **P2 Agent + Mock** | Python Agent、工具封装、MockLLM 跑通全流程 | `pilot_agent.py`；MockLLM 完成 LOWS→LOWL | 1 天 |
| **P3 MCP + 真 LLM** | MCP server（可选）、Claude/GPT 接入、prompt 调优 | `xplane_mcp.py`；LLM 完成同一航线 | 0.5–1 天 |
| **P4 仿真验收** | 真机跑 3 场景（晴/侧风/断链）、延时/安全测试、图表 | 日志、图表、验收报告 | 1 天 |

**总计约 3–4 个工作日**（不含调试意外）。

### MVP（1 天版）
如果只想先看效果：只做 `serve` + `set_target` + Python 脚本"高层状态机"（不是 LLM），跑通 LOWS→LOWL；第二天再换成 LLM。这样风险最低，能先验证接口和安全层。

---

## 7. 测试与验收

### 功能
- [ ] `GET /state` 字段完整、数值合理；
- [ ] `POST /command` 各类型生效；
- [ ] 模式迁移正确，非法迁移被拒；
- [ ] LLM 完成 LOWS→LOWL 着陆，|xt| ≤ 10 m；
- [ ] 侧风 12 kt 场景仍能着陆。

### 性能
- [ ] 50 Hz 控制周期 p95 ≤ 25 ms（LLM 调用期间不掉）；
- [ ] `/state` 响应 < 10 ms；
- [ ] 指令到执行 < 100 ms（不含 LLM 推理）。

### 安全
- [ ] 超包线指令被限幅/拒绝；
- [ ] LLM 断链 120 s：保持目标；300 s：平飞；
- [ ] 失速/超速/偏出跑道触发自动改出；
- [ ] 审计日志完整。

---

## 8. 风险与对策

| 风险 | 对策 |
|---|---|
| LLM 延迟/幻觉 | 安全层权威；只允许工具调用；目标限幅；关键阶段禁止无人值守 |
| HTTP 线程与 50 Hz 线程竞争 | `lock` + 快照；HTTP 只改目标，不碰控制回路 |
| C# `HttpListener` 权限/端口 | 只绑 127.0.0.1:8090；防火墙放行；失败回退到 JSON 文件命令总线 |
| MCP 依赖/版本 | MCP 可选；Agent 直接 HTTP 也能跑 |
| LLM 成本 | 常规用便宜模型；复杂规划用强模型；本地 Ollama 备选 |
| XP12 版本变化 | 继续用名字解析 dataref；`/state` 做兼容层 |
| 演示失败 | MockLLM 兜底；保留手动接管开关 |

---

## 9. 需要拍板的选项

1. **LLM 提供方**：Claude API / OpenAI / 本地 Ollama / 先不接 LLM（Mock 脚本）？
2. **接入方式**：Python Agent 直接 HTTP，还是做 MCP server（Claude Desktop/Code 可直接用）？两者可并存。
3. **演示范围**：只做进近着陆，还是完整 LOWS→LOWL（起飞+航线+着陆）？
4. **自治等级**：LLM 可自主决定复飞/中止，还是必须人工确认？
5. **安全策略**：LLM 断链后"保持目标"还是"自动平飞/返航"？

---

## 10. 建议的默认选择（如果你不想逐项定）

- LLM：**Claude API**（已有工具调用生态），保留 Ollama 备份；
- 接入：**先 Python Agent 直连 HTTP**，P3 再加 MCP；
- 范围：**完整 LOWS→LOWL**（起飞+航线+着陆）；
- 自治：LLM 可自主 `go_around`/`abort`，但 `abort` 后必须人工/脚本确认才能再起飞；
- 断链：120 s 保持目标，300 s 自动 `HOLD`（平飞），不自动返航。

---

## 11. 搭建完成后的操作方式（使用手册预览）

### 11.1 一句话心智模型

> **你像跟副驾/签派员说话；LLM 负责"去哪、多高、多快、什么时候进近"；`xpctl` 负责"每秒 50 次打舵/加油门"；你随时可以接管。**

### 11.2 启动与停止（一次性）

```powershell
# 1. 启动 X-Plane（Steam）
Start-Process "steam://rungameid/2014780"

# 2. 启动 50 Hz 低层控制器（HTTP 8090）
cd F:\模拟飞行\tools\xpctl
.\xpctl.exe serve

# 3. 启动飞行代理（LLM 高层循环）
python pilot_agent.py --config agent.yaml
```

- `xpctl serve` 是常驻的，负责 UDP/控制/安全层；
- `pilot_agent` 是常驻的，每 2–5 s 读一次状态、必要时调 LLM、发一条高层指令；
- 用户通过 **DSH 聊天窗口**（或 agent 自带的 CLI/网页）下指令；
- 结束时说"结束飞行"，agent 让飞机平飞/停机，`xpctl serve` 保持待命。

### 11.3 一次完整飞行的时间线

```
用户：在 LOWS 15 起飞，飞 LOWL 08 降落，巡航 6500 英尺，侧风自己修。
  │
  ├─ Agent 读 /state + 天气 + 机场数据
  ├─ Agent 回读计划："LOWS 15 → LOWL 08，6500 ft，地面风 12 kt/120°，侧风约 6 kt"
  ├─ 用户："可以，开始"
  │
  ├─ Agent → xpctl：command(takeoff, LOWS 15)
  │     xpctl：松刹车、全油门、滑跑、52 kt 抬轮、爬升（20 ms 周期）
  ├─ Agent 每 2–5 s 播报："离地 60 kt" → "爬升 6500 ft" → "巡航 110 kt"
  │
  ├─ 距离 LOWL 18.5 NM：Agent → xpctl：command(goto/descend)
  ├─ 10 NM：Agent → xpctl：command(approach, LOWL 08, 70 kt)
  │     xpctl：切五边、3° 剖面、偏流修正、拉平、接地、刹车
  │
  └─ Agent："接地 51 kt，距入口 720 m，侧偏 1.5 m，已停住。"
```

### 11.4 三种操作姿势

| 姿势 | 用户做什么 | LLM 做什么 | 适合 |
|---|---|---|---|
| **全自动** | 说一句目标，然后看 | 自己规划、自己飞、自己处理侧风 | 演示、长航线 |
| **监督式** | 每个阶段点"确认" | 提议下一步，等确认再执行 | 学习、首次试飞 |
| **副驾式** | 自己键鼠飞 | 只读状态，报速度/高度/提醒 | 练手、带飞 |

切换只需要一句话："接下来每个阶段都问我" / "你自己决定" / "我来飞，你盯着"。

### 11.5 用户能说的指令（自然语言 → 工具）

| 你说 | Agent 调用 |
|---|---|
| "起飞" / "在 LOWS 15 起飞" | `takeoff(airport, runway)` |
| "爬到 8000" | `set_target(alt_ft=8000)` |
| "航向 090 飞 5 分钟" | `hold(heading=90, …)` |
| "飞林茨" / "去 LOWL" | `goto(waypoint=LOWL)` |
| "进近 08" | `approach(airport=LOWL, runway=08)` |
| "复飞" | `go_around()` |
| "收油门/减速到 90" | `set_target(speed_kt=90)` |
| "报告状态" | `get_state()` → 播报 |
| "我来" / "交给我" | `handover()`（释放 override，键鼠接管） |
| "暂停" / "平飞" | `hold()` |
| "结束飞行" | `land()` 或 `abort()` |

### 11.6 监控与日志

- **状态条**（聊天窗口/网页）：`phase | ALT | IAS | HDG | DIST | WIND | LOOP | EVENTS`；
- **日志**：`serve_log.csv`（20 ms 周期）、`command_log.csv`（谁在什么时候下了什么指令）、`agent.log`（LLM 决策）；
- **可选语音**：关键节点 TTS 播报（"离地"、"五边"、"接地"）；
- **记忆**：落地后 Agent 可把本次复盘写进 CCG（机场、天气、接地率、偏差），下次自动召回。

### 11.7 异常与接管

| 情况 | 行为 |
|---|---|
| LLM 超时/断网 | 120 s 保持当前目标；300 s 自动平飞；关键阶段（<500 ft）要求人工 |
| LLM 发了超包线指令 | `xpctl` 返回 409 + 原因；Agent 解释并改目标 |
| 失速/超速/偏出跑道 | `xpctl` 自动改出/中止，Agent 报告 |
| 用户说"我来" | `handover`：`override_joystick=0`，键鼠立即生效 |
| 用户说"复飞" | `go_around`：全油门、爬升、重新进近 |
| 飞机已经偏出跑道 | `abort`：收油门、最大刹车、停机 |

### 11.8 和现在的用法对比

| | 现在 | 路线 A 建成后 |
|---|---|---|
| 启动 | 命令行 `xpctl.exe nav 2` | 聊天说目标 |
| 航线 | 写死在源码里（LOWS→LOWL） | 任意机场/航点，LLM 规划 |
| 天气 | 源码里改 | Agent 读天气并自动修正 |
| 变更 | 改代码、重编译 | 一句话"改去 LOWI" |
| 监控 | 看 CSV/日志 | 聊天播报 + 状态条 |
| 权限 | 你/脚本 | 你 > 安全层 > LLM |
| 内环 | 50 Hz | 仍是 50 Hz，不变 |

### 11.9 一个真实的对话示例

> **你**：今天侧风大，帮我从萨尔茨堡飞林茨，注意侧风。
>
> **Agent**：收到。LOWS 15 → LOWL 08，巡航 6500 ft。地面风 12 kt/120°，侧风约 6 kt，我会用偏流修正；接地后按中心线回舵。现在开始。
>
> **Agent**：离地 60 kt，爬升中。
> **Agent**：6500 ft 巡航，110 kt，航向 061（偏流 +9°）。
> **Agent**：18 NM 切入五边，开始下降。
> **Agent**：五边 70 kt，侧偏 7 m，襟翼 10°。
> **Agent**：接地 51 kt，-404 fpm，距入口 722 m，侧偏 1.5 m。
> **Agent**：停住，距入口 852 m，侧偏 3.1 m。已把这次侧风着陆写入记忆。
>
> **你**：很好，下次试试雨更大一点。
>
> **Agent**：明白，下次把降雨调到 0.6、能见度 5 km，仍按安全包线执行。
