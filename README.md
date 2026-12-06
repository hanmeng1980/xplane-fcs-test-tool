# X-Plane 12 Flight-Control Test Tool

A flight-control **verification/test harness** for [X-Plane 12](https://www.x-plane.com/): test engineers can control the aircraft and run fault-injection + assertion-based regression **without learning how to fly** — by plugging in their own closed-loop controller over a stable communication interface.

> The **communication interface** (UDP + REST) is the stable asset; the **control law** is the pluggable object under test.

## What it does

| Version | Capability | Status |
|---|---|---|
| **v1** | External UDP controller + IO base + MCP + one-sentence flight | ✅ Real-flight LOWS→LOWL, touchdown cross-track 0.5 m |
| **v2** | Fault injection (7 types) + assertion judge | ✅ Real-flight verified |
| **v3** | Test-case DSL (JSON) + runner + report | ✅ Offline self-test |
| **v4** | Batch regression + baseline | ✅ Offline self-test |
| **extras** | timed/conditional fault triggers, professional criteria (recover-time / envelope), engine-out best-glide, natural-language→testcase, weather injection | ✅ |

## Architecture

```
DSH Agent (LLM) ── MCP stdio ──► xplane_mcp.py ── HTTP :8090 ──► xpctl serve
                                                                    │  UDP :8092 state (50 Hz)
                                                                    ▼
                                                        external controller (pluggable)
                                                                    │  UDP :8091 controls
                                                                    ▼
                                                              X-Plane 12 (RREF/DREF)
```

- **50 Hz** closed loop (`loop_ms` p50 ≈ 1.3 ms).
- Watchdog: 250 ms controller timeout → yokes neutralized.
- External controller is a separate UDP process — replace `ref_controller.py` with your own control law.

## Directory layout

```
contract/                    frozen interface contract (units, endpoints, schemas)
tools/xpctl/                 serve (C#), external controller, judge, runners, tests
tools/xplane_mcp/            MCP server (9 tools) exposing the harness to an LLM agent
skills/xplane-pilot/         agent flight skill
docs (Chinese)               roadmap, manual, progress, natural-language demo
```

## Quick start

Requirements: Windows + X-Plane 12 (Steam) + Python 3.12.

```powershell
# 1. compile serve
csc /out:xpctl.exe xpctl.cs

# 2. start the IO base (resets to LOWS 15 and waits)
xpctl.exe serve

# 3. start an external controller
python tools/xpctl/ref_controller.py

# 4. fly via HTTP or MCP
curl -X POST http://127.0.0.1:8090/mission -d "{\"request_id\":\"m1\",\"origin\":{\"airport\":\"LOWS\",\"runway\":\"15\"},\"destination\":{\"airport\":\"LOWL\",\"runway\":\"08\"},\"cruise_alt_ft\":6500}"
```

## Fault injection + regression

```powershell
# inject a fault
curl -X POST http://127.0.0.1:8090/fault -d "{\"type\":\"eng_fail\",\"value\":6}"

# run one test case (mission + timed fault + judge + report)
python tools/xpctl/run_testcase.py tools/xpctl/testcases/engine_failure_cruise.json

# run the batch
python tools/xpctl/run_suite.py tools/xpctl/testcases
```

Fault types: `eng_fail`, `ail_jam`, `elv_jam`, `rud_jam`, `pitot_block`, `wind_shear`, `flap_fail`.

Regression result (real flight, fresh X-Plane):

| Case | Controller | Result |
|---|---|---|
| engine failure | good (best-glide) | ✅ PASS |
| engine failure | bad (no handling) | ❌ FAIL |
| wind shear | good | ❌ FAIL (survived microburst, touchdown cross-track 143.5 m) |

## Known X-Plane 12 limitations

- `eng_fail` / `wind_shear` → reliable.
- `pitot_block` → airspeed freezes permanently (restart X-Plane to recover).
- `ail_jam` → crashes X-Plane 12.

See `docs/` and the Chinese notes in-repo for full details.

## License

[MIT](LICENSE)
