# X-Plane 12 飞控验证测试工具 V1

> X-Plane 12 flight-control verification/test tool: plug in your own closed-loop controller (external UDP process) and run fault-injection + assertion-based regression without learning to fly.

面向飞控验证测试：测试人员**无需学习复杂飞机控制**，替换外部 UDP 控制器即可控制飞机、注入故障、判据断言、批量回归。**通讯接口是稳定资产，控制律是可插拔的待测对象。**

## 功能

| 版本 | 能力 | 状态 |
|---|---|---|
| v1 | 外部 UDP 控制器 + IO 基座 + MCP + 一句话起降 | ✅ 真机飞通 LOWS→LOWL，接地侧偏 0.5 m |
| v2 | 故障注入（7 类）+ 判据断言 | ✅ 真机验证 |
| v3 | 测试用例 DSL + 运行器 + 报告 | ✅ |
| v4 | 批量回归 + 基线 | ✅ |
| 增强 | 时序/条件故障触发、专业判据、引擎失效最佳滑翔、自然语言→用例、天气注入 | ✅ |

## 开发环境

| 依赖 | 版本 | 用途 |
|---|---|---|
| X-Plane 12 | 12.4.4-r2（Steam） | 飞行模拟器 |
| Windows | 10/11 | 运行环境 |
| Python | 3.12 | 控制器 / MCP / 判据 / 运行器 |
| .NET Framework | 4.8（csc 编译器） | 编译 xpctl serve（C#） |
| Git / GitHub CLI | 2.56 / 2.106 | 版本管理 |
| DeepSeek Harness (DSH) | 桌面版 | LLM Agent + MCP 编排 |
| matplotlib / pandas | 3.11 / 3.0 | 数据曲线（可选） |

## 架构

```
DSH Agent (LLM) ── MCP stdio ──► xplane_mcp.py ── HTTP :8090 ──► xpctl serve
                                                                    │  UDP :8092 状态 (50 Hz)
                                                                    ▼
                                                        外部控制器（可替换）
                                                                    │  UDP :8091 控制
                                                                    ▼
                                                              X-Plane 12
```

- 50 Hz 闭环（loop_ms p50 ≈ 1.3 ms）
- 看门狗：控制器 250 ms 掉线 → 舵面回中

## 目录结构

```
contract/                    接口契约（单位/端点/schema）
tools/xpctl/                 serve（C#）、外部控制器、判据、运行器、测试
tools/xplane_mcp/            MCP server（9 工具）
skills/xplane-pilot/         Agent 飞行 Skill
report/                      飞行测试报告 + 数据曲线
```

## 快速开始

```powershell
# 1. 编译 serve
csc /out:xpctl.exe tools/xpctl/xpctl.cs

# 2. 启动 IO 基座（复位到 LOWS 15 并等待）
tools/xpctl/xpctl.exe serve

# 3. 启动外部控制器
python tools/xpctl/ref_controller.py

# 4. 下发任务（HTTP 或 MCP）
curl -X POST http://127.0.0.1:8090/mission -d "{\"request_id\":\"m1\",\"origin\":{\"airport\":\"LOWS\",\"runway\":\"15\"},\"destination\":{\"airport\":\"LOWL\",\"runway\":\"08\"},\"cruise_alt_ft\":6500}"
```

## 故障注入与回归

```powershell
# 注入故障
curl -X POST http://127.0.0.1:8090/fault -d "{\"type\":\"eng_fail\",\"value\":6}"

# 跑单个用例（任务 + 定时故障 + 判据 + 报告）
python tools/xpctl/run_testcase.py tools/xpctl/testcases/engine_failure_cruise.json

# 批量回归
python tools/xpctl/run_suite.py tools/xpctl/testcases
```

故障类型：`eng_fail` / `ail_jam` / `elv_jam` / `rud_jam` / `pitot_block` / `wind_shear` / `flap_fail`。

## 文档

- [飞行测试报告](report/飞行测试报告.md) — 数据曲线 + 判据结论
- [目标与架构](飞控测试工具-目标与架构梳理.md)
- [操作手册](路线A-操作手册.md)
- [自然语言用例演示](自然语言用例演示.md)
- [技术报告 REPORT](REPORT.md)
- [接口契约](contract/README.md)

## 已知限制（X-Plane 12）

- `eng_fail` / `wind_shear` 可用；`pitot_block` 空速冻结；`ail_jam` 崩溃。详见《路线A-操作手册.md》§6。

## 许可

[MIT](LICENSE)
