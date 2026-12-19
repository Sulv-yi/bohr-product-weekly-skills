#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic per-analysis/figure checkpoints with verified resume support."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any


def canonical_hash(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                         allow_nan=False, default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1, default=str,
                             allow_nan=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def safe_name(value: str) -> str:
    stem = re.sub(r"[^0-9A-Za-z_.-]+", "_", str(value)).strip("._") or "step"
    return stem[:80] + "-" + canonical_hash(str(value))[:12]


def artifact_records(record: dict, output_dir: Path) -> list[dict]:
    """Collect hashes of actual declared artifacts, not directory-wide guesses."""
    candidates = []
    files = record.get("files") or {}
    if isinstance(files, dict):
        candidates.extend(files.values())
    result = record.get("result") or {}
    if result.get("result_csv"):
        candidates.append({"path": result["result_csv"]})
    out = []
    seen = set()
    for item in candidates:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        rel = str(item["path"])
        if rel in seen:
            continue
        seen.add(rel)
        path = (output_dir / rel).resolve()
        root = output_dir.resolve()
        if root != path and root not in path.parents:
            raise ValueError("checkpoint artifact escapes output directory: %s" % rel)
        if not path.is_file():
            raise ValueError("checkpoint artifact missing: %s" % rel)
        actual = file_sha256(path)
        declared = item.get("sha256")
        if declared and declared != actual:
            raise ValueError("checkpoint artifact hash mismatch: %s" % rel)
        out.append({"path": rel, "sha256": actual, "bytes": path.stat().st_size})
    return out


class CheckpointManager:
    def __init__(self, work_dir: str, output_dir: str, case_id: str, plan: dict,
                 version: str, resume: bool = False, code_fingerprint: str | None = None):
        self.work_dir = Path(work_dir).resolve()
        self.output_dir = Path(output_dir).resolve()
        self.checkpoint_dir = self.work_dir / "checkpoints"
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.output_dir / "state.json"
        self.case_id = case_id
        self.version = version
        self.code_fingerprint = code_fingerprint or file_sha256(Path(__file__))
        self.resume = bool(resume)
        self.semantic_fingerprint = canonical_hash({
            "datasets": plan.get("datasets"), "cleaning": plan.get("cleaning"),
            "analyses": plan.get("analyses"), "plots": plan.get("plots"),
        })
        plan_path = self.output_dir / "analysis_plan.json"
        self.plan_fingerprint = (file_sha256(plan_path) if plan_path.is_file()
                                 else self.semantic_fingerprint)
        self.steps = {}
        self.state = {
            "schema_version": "checkpoint-state/1.0",
            "case_id": case_id,
            "analyzer_version": version,
            "code_fingerprint": self.code_fingerprint,
            "plan_fingerprint": self.plan_fingerprint,
            "semantic_fingerprint": self.semantic_fingerprint,
            "resume_requested": self.resume,
            "run_status": "running",
            "steps": self.steps,
        }
        self.write_state()

    def fingerprint(self, kind: str, spec: dict, cleaned: dict, output_dir: str) -> str:
        dataset = cleaned.get(spec.get("dataset"))
        if dataset is None and len(cleaned) == 1:
            dataset = next(iter(cleaned.values()))
        cleaned_sha = None
        if dataset:
            cleaned_path = self.output_dir / dataset["cleaned_rel"]
            cleaned_sha = file_sha256(cleaned_path)
        return canonical_hash({"kind": kind, "spec": spec, "cleaned_sha256": cleaned_sha,
                               "analyzer_version": self.version,
                               "code_fingerprint": self.code_fingerprint,
                               "plan_fingerprint": self.semantic_fingerprint})

    def path_for(self, kind: str, step_id: str) -> Path:
        return self.checkpoint_dir / (safe_name(kind + ":" + step_id) + ".json")

    def load(self, kind: str, step_id: str, fingerprint: str):
        if not self.resume:
            return None
        path = self.path_for(kind, step_id)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if payload.get("fingerprint") != fingerprint:
            return None
        if payload.get("case_id") != self.case_id:
            return None
        record = payload.get("record")
        if not isinstance(record, dict) or record.get("status") != "ok":
            return None
        try:
            artifacts = artifact_records(record, self.output_dir)
            if artifacts != payload.get("artifacts", []):
                return None
        except ValueError:
            return None
        resumed = dict(record)
        resumed["checkpoint_status"] = "skipped_verified"
        resumed["checkpoint_sha256"] = file_sha256(path)
        resumed["previous_elapsed_sec"] = record.get("elapsed_sec")
        resumed["elapsed_sec"] = 0.0
        self.record(kind, step_id, fingerprint, resumed, "skipped_verified", path)
        return resumed

    def save(self, kind: str, step_id: str, fingerprint: str, record: dict):
        if record.get("status") != "ok":
            self.record(kind, step_id, fingerprint, record, "failed", None)
            return
        path = self.path_for(kind, step_id)
        artifacts = artifact_records(record, self.output_dir)
        payload = {"schema_version": "step-checkpoint/1.0", "case_id": self.case_id,
                   "kind": kind, "step_id": step_id, "fingerprint": fingerprint,
                   "record": record, "artifacts": artifacts}
        atomic_json(path, payload)
        self.record(kind, step_id, fingerprint, record, "computed", path)

    def record(self, kind: str, step_id: str, fingerprint: str, record: dict,
               execution: str, checkpoint_path: Path | None):
        key = kind + ":" + step_id
        self.steps[key] = {
            "kind": kind, "id": step_id, "status": record.get("status"),
            "execution": execution, "fingerprint": fingerprint,
            "checkpoint_file": (str(checkpoint_path.resolve().relative_to(self.work_dir))
                                if checkpoint_path else None),
            "checkpoint_sha256": file_sha256(checkpoint_path) if checkpoint_path and checkpoint_path.is_file() else None,
            "artifacts": artifact_records(record, self.output_dir) if record.get("status") == "ok" else [],
        }
        self.write_state()

    def complete(self, status: str, result_path: Path | None = None):
        if result_path is not None:
            result_path = Path(result_path)
        self.state["run_status"] = status
        self.state["resumed_steps"] = sum(s["execution"] == "skipped_verified" for s in self.steps.values())
        self.state["computed_steps"] = sum(s["execution"] == "computed" for s in self.steps.values())
        self.state["failed_steps"] = sum(s["status"] != "ok" for s in self.steps.values())
        if result_path and result_path.is_file():
            self.state["result_sha256"] = file_sha256(result_path)
        self.write_state()

    def write_state(self):
        self.state["checkpoints"] = list(self.steps.values())
        atomic_json(self.state_path, self.state)
