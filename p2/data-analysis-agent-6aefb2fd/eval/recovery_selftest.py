#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Synthetic checkpoint/resume and independent-verifier regression tests."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
RESULT_PATH = Path(__file__).resolve().with_name("recovery_result.json")


def sha(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    records = []

    def record(name, assertions, failures):
        records.append({"name": name, "assertions": assertions, "failures": failures})
        print("%s %-36s assertions=%d failures=%s" %
              ("PASS" if not failures else "FAIL", name, assertions, failures))

    with tempfile.TemporaryDirectory(prefix="analysis-recovery-") as tmp:
        root = Path(tmp)
        input_dir = root / "input"
        input_dir.mkdir()
        shutil.copyfile(ROOT / "examples" / "case.example.json", input_dir / "case.json")
        shutil.copyfile(ROOT / "examples" / "synthetic_measurements.csv",
                        input_dir / "synthetic_measurements.csv")
        plan_path = root / "plan.json"
        shutil.copyfile(ROOT / "examples" / "analysis_plan.example.json", plan_path)
        output, work = root / "output", root / "work"
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")

        def engine(plan=plan_path, script_dir=SCRIPTS):
            return subprocess.run([
                sys.executable, str(script_dir / "analyze_case.py"),
                "--case", str(input_dir / "case.json"), "--input-dir", str(input_dir),
                "--plan", str(plan), "--output-dir", str(output), "--work-dir", str(work),
                "--resume",
            ], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                timeout=180, check=False)

        def verifier(script_dir=SCRIPTS):
            return subprocess.run([
                sys.executable, str(script_dir / "verify_outputs.py"),
                "--case", str(input_dir / "case.json"), "--output-dir", str(output),
            ], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                timeout=120, check=False)

        failures, assertions = [], 0

        def check(condition, label):
            nonlocal assertions
            assertions += 1
            if not condition:
                failures.append(label)

        proc = engine()
        check(proc.returncode == 0, "initial run exit 0: " + proc.stderr[-300:])
        state = load(output / "state.json")
        check(state["computed_steps"] == 7 and state["resumed_steps"] == 0,
              "initial four analyses + three figures computed")
        check(state["run_status"] == "success", "initial state success")
        check(all(s["execution"] == "computed" for s in state["steps"].values()),
              "all initial steps marked computed")
        check(len(list((work / "checkpoints").glob("*.json"))) == 7,
              "seven persistent checkpoints")
        svg_hashes = {p.name: sha(p) for p in (output / "figures").glob("*.svg")}
        record("initial_checkpoints", assertions, failures)

        failures_before = list(failures)
        assertions_before = assertions
        proc = engine()
        state2 = load(output / "state.json")
        check(proc.returncode == 0, "resume exit 0")
        check(state2["resumed_steps"] == 7 and state2["computed_steps"] == 0,
              "all seven steps skipped_verified")
        check(all(s["execution"] == "skipped_verified" for s in state2["steps"].values()),
              "no reuse marked as recomputed")
        check(svg_hashes == {p.name: sha(p) for p in (output / "figures").glob("*.svg")},
              "resume preserves SVG bytes")
        result = load(output / "result.json")
        check(result["checkpoint_state"]["resumed_steps"] == 7,
              "result exposes resumed step count")
        check(str(root) not in json.dumps(state2), "state has no absolute temporary paths")
        record("verified_resume", assertions - assertions_before, failures[len(failures_before):])

        failures_before = list(failures)
        assertions_before = assertions
        figure = output / "figures" / "fig_response_hist.svg"
        figure.write_text(figure.read_text(encoding="utf-8") + "<!-- synthetic tamper -->\n",
                          encoding="utf-8")
        proc = engine()
        state3 = load(output / "state.json")
        check(proc.returncode == 0, "tamper recovery exit 0")
        check(state3["steps"]["figure:fig_response_hist"]["execution"] == "computed",
              "tampered SVG invalidated its checkpoint")
        check(state3["resumed_steps"] == 6 and state3["computed_steps"] == 1,
              "only tampered figure recomputed")
        proc_verify = verifier()
        check(proc_verify.returncode == 0, "verifier passes after real rerender")
        record("artifact_tamper_invalidation", assertions - assertions_before,
               failures[len(failures_before):])

        failures_before = list(failures)
        assertions_before = assertions
        changed_plan = root / "changed-plan.json"
        plan = load(plan_path)
        plan["plots"][0]["bins"] = 9
        changed_plan.write_text(json.dumps(plan), encoding="utf-8")
        proc = engine(plan=changed_plan)
        state4 = load(output / "state.json")
        check(proc.returncode == 0, "changed plan exit 0: " + proc.stdout[-600:] + proc.stderr[-600:]
              + json.dumps(load(output / "quality_checks.json")["summary"]))
        check(state4["computed_steps"] == 7 and state4["resumed_steps"] == 0,
              "semantic plan change invalidates all dependent steps")
        check(state4["plan_fingerprint"] != state3["plan_fingerprint"],
              "effective plan file fingerprint changes")
        record("plan_change_invalidation", assertions - assertions_before,
               failures[len(failures_before):])

        failures_before = list(failures)
        assertions_before = assertions
        proc_verify = verifier()
        check(proc_verify.returncode == 0, "baseline independent verifier PASS")
        verification = load(output / "verification.json")
        check(verification["all_pass"] is True and verification["counts"]["numeric_comparisons"] > 0,
              "independent numeric recomputation executed")
        results_path = output / "analysis_results.json"
        original_bytes = results_path.read_bytes()
        tampered = load(results_path)
        # This exact synthetic fixture contains the two-group response analysis.
        tampered["analyses"][1]["result"]["per_group"]["Control"]["mean"] += 1.0
        results_path.write_text(json.dumps(tampered), encoding="utf-8")
        bad = verifier()
        check(bad.returncode == 1, "tampered statistical mean rejected")
        bad_report = load(output / "verification.json")
        check(bad_report["all_pass"] is False, "verification.json records failure")
        results_path.write_bytes(original_bytes)
        good = verifier()
        good_details = []
        if good.returncode != 0:
            good_details = [c for c in load(output / "verification.json")["checks"] if not c["ok"]]
        check(good.returncode == 0, "restored actual artifact passes again: " + good.stdout + good.stderr
              + json.dumps(good_details, ensure_ascii=False))
        record("independent_verifier_tamper", assertions - assertions_before,
               failures[len(failures_before):])

        failures_before = list(failures)
        assertions_before = assertions
        code_copy = root / "code-copy"
        code_copy.mkdir()
        for module in ("analyze_case.py", "finalize_result.py", "pipeline_state.py", "verify_outputs.py"):
            shutil.copyfile(SCRIPTS / module, code_copy / module)
        with (code_copy / "analyze_case.py").open("a", encoding="utf-8") as handle:
            handle.write("\n# synthetic code-fingerprint invalidation probe\n")
        proc = engine(script_dir=code_copy)
        state5 = load(output / "state.json")
        check(proc.returncode == 0, "changed code exit 0: " + proc.stdout[-500:] + proc.stderr[-500:]
              + json.dumps(load(output / "quality_checks.json")["summary"]))
        check(state5["computed_steps"] == 7 and state5["resumed_steps"] == 0,
              "code hash change invalidates all checkpoints")
        check(state5["code_fingerprint"] != state4["code_fingerprint"],
              "code fingerprint changed")
        record("code_change_invalidation", assertions - assertions_before,
               failures[len(failures_before):])

    summary = {"ok": all(not r["failures"] for r in records), "cases": len(records),
               "assertions": sum(r["assertions"] for r in records),
               "failed_assertions": sum(len(r["failures"]) for r in records),
               "scope": "synthetic local recovery/verifier tests; no official data or score"}
    RESULT_PATH.write_text(json.dumps({"summary": summary, "cases": records},
                                      ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("RESULT", summary, "->", RESULT_PATH)
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
