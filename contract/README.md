# X-Plane 12 飞控验证测试工具 V1 —— 接口契约

> 本文是 A/B/C 三车道共同遵守的**唯一真源**。改动需 bump `schema_version` 并同步 `schemas.json`。
> 状态：Day 0 冻结。schema_version = 1。

## 1. 单位（冻结，禁止混用）

| 量 | 对外单位 | 说明 |
|---|---|---|
| 角度 | deg（度） | 姿态、航向、航迹、坡度、攻角 |
| 角速度 | deg/s | p / q / r |
| 高度 | ft | alt_msl_ft（海压高）、agl_ft（离地高） |
| 速度 | kt（节） | ias / gs |
| 垂直速度 | fpm（ft/min） | vs |
| 距离 | NM（海里） | 对外；内部 SI 米 |
| 经纬度 | 十进制度，WGS84 | — |
| 质量/油量 | kg | — |
| 风 | kt / deg | 速度 / 来向 |
| 温度 | ℃ | — |
| 气压 | hPa | — |
| 舵面 | 归一化 [-1,1] | aileron/elevator/rudder |
| 油门/襟翼/刹车 | [0,1] | throttle/flaps/brake |
| 起落架 | 0/1 | gear |
| 时间 | s | sim_t 秒；墙钟 epoch 毫秒 |

**内部一律 SI（米/秒/弧度）**，边界处转换；`schemas.json` 每个字段带 `unit` 标注。

## 2. HTTP 端点（`xpctl serve`，只绑 127.0.0.1:8090）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 存活、版本、UDP 包龄、控制周期、fps |
| GET | `/state` | 状态快照（含 `seq`、`schema_version`、`fps`、`xplane`） |
| GET | `/schema` | 返回 `schemas.json` |
| GET | `/events?since=<seq>&limit=<n>` | 增量事件（`seq` 单调） |
| GET | `/wait?since=<seq>&timeout=30` | 长轮询 ≤30 s |
| POST | `/mission` | 完整任务（嵌套对象，见 §4） |
| POST | `/command` | 干预（见 §5） |
| POST | `/reset` | 复位到跑道/机场（Web API v3） |

- 所有响应带 `{"schema_version":1}`；
- `GET /state` 里 `xplane` 字段：`"ready" | "down"`（UDP 无响应即 `down`，工具须 2 s 内失败不 hang）。

## 3. State 对象（`/state`，及 UDP State 帧同构）

字段见 `schemas.json#state`。要点：

- `seq`（单调递增）、`sim_t`、`fps`；
- `att`（phi/theta/psi + p/q/r）、`pos`（lat/lon/alt_msl_ft/agl_ft）、`vel`（ias/gs/vs）、`nav`（heading/track）、`surf`（ail/elev/rud/thr/flap/gear）、`mass`（weight/cg/fuel）、`env`（wind_kt/wind_dir_deg/turb/temp_c）、`faults`（v2 预留）、`target`（mode/alt_ft/spd_kt/hdg_deg）、`events_tail`。

## 4. Mission（任务）

### 4.1 HTTP `/mission`（嵌套，xpctl 消费）

```json
{
  "request_id": "m-0001",
  "origin": {"airport": "LOWS", "runway": "15"},
  "destination": {"airport": "LOWL", "runway": "08"},
  "pattern": null,
  "cruise_alt_ft": 6500,
  "climb_ias_kt": 75, "cruise_ias_kt": 110, "descent_ias_kt": 95, "approach_ias_kt": 70,
  "auto_land": true,
  "weather": {"wind_kt": 12, "wind_dir_deg": 120, "gust_kt": 5, "rain": 0.4, "visibility_km": 8, "turb": 0.1, "ceiling_ft": null}
}
```

- `pattern` 非空时：`{"airport","runway","alt_agl_ft":1500,"direction":"left|right"}`，xpctl 按跑道几何生成四边；此时忽略 destination。
- 校验失败 → `409 + reasons[]`；成功 → `202 + mission_id`。

### 4.2 MCP `start_mission`（扁平参数，MCP server 组装成 4.1）

```
origin_icao, origin_runway, dest_icao, dest_runway,
cruise_alt_ft, climb_ias_kt, cruise_ias_kt, descent_ias_kt, approach_ias_kt,
auto_land(bool), pattern(bool), pattern_alt_agl_ft, pattern_dir
```

> 原因：deepseek 生成扁平标量参数可靠，生成嵌套 JSON 易错；嵌套只由 MCP server 拼。

### 4.3 天气

- 测试必须显式 `weather:{...}`（可复现）；`"current"` 仅最终验收用。
- 未给 `weather` 时默认显式晴空（不是 current）。

## 5. Command（干预）

| type | 参数 | 说明 |
|---|---|---|
| `set_target` | alt_ft?/spd_kt?/hdg_deg? | 增量改目标 |
| `go_around` | — | 复飞 |
| `abort` | — | 收油门+改平/最大刹车 |
| `hold` | — | 平飞保持 |
| `handover` | resume: bool | false=释放 override（人工接管）；true=重新接管 |
| `reset` | airport?, runway? | 复位 |

**幂等**：每条 `/mission`、`/command` 带 `request_id`（客户端生成）；xpctl 按 request_id 去重，重复返回原结果（不重复执行）。

**节流**（超出 → `429`）：
- `set_target` ≤ 5 次/s；
- `go_around` ≤ 1 次/30 s；
- `handover`/`resume` ≤ 1 次/5 s；
- `abort` 不限（安全优先）。

**互斥**：同时只有一个活动 mission；飞行中再发 `/mission` → `409`（除非 `replace:true`，此时先 `hold` 再套新任务）。

## 6. UDP 环回协议（内环，50 Hz）

| 通道 | 方向 | 默认地址 |
|---|---|---|
| State 下行 | xpctl → 控制器 | 127.0.0.1:8092 |
| Controls 上行 | 控制器 → xpctl | 127.0.0.1:8091 |

- State/Controls 帧见 `schemas.json#udp_state` / `#udp_ctrl`，JSON 行，每 20 ms；
- `seq` 单调，控制器回显 `seq` 并丢弃乱序/过期帧；
- 注册：控制器发 `{"t":"hello","recv_port":8092}`，xpctl 回 `{"t":"ack"}` 后才推流；
- 看门狗：100 ms（5 帧）未回写 → `CTRL_SLOW` 沿用上条；250 ms（12 帧）→ `CTRL_LOST` 切入安全态（默认 `level`，可配 `hold|level|abort`），恢复发 `CTRL_RESUME`；
- 外部控制器激活时 xpctl 置 `override_joystick=1`；
- 延迟 = 收到 Controls 时 `now − state.sim_t`，写入事件。

## 7. 事件枚举（event.kind）

`PHASE`、`WARN`、`CRITICAL`、`TOUCHDOWN`、`STOPPED`、`MISSION_START`、`MISSION_END`、`CTRL_SLOW`、`CTRL_LOST`、`CTRL_RESUME`、`LOW_FPS`、`FAULT`。

## 8. Fault（v2 预留，字段名此刻冻结）

`faults` 字段：`eng_fail`（0/1）、`ail_fail`、`elev_fail`、`rud_fail`（0=正常/1=失效/2=卡死/3=偏置）、`pitot_fail`、`gps_fail`、`hydr_fail`、`elec_fail`。v2 再实现注入，v1 恒 0。

## 9. 验收 KPI（冻结）

| 项 | 判据 |
|---|---|
| 全程起降 | 不坠机；着陆 |xt| ≤ 10 m |
| 控制周期 | p50 ≤ 20 ms，p95 ≤ 25 ms |
| 帧率 | DEBUG ≥ 30 fps；ACCEPT ≥ 60 fps |
| 复飞 | 指令后 30 s 内 VS > +300 fpm、无失速，随后重新进近并落地 |
| 接管 handover | 指令后 ≤ 200 ms 释放 override |
| 恢复 resume | 指令后 ≤ 200 ms 重新接管，无 > 5° 的瞬态坡度/俯仰突变 |
| 非法指令 | 20,000 ft / 200 kt / 地面进近 全部 409 |
| LLM 断链 | 120 s 保持目标，300 s 自动 `level` |

## 10. 数据源决策（机场/跑道）

- **跑道几何**：解析 `Resources/default scenery/default apt dat/Earth nav data/apt.dat`，缓存为 `airport_db.json`（ICAO → 跑道列表、每跑道真向、阈值经纬度、标高）。LOWS/LOWL 已实测。
- **在线补充**（无 apt.dat 命中时）：Web API v3 spawn 采样得到实际位置/航向。
- **磁向 vs 真向**：apt.dat 给出真向；X-Plane 航向为磁向，按机场磁偏角换算，控制律统一用磁向。
- 已产物：`tools/xpctl/nearby_airports.json`（80 NM 内 LOWS）。

## 11. 三条车道文件所有权

| 车道 | 文件（唯一所有者） |
|---|---|
| A 低层（C#） | `tools/xpctl/xpctl.cs`（+ `xpctl.exe`） |
| B 桥接（MCP） | `tools/xplane_mcp/*`、DSH profile `cordis.patch.yml` MCP 行 |
| C 流程/文档 | `skills/xplane-pilot/*`、`contract/*`、`本机配置清单.md`、测试脚本 |

跨车道只通过本契约交互，不直接改对方文件。
