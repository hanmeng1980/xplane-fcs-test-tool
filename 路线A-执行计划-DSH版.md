# 路线 A 执行计划（DSH + DeepSeek 在线版）

> 版本：v1.0（2026-12-05）
> 约束：**只用 DeepSeek Harness（DSH）调用 DeepSeek 在线模型**（`deepseek-flash` / `deepseek-v4-pro`，走 `deepseek-account`），不接本地模型、不接 Ollama、不单独申请 API Key、不做离线推理。
> 状态：**仅规划，未开始实现**。确认后按阶段执行。

---

## 1. 最终形态（建成后）

```
┌──────────────────────────── DSH Web GUI（你在这里说话） ────────────────────────────┐
│  你："在 LOWS 15 起飞，飞 LOWL 08 降落，6500 英尺，侧风自己修"                          │
│                                                                                      │
│  DSH Agent（deepseek-flash，在线）                                                    │
│    │  工具调用（MCP，stdio）                                                          │
│    ▼                                                                                 │
│  xplane_mcp.py（本地 MCP server，无 LLM，只做协议转换）                                │
│    │  HTTP 127.0.0.1:8090                                                            │
│    ▼                                                                                 │
│  xpctl serve（C#，50 Hz 内环 + 模式机 + 安全层 + 事件队列）                             │
│    │  UDP RREF/DREF                                                                  │
│    ▼                                                                                 │
│  X-Plane 12                                                                          │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

- **DSH 是唯一的 Agent harness**，模型是 DeepSeek 在线模型；不引入第二个 LLM 客户端。
- **xpctl 是唯一的执行器**：LLM 只发“任务/目标/干预”，不碰舵面。
- **飞行可以脱离 DSH 继续**：任务启动后由 xpctl 自主执行；DSH 断线/切走不影响飞行，回来用 `get_events` 补课。
- 权限顺序：**你 > xpctl 安全层 > LLM**。

---

## 2. 组件与职责

| 组件 | 语言/位置 | 职责 | 是否调用 LLM |
|---|---|---|---|
| `xpctl serve` | C#，`tools/xpctl/xpctl.cs` | 50 Hz 控制、模式机、任务执行、安全限幅、事件队列、日志 | 否 |
| `xplane_mcp.py` | Python，`tools/xplane_mcp/` | stdio MCP server；把 `get_state/start_mission/...` 转成 HTTP | 否 |
| DSH profile MCP 行 | `~/.dsh/profiles/desktop/cordis.patch.yml` | 让 DSH 启动 MCP server 并注册 `mcp__xplane__*` 工具 | 否 |
| `xplane-pilot` Skill | `skills/xplane-pilot/SKILL.md` | 给 DSH Agent 的飞行程序、工具用法、安全规则、报告格式 | 否 |
| DSH Agent | DSH 内置 | 规划、决策、调用工具、向你汇报、写 CCG 复盘 | **是（DeepSeek 在线）** |
| CCG（灵枢） | 已启用 | 落地复盘、经验召回 | 否 |

---

## 3. 低层接口设计（`xpctl serve`）

### 3.1 HTTP 端点（只绑 127.0.0.1:8090）

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/health` | 存活、版本、UDP 包龄、控制周期 |
| GET | `/state` | 当前状态快照（见 3.2） |
| GET | `/events?since=<seq>` | 增量事件（阶段变化、告警、接地、停住） |
| GET | `/wait?since=<seq>&timeout=30` | 长轮询：等到新事件或超时（≤30 s） |
| POST | `/mission` | 下发完整任务（起飞→航线→进近→着陆） |
| POST | `/command` | 干预：`set_target / go_around / abort / handover / resume / hold` |
| POST | `/reset` | 复位到跑道/机场（调用 Web API v3） |

### 3.2 状态 JSON（示例）

```json
{
  "seq": 1287,
  "phase": "CRUISE",
  "mode": "MISSION",
  "lat": 47.8123, "lon": 13.2456,
  "alt_msl_ft": 6512, "agl_ft": 4820,
  "ias_kt": 104, "gs_kt": 112,
  "heading_deg": 61.2, "track_deg": 58.0,
  "vs_fpm": -3, "bank_deg": 1.2, "pitch_deg": -1.0,
  "on_ground": false,
  "throttle": 0.91, "flaps": 0.0,
  "wind_kt": 12, "wind_dir_deg": 120,
  "dist_to_dest_nm": 38.5,
  "mission": {"origin": "LOWS/15", "dest": "LOWL/08", "cruise_ft": 6500, "progress": 0.42},
  "loop_ms": 20.0, "age_ms": 6.0, "fps": 76.8,
  "events_tail": [{"seq": 1280, "kind": "PHASE", "phase": "CRUISE", "t": 346.1}]
}
```

### 3.3 任务 JSON（`POST /mission`）

```json
{
  "origin": {"airport": "LOWS", "runway": "15"},
  "destination": {"airport": "LOWL", "runway": "08"},
  "cruise_alt_ft": 6500,
  "climb_ias_kt": 75,
  "cruise_ias_kt": 110,
  "descent_ias_kt": 95,
  "approach_ias_kt": 70,
  "auto_land": true,
  "weather": "current"
}
```

- 校验：机场/跑道存在、高度 0–15,000 ft、速度 50–130 kt、当前在地面且位于 origin；
- 校验失败返回 `409 + reasons[]`，不改变当前状态；
- 成功返回 `202 + mission_id`，之后通过 `/events` 推进。

> **本场调试任务**：用 `"pattern": {"airport":"LOWS","runway":"15","alt_agl_ft":1500,"direction":"left"}` 代替 `destination`+航路；xpctl 按跑道几何生成四边（crosswind/downwind/base/final），单次 6–8 分钟。适合 P1–P4 的日常调试，最终验收仍跑一次完整 LOWS→LOWL。

### 3.4 模式机

```
IDLE → TAKEOFF → CLIMB → CRUISE → DESCENT → APPROACH → FLARE → ROLLOUT → DONE
任意 → GO_AROUND / ABORT / HANDOVER（人工接管）
```

- `HANDOVER`：`override_joystick=0`，释放控制，LLM 只能只读；
- `RESUME`：重新接管（需当前在空中/地面安全状态）；
- 所有迁移写审计日志。

### 3.5 安全层（LLM 无法绕过）

- 限幅：高度、IAS、VS、坡度、航向；
- 拒绝：非法机场/跑道、地面发 `approach`、空中发 `takeoff`、超包线；
- 失速/超速/偏出跑道：自动改出/中止，写 `CRITICAL` 事件；
- 帧率保护：`fps < 25` 发 `LOW_FPS` 警告；`fps < 19` 时间膨胀，拒绝新任务并保持平飞；
- 断链：DSH 不参与也能飞完；`/state` 始终可读；
- 审计：`command_log.jsonl`（来源=llm/user，指令、结果、时间）。

### 3.6 日志

| 文件 | 内容 |
|---|---|
| `serve_log.csv` | 50 Hz：t、phase、alt、ias、hdg、vs、thr、rud、ail、elev、xt、loop_ms |
| `event_log.jsonl` | 阶段变化、告警、接地、停住、任务开始/结束 |
| `command_log.jsonl` | 每条指令：时间、来源、JSON、结果 |

### 3.7 实现要点

- 用 `TcpListener` 实现极简 HTTP/1.1（避免 Windows `HttpListener` 的 URL ACL/管理员要求）；
- 控制线程 50 Hz 不变；HTTP 线程只读写 `CommandState`（锁 + 快照）；
- 复用现有 `Takeoff / Nav / RunApproach` 作为模式实现；
- 端口可配置（默认 8090）；只绑 `127.0.0.1`。

---

## 4. MCP 工具层（`xplane_mcp.py`）

### 4.1 工具清单（8 个，尽量少而清晰）

| 工具 | 参数 | 返回 |
|---|---|---|
| `get_state` | — | 3.2 的状态 JSON |
| `get_events` | `since`, `limit` | 事件数组 |
| `wait_event` | `since`, `timeout_s`（≤30） | 新事件或 `{"timeout":true,"state":...}` |
| `start_mission` | 3.3 的任务 JSON | `mission_id` 或 409 原因 |
| `send_command` | `type`, `params` | 接受/拒绝原因 |
| `set_target` | `alt_ft?`, `speed_kt?`, `heading_deg?` | 新目标 |
| `get_weather` | — | 风/雨/能见度 |
| `handover` | `resume: bool` | 接管/恢复结果 |

### 4.2 协议

- stdio JSON-RPC 2.0：`initialize` → `notifications/initialized` → `tools/list` → `tools/call`；
- 只用 Python 标准库（不装 `mcp` 包），与灵枢 `md_cg.mcp_server` 同风格；
- 工具结果返回**精简 JSON**（给模型看的，不要塞 50 Hz 原始日志）；
- 所有工具调用带 `timeout`，失败返回结构化错误，不抛栈。

### 4.3 在 DSH 中注册

- 在 `~/.dsh/profiles/desktop/cordis.patch.yml` 追加一个 MCP server 行（参考包内 `dsh/hive-mcp.example.yml` 的 `- insert:` 形态）；
- 解释器用 DSH 自带 Python 3.12（与灵枢同路径），显式设 `PYTHONUTF8=1`；
- 工具前缀预计为 `mcp__xplane__get_state` 等；
- **P2 先做 30 分钟 spike**：用一个最小 echo MCP server 验证 DSH 的 MCP 配置 schema、工具命名、超时，再写正式 server；
- 改 profile 前备份；改完重载/重启 DSH，确认工具出现。

---

## 5. DSH Agent 行为设计

### 5.1 Skill：`xplane-pilot`

内容包含：

- 角色：C172 自动驾驶“机长/签派员”，只发高层指令；
- 权限：不得写 dataref、不得绕过安全层、不得在 <500 ft AGL 做大幅机动；
- 程序：读状态/天气 → 规划 → 确认 → `start_mission` → `wait_event` 循环 → 进近 → 落地 → 复盘；
- 异常：`go_around` / `abort` / `handover` 的触发条件；
- 报告格式：每阶段一句话（phase/ALT/IAS/HDG/DIST/WIND），落地后汇总；
- 记忆：落地后 `cg(op=write)` 写复盘；起飞前 `cg(op=read)` 召回同类天气经验。

### 5.2 一次任务的标准工具序列

```
get_state + get_weather
  → start_mission(LOWS 15 → LOWL 08, 6500 ft)
  → wait_event(TAKEOFF) → 报告"离地"
  → wait_event(CLIMB)   → 报告"爬升"
  → wait_event(CRUISE)  → 报告"巡航"
  → wait_event(DESCENT) → 报告"下降"
  → wait_event(APPROACH)→ 报告"五边"
  → wait_event(TOUCHDOWN) → 报告"接地"
  → wait_event(STOPPED) → 报告"停住" + cg 复盘
```

- 每次 `wait_event` 最多 30 s；超时返回当前状态，Agent 判断后继续等；
- 如果 DSH 回合结束/断线：飞行继续，xpctl 自主执行；你回来说“报告状态”，Agent 用 `get_events` 补课。

### 5.3 用户干预

| 你说 | Agent 行为 |
|---|---|
| “复飞” | `send_command(go_around)` → 等待 CLIMB → 重新进近 |
| “改去 LOWI” | 若在空中：先 `hold`，规划新任务；落地/复位后 `start_mission` |
| “爬高点/快点/慢点” | `set_target` |
| “我来” | `handover(resume=false)`，释放 override |
| “你继续” | `handover(resume=true)` |
| “暂停/平飞” | `send_command(hold)` |
| “中止” | `send_command(abort)`（收油门、刹车/改平） |

### 5.4 回合与自主性

- **xpctl 必须能独立飞完**：LLM 只在任务规划、阶段决策、异常处理时出现；
- DSH 回合结束不影响飞行；事件队列保证回来能补课；
- 不在内环调用 LLM：LLM 调用频率约每阶段一次（1–3 分钟），不是 2 秒一次。

---

## 6. 分阶段执行计划

| 阶段 | 工作内容 | 交付物 | 验收 | 预计 |
|---|---|---|---|---|
| **P0 冻结** | 确认本计划、接口 schema、权限/自主边界、Skill 文本 | 本文件 + 确认清单 | 你签字/确认 | 0.5 天 |
| **P1 低层 API** | `xpctl serve`：TcpListener HTTP、`/state`、`/mission`、`/command`、`/events`、`/wait`、安全层、日志 | `xpctl.exe serve` 可跑；curl 全套通过 | 状态/任务/干预/拒绝/事件 5 组测试 | 1.5 天 |
| **P2 MCP + DSH 注册** | 30 min echo spike；`xplane_mcp.py` 8 工具；profile 注册；工具可见 | `mcp__xplane__*` 出现在 DSH；`get_state` 返回真数据 | echo + 真工具各 1 次；超时/错误可控 | 1 天 |
| **P3 Agent 流程** | `xplane-pilot` Skill；DSH 聊天里跑“起飞→爬升→平飞→落地”；报告格式 | Skill 文件 + 一次完整对话记录 | 无人工打舵完成 LOWS→LOWL | 1 天 |
| **P4 干扰与异常** | 侧风/降雨任务；复飞；改航点；接管/恢复；DSH 断线补课；CCG 复盘 | 5 个场景日志 + 复盘节点 | 侧风着陆；复飞成功；接管/恢复成功 | 1 天 |
| **P5 加固与文档** | 超时/重连/端口冲突/权限拒绝；操作手册；验收报告 | `路线A-操作手册.md`、验收报告、更新 README | 全部验收项通过 | 0.5 天 |

**串行总计约 5.5 个工作日**；**并行压缩版见第 11 节，约 3 天**（不含 X-Plane 加载等待与调试意外）。

### 6.1 里程碑

- **M1（P1 结束）**：不接 LLM，curl 能起飞、巡航、进近、落地；
- **M2（P2 结束）**：DSH 里能看到 `mcp__xplane__*`，`get_state` 可用；
- **M3（P3 结束）**：DSH 聊天一句话完成一次完整航线；
- **M4（P4 结束）**：侧风/降雨 + 复飞/接管全通过；
- **M5（P5 结束）**：交付操作手册与验收报告。

---

## 7. 测试矩阵

### 7.1 接口

| 测试 | 期望 |
|---|---|
| `GET /state` | 字段完整、数值合理、<10 ms |
| `POST /mission` 合法 | 202 + mission_id |
| `POST /mission` 超包线/机场不存在 | 409 + reasons，状态不变 |
| `POST /command` 非法迁移 | 409 |
| `GET /wait` 30 s 无事件 | `timeout:true` + 状态 |
| `GET /events?since` | 增量、不重复、seq 单调 |
| 断线/重启 xpctl | 端口释放、状态可恢复/明确报错 |

### 7.2 飞行

| 场景 | 验收 |
|---|---|
| 晴好 LOWS→LOWL | 完成、|侧偏|≤10 m、不坠机 |
| 12 kt 侧风 + 降雨 | 完成、接地侧偏≤10 m |
| 五边复飞 | `go_around` 后爬升、重新进近、最终落地 |
| 人工接管/恢复 | `handover` 后键鼠生效；`resume` 后重新接管 |
| DSH 回合中断 | 飞行继续；回来 `get_events` 补课并正确汇报 |
| 安全拒绝 | 20,000 ft / 200 kt / 地面进近 全部 409 |

### 7.3 性能

- 控制周期 p50 20 ms、p95 ≤25 ms；
- `/state` <10 ms；MCP `tools/call` <50 ms（本地）；
- LLM 每阶段 1 次调用，单次 1–3 s，不进入内环。

### 7.4 调试场景：本场一圈（新增，默认开发场景）

| 项 | 设置 |
|---|---|
| 机场/跑道 | LOWS 15，起飞与降落同跑道 |
| 高度 | 1,500 ft AGL（约 2,900 ft MSL） |
| 航线 | 起飞 → 左 crosswind → downwind → base → 五边 15 → 着陆 |
| 速度 | 爬升 75 kt、四边 90 kt、五边 70 kt |
| 单次时长 | 6–8 分钟（含加载约 8–10 分钟） |

- **覆盖**：起飞、模式迁移、爬升、转弯、五边、拉平、接地、LLM/MCP 工具循环、事件队列；
- **不覆盖**：54 NM 航路 L1、6500 ft 巡航、下降剖面、LOWL 数据 → 留给最终验收；
- **收益**：单次调试从约 33 分钟（全程）降到约 8–10 分钟，迭代速度 **3–4 倍**；
- **成本**：mission 引擎增加 `pattern` 类型（按跑道几何生成四边），约 0.2–0.3 天，属于 P1 泛化工作的一部分。

### 7.5 调试期图形降级（DEBUG profile）

**可以，且建议**：把 X-Plane 从“看画面”降到“跑物理”，把 GPU/CPU 让给 DSH、LLM、编码和其它本地工作。但有两个硬约束：

1. **帧率下限 20 fps**：X-Plane 在 <19 fps 会时间膨胀（`sim_speed_actual_ogl`），控制回路会失真；
2. **控制/着陆调参用 60 fps**：30 fps 时状态年龄约 17–33 ms、执行延迟也约 33 ms，端到端 35–50 ms，只适合集成调试，不适合 50 ms 闭环验收。

| 设置 | DEBUG（集成调试） | ACCEPT（最终验收） |
|---|---|---|
| 分辨率/窗口 | **1280×720 窗口** | 原 2560×1600（1707×1067 逻辑） |
| 帧率上限 | **30 fps**（NVIDIA 控制面板/游戏内限制） | 60 fps |
| 抗锯齿 | 关 / FXAA | 原设置 |
| 阴影/反射 | 关 / 低 | 原设置 |
| 纹理/云 | 中 / 低（或晴空） | 原设置 |
| 世界对象/植被/道路 | 低 | 原设置 |
| AI 飞机/交通 | 0 | 按需 |
| 天气 | 晴空（天气测试再开雨） | 侧风/降雨场景 |
| HDR/散射 | 关 | 原设置 |

**切换方式**：X-Plane 设置 → 图像，手动调一次，两套档位各截一张图/存一份清单；图形设置大多没有可写 dataref（`sim/graphics/settings/*` 只读），不做自动切换。天气/AI 可以用 API/命令设置。

**控制回路影响（实测口径）**：

- 60 fps：帧 16.7 ms，状态年龄 ~8 ms，端到端 ~25 ms；
- 30 fps：帧 33 ms，状态年龄 ~17 ms，端到端 ~35–50 ms；
- 20 fps：帧 50 ms，端到端 ~50–70 ms，**不要用于控制调参**。

**保护**：`/state` 增加 `fps`；`xpctl` 在 fps<25 时发 `LOW_FPS` 警告，<19 时拒绝新任务/自动平飞；Skill 要求 Agent 在低 fps 下不做精细着陆调参。

**收益**：GPU 负载显著下降、显存占用下降、CPU 场景负载下降；本机其它工作（DSH/LLM/编码/浏览器）更流畅。**代价**：画面变糙、截图不适合做视觉验收、低帧率下控制延迟变大。

**最终验收必须切回 ACCEPT 档**（原分辨率/60 fps/天气场景），否则着陆精度和视觉检查都不作数。

---

## 8. 风险与对策

| 风险 | 对策 |
|---|---|
| DSH MCP 配置 schema 不确定 | P2 先做 echo spike；照 `hive-mcp.example.yml`；备份 profile；可回滚 |
| MCP 工具调用超时 | `wait_event` ≤30 s；超时返回状态；xpctl 自主飞行不依赖 LLM |
| DSH 回合结束导致“没人管” | xpctl 任务自治 + 事件队列；`get_events` 补课；可选定时提醒 |
| DeepSeek 工具调用不稳定 | 工具少（8 个）、参数简单、严格 schema、错误信息可读；失败重试一次 |
| Windows HTTP 端口权限 | 用 `TcpListener` 极简 HTTP，避免 URL ACL；只绑 127.0.0.1 |
| Python 路径（WindowsApps 占位符） | 复用 DSH 自带 Python 3.12；显式 `PYTHONUTF8=1`；与灵枢同配置 |
| 端口冲突 | 8090 可配置；启动失败明确报错 |
| LLM 误判/超包线 | 安全层权威拒绝；Skill 写死包线；关键阶段人工确认可选 |
| 成本/延迟 | 用 `deepseek-flash`；事件驱动而非轮询；复杂规划再切 `deepseek-v4-pro` |
| 任务飞行中修改航线 | 先 `hold` 再重规划；不空中直接改 `start_mission` |

---

## 9. 交付物清单

```
F:\模拟飞行\
├─ 路线A-执行计划-DSH版.md          本文件
├─ 路线A-操作手册.md                P5 产出（给用户的操作说明）
├─ tools\xpctl\
│  ├─ xpctl.cs / xpctl.exe         新增 serve 模式
│  ├─ serve_log.csv                50 Hz 日志
│  ├─ event_log.jsonl              事件
│  ├─ command_log.jsonl            指令审计
│  └─ mission.json                 最后一次任务快照
├─ tools\xplane_mcp\
│  ├─ xplane_mcp.py                stdio MCP server
│  └─ test_client.py               MCP 协议自测
├─ skills\xplane-pilot\SKILL.md    DSH 飞行 Skill
└─ （DSH profile）cordis.patch.yml  新增 MCP server 行（备份 .bak）
```

---

## 10. 已确认的默认决策（2026-12-05）

以下 5 项按建议默认执行，不再逐项确认：

| # | 决策 | 确认结果 |
|---|---|---|
| 1 | 承载会话 | 当前 standard 会话 + `xplane-pilot` Skill；稳定后再考虑专用预设 |
| 2 | 自主权限 | `go_around` 自主；`abort` 需用户确认（紧急情况由安全层自动中止） |
| 3 | DSH 关闭/切走 | 飞行继续（xpctl 自治）；回来用 `get_events` 补课 |
| 4 | 任务粒度 | 一次完整 mission + 事件驱动干预 |
| 5 | 模型 | 默认 `deepseek-flash`；复杂重规划由用户手动切 `deepseek-v4-pro` |

这些决策已写入第 3 节（接口/模式）和第 5 节（Agent 行为）。

---

## 11. 并行压缩方案（5.5 天 → 约 3 天）

### 11.1 哪些能并行、哪些不能

| 工作 | 能否并行 | 说明 |
|---|---|---|
| 接口契约冻结 | 否（Day 0 上午） | 所有车道的前提 |
| `xpctl serve`（C#） | 与 B/C 并行 | 单文件所有者，避免冲突 |
| MCP server + DSH 注册 | 与 A 并行 | 先对 mock HTTP 开发 |
| Skill / 提示词 / 测试脚本 / 文档 | 与 A/B 并行 | 只依赖契约 |
| X-Plane 飞行测试 | **否** | 单实例，必须串行 |
| 最终集成/验收 | **否** | 依赖 A+B+C |

### 11.2 三条工作流与文件所有权

| 车道 | 负责 | 文件 | 产出 |
|---|---|---|---|
| **A 低层** | 子代理 | `tools/xpctl/xpctl.cs`（唯一所有者） | `serve` 模式、HTTP、模式机、安全层 |
| **B 桥接** | 子代理 | `tools/xplane_mcp/xplane_mcp.py`、DSH profile patch | 8 个 MCP 工具、`mcp__xplane__*` 可见 |
| **C 流程** | 主代理 | `skills/xplane-pilot/SKILL.md`、`tools/xpctl/test_*.ps1`、文档 | Skill、契约测试、操作手册 |

**规则**：一个文件只有一个所有者；跨车道改动通过契约/接口，不直接改对方文件。

### 11.3 三天排期

| 时间 | 主线（主代理） | 车道 A（C#） | 车道 B（MCP） | 车道 C（流程） |
|---|---|---|---|---|
| **Day 0 上午** | 冻结 JSON schema；起 mock HTTP；echo MCP spike | 读现有 xpctl，设计 serve 改造点 | 照 echo 验证 DSH MCP schema | 写 Skill 骨架/测试清单 |
| **Day 1** | 集成契约测试；review | `/state` `/mission` `/command` `/events` `/wait` + 安全层 | 8 工具对 mock 开发；profile 注册 | Skill 全文、curl/MCP 测试脚本 |
| **Day 2 上午** | 接真 API；M1/M2 | 修 bug、日志、边界 | 真 API 联调；DSH 工具可见 | 操作手册初稿 |
| **Day 2 下午** | 本场一圈（6–8 min）×2–3 次 | 配合修 | 配合修 | 测试记录 |
| **Day 3 上午** | 完整 LOWS→LOWL（后台跑，唯一一次） | — | — | 写验收报告 |
| **Day 3 下午** | 本场侧风 + 复飞/接管；M3/M4/M5 | 修 | 修 | 文档定稿 |

### 11.4 压缩的关键手段

1. **契约先行 + mock**：B/C 不等 A；mock HTTP 返回录制的状态，MCP/Skill/Agent 流程先跑通。
2. **复用现有 `xpctl`**：不重写控制律；`serve` 只加 API/模式机/事件，`Takeoff/Nav/RunApproach` 原样复用。
3. **本场一圈代替全程迭代**：起飞→四边→着陆 6–8 分钟，覆盖 80% 的集成风险；另用 3 NM 进近做单点回归；只有验收跑一次完整 54 NM。
4. **录制回放**：用 `flight_log.csv` 的状态回放测试 Agent 决策，不占用 X-Plane。
5. **并行子代理**：A/B 两条车道交给子代理，主代理做契约、C 车道、集成与试飞；完成后主代理 review diff + 跑测试。
6. **飞行时写文档**：完整转场 31 分钟后台跑，期间写操作手册/验收报告。
7. **profile 只改一次**：echo spike 确认 schema 后一次写入，减少 DSH 重启/重载次数。
8. **时间加速**：巡航段 2×（已有），不改控制参数。
9. **DEBUG 图形档**：调试期 1280×720、30 fps、低特效、晴空，把 GPU/CPU 让给 DSH/编码；最终验收切回 ACCEPT 档。

### 11.5 压缩前后对比

| | 串行 | 并行压缩 |
|---|---|---|
| 总工期 | 5.5 天 | **约 2.5–3 天**（净省 0.3–0.5 天） |
| 单次调试 | 约 33 分钟（全程） | **约 8–10 分钟（本场一圈，3–4×）** |
| 编码 | 顺序 | A/B/C 三车道 |
| 仿真测试 | 全程反复 | 本场一圈迭代 + 一次全程验收 |
| 风险 | 低 | 中（契约漂移/合并冲突） |

### 11.6 压缩的前提与风险

- **前提**：契约在 Day 0 冻结；文件所有权明确；mock 可用；子代理产出由主代理 review。
- **风险**：
  - 契约漂移 → 用契约测试（Day 1 集成）卡住；
  - C# 单文件冲突 → 只允许 A 车道改 `xpctl.cs`；
  - DSH MCP schema 不符 → Day 0 echo spike 先验证，失败则回退到“HTTP 工具 + 轮询”方案；
  - 仿真失败 → 保留 Day 3 下午 buffer；短程测试先覆盖 80% 风险；
  - 本场低空：LOWS 周边平坦，1,500 ft AGL 足够；仍保留 500 ft 最低高度、地形检查和复飞；
  - 低帧率：30 fps 下控制延迟变大，只用于集成调试；<20 fps 会时间膨胀，xpctl 拒绝新任务。
- **不建议压缩的部分**：安全层、最终全程试飞、验收；这三项不能省。

---

## 12. 下一步

决策已确认。按并行压缩方案，第一步（Day 0）是：

1. 冻结第 3 节的 JSON schema（state/mission/command/event），包含 `pattern` 任务；
2. 起一个 mock HTTP server（Python，返回录制状态）；
3. 用最小 echo MCP server 验证 DSH 的 MCP 注册/工具命名；
4. 确认三条车道的文件所有权；
5. 建立 DEBUG/ACCEPT 两套图形档（截图 + 清单），确认 fps 监测可用。

这四步完成后，A/B/C 三车道并行开工。你确认“开始 Day 0”，我就启动。

---

## 13. 评审补充（v1.1，2026-12-05 评审后增补）

### 13.1 高优先级遗漏（必补）

| # | 未考虑的问题 | 对策 | 落点 |
|---|---|---|---|
| 1 | 坠机/崩溃后 X-Plane 弹“开始新飞行？”模态，会阻塞复位 | `recover_from_crash`：关弹窗 + `reset_to_runway` + `fix_all_systems` | P1 |
| 2 | X-Plane 未启动/中途被关，MCP 工具行为未定义 | `/state` 报 `xplane:"down"`，工具 2 s 内失败，不 hang | P1 |
| 3 | dataref ID 每次重启都变、aircraft reload 丢 RREF 订阅 | serve 自动重订阅（退避）+ `age_ms` 超限判断链 | P1 |
| 4 | xpctl 进程生命周期/多实例/端口互斥 | 启动脚本 + 端口占用检测 + 健康检查 | P1 |
| 5 | 单位未冻结（ft/kt/fpm/NM 混用） | 对外固定单位表、内部 SI、schema 标注 | P0 |
| 6 | 契约无版本号，三车道漂移难检测 | `schema_version` + `GET /schema` + 契约测试 | P0 |
| 7 | 并发/幂等/节流语义缺失 | `request_id` 幂等、命令节流、mission 互斥语义 | P1 |
| 8 | `weather:"current"` 不确定，测试不可复现 | mission 支持显式 `weather:{definition}`；current 仅验收 | P0/P1 |
| 9 | 机场/跑道数据源未定（pattern 只覆盖 LOWS） | apt.dat 缓存 + Web API spawn 采样；每跑道航向/标高 | P1 |
| 10 | crab 回舵/3° 剖面硬编码 LOWL 航向与标高 | 泛化为 per-runway 参考（真向，校验磁向） | P1 |
| 11 | `start_mission` 嵌套 JSON 难被 LLM 正确生成 | 改扁平参数（origin_icao/runway、dest_icao/runway、cruise_ft、speeds、weather_mode），由 MCP 组装 | P2 |
| 12 | DSH 长回合多工具调用（累计几分钟）未验证 | Day 0 spike 加“同一回合 `wait_event`×3”实测 | P0 |
| 13 | `serve_log.csv` 50 Hz 体积增长快 | 采样（每 5 帧/事件全量）+ 轮转 | P1 |
| 14 | 缺混沌/故障注入测试 | kill xpctl / X-Plane / MCP / 端口占用场景 | P4 |
| 15 | 缺黄金基线回归 | 旧 `nav/takeoff/land` 模式纳入回归，重构后仍通过 | P1 |
| 16 | 复飞/接管/resume 验收判据不量化 | 复飞成功次数、接管时长、resume 后姿态包线 | P0 |

### 13.2 优化调整

1. **echo spike 提前**：Day 0 之前就可做（不需 X-Plane），先消除最大不确定项。
2. **契约机器化**：JSON Schema 写成文件（`contract/*.schema.json`），mock 与契约测试自动生成，避免三车道手抄漂移。
3. **P1 拆两段**：先交付只读（`/health`、`/state`）+ UDP 重连/重订阅，让 B 早联调；写路径（mission/command）后置。
4. **`/state` `/events` 先于 mission 完成**：M1 提前；mission/模式机复用已验证的 `Nav`，风险低可后置。
5. **一键冒烟 `smoke.ps1`**：X-Plane 就绪检测 → 起 xpctl → MCP 自测 → 本场一圈，减少手工步骤。
6. **replay 驱动 mock 语义写死**：mock 读 `flight_log.csv` 回放状态、对命令返回确定性副作用，否则“录制回放”是空话。
7. **验收 KPI 补充**：无人工干预达成率、工具调用失败率、复飞后成功着陆率。

### 13.3 更新后的 Day 0 清单

1. 冻结 schema：单位表、`schema_version`、`GET /schema`、state/mission/command/event（含 `pattern` 与显式天气）；
2. 定 `start_mission` 扁平参数与 `request_id` 幂等、命令节流、mission 互斥语义；
3. 起 mock（replay 驱动）+ 自动契约测试；
4. echo MCP spike + **长回合 `wait_event`×3 实测**（DSH 工具超时/回合时长）；
5. 定机场/跑道数据源（apt.dat 缓存 + spawn 采样）；
6. 确认三条车道文件所有权；
7. 建 DEBUG/ACCEPT 图形档，确认 fps 监测；
8. 定复飞/接管/resume 的量化验收 KPI。
