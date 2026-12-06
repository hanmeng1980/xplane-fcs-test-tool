#!/usr/bin/env python3
"""run_suite.py —— 批量回归运行器。

用法：python run_suite.py <testcases_dir> [--dry-run]
运行目录下所有 *.json 用例，聚合出 suite_report.md / suite_report.json。
"""
import glob
import json
import os
import subprocess
import sys

ROOT = r"F:\模拟飞行\tools\xpctl"
PY = sys.executable


def main():
    d = sys.argv[1] if len(sys.argv) > 1 else ROOT + "\\testcases"
    dry = "--dry-run" in sys.argv
    files = sorted(glob.glob(os.path.join(d, "*.json")))
    if not files:
        print("no test cases in", d)
        sys.exit(2)

    results = []
    for f in files:
        cmd = [PY, "run_testcase.py", f]
        if dry:
            cmd.append("--dry-run")
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        try:
            rep = json.load(open(ROOT + "\\report.json", encoding="utf-8"))
            res = rep["result"]
            results.append({"case": os.path.basename(f), "result": res["result"],
                            "end": res.get("end"), "checks": res["judge"].get("checks", [])})
        except Exception as e:
            results.append({"case": os.path.basename(f), "result": "ERROR", "detail": str(e)})
        print("  %s -> %s" % (os.path.basename(f), results[-1]["result"]), flush=True)

    n_pass = sum(1 for x in results if x["result"] == "PASS")
    n_fail = sum(1 for x in results if x["result"] == "FAIL")
    n_err = sum(1 for x in results if x["result"] == "ERROR")
    summary = {"total": len(results), "pass": n_pass, "fail": n_fail, "error": n_err, "results": results}
    with open(ROOT + "\\suite_report.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    lines = ["# 批量回归报告", "", "总计 %d：PASS %d / FAIL %d / ERROR %d" % (len(results), n_pass, n_fail, n_err), ""]
    for x in results:
        lines.append("- [%s] %s %s" % (x["result"], x["case"], (" — " + "; ".join(x["checks"])) if x.get("checks") else ""))
    with open(ROOT + "\\suite_report.md", "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print("\nSUITE: total=%d pass=%d fail=%d error=%d" % (len(results), n_pass, n_fail, n_err))


if __name__ == "__main__":
    main()
