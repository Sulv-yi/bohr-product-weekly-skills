#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Execute a task-supplied read-only SQLite SELECT and make a run_case input."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys


def dump(path: Path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1, default=str) + "\n",
                    encoding="utf-8")


def sha256(path: Path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_select(sql: str):
    text = str(sql or "").strip()
    if not text:
        raise ValueError("SQL is empty")
    # sqlite3.execute already rejects multiple statements.  Also reject trailing
    # semicolons followed by anything and obvious escape/mutation mechanisms.
    without_comments = re.sub(r"/\*.*?\*/|--[^\n]*", " ", text, flags=re.S)
    stripped = without_comments.strip().rstrip(";").strip()
    if ";" in stripped:
        raise ValueError("only one SELECT/WITH statement is allowed")
    if not re.match(r"^(?:SELECT\b|WITH\b)", stripped, flags=re.I):
        raise ValueError("only SELECT or WITH ... SELECT is allowed")
    forbidden = (r"\bATTACH\b", r"\bDETACH\b", r"\bPRAGMA\b", r"\bLOAD_EXTENSION\b",
                 r"\bINSERT\b", r"\bUPDATE\b", r"\bDELETE\b", r"\bDROP\b",
                 r"\bALTER\b", r"\bCREATE\b", r"\bREPLACE\b", r"\bVACUUM\b")
    for pattern in forbidden:
        if re.search(pattern, stripped, flags=re.I):
            raise ValueError("forbidden non-read-only SQL token: " + pattern)
    if not re.search(r"\bSELECT\b", stripped, flags=re.I):
        raise ValueError("WITH statement contains no SELECT")
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--database", required=True, help="path relative to input, or absolute")
    parser.add_argument("--sql", required=True, help="one task-supplied SELECT/WITH query")
    parser.add_argument("--output", required=True, help="new query-input directory")
    args = parser.parse_args()
    input_dir = Path(args.input).resolve()
    output = Path(args.output).resolve()
    if output == input_dir or input_dir in output.parents:
        raise ValueError("query output must not be the input directory or its child")
    output.mkdir(parents=True, exist_ok=True)
    db = Path(args.database).expanduser()
    if not db.is_absolute():
        db = input_dir / db
    db = db.resolve()
    if not db.is_file():
        raise ValueError("SQLite database does not exist: %s" % db)
    sql = validate_select(args.sql)
    uri = "file:" + str(db).replace("?", "%3f").replace("#", "%23") + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
        cursor = connection.execute(sql)
        columns = [item[0] for item in cursor.description or []]
        if not columns:
            raise ValueError("query returned no columns")
        rows = cursor.fetchall()
    finally:
        connection.close()
    with (output / "query_result.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows(rows)
    case_path = input_dir / "case.json"
    case = json.loads(case_path.read_text(encoding="utf-8")) if case_path.is_file() else {}
    case["source_query"] = {
        "database": str(db), "database_sha256": sha256(db), "sql": sql,
        "result_file": "query_result.csv", "columns": columns, "row_count": len(rows),
        "read_only": True,
    }
    case["task"] = str(case.get("task") or "") + \
        "\nUse query_result.csv, the materialized result of source_query.sql; do not substitute another table."
    dump(output / "case.json", case)
    task_path = input_dir / "task.md"
    if task_path.is_file():
        shutil.copyfile(task_path, output / "task.md")
    # Preserve explicit dictionaries/rules while excluding unrelated data tables.
    for path in input_dir.rglob("*"):
        if not path.is_file() or path.resolve() == db.resolve():
            continue
        low = path.name.lower()
        if ("dictionary" in low or "codebook" in low or "schema" in low or "rule" in low) \
                and path.suffix.lower() in (".json", ".md", ".markdown"):
            target = output / path.relative_to(input_dir)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
    provenance = {"status": "success", "query": case["source_query"],
                  "entry": "python3 sql_query.py --input /input --database DB --sql SQL --output /app/work/query-input"}
    dump(output / "query_provenance.json", provenance)
    print("query_status=success rows=%d columns=%d output=%s" % (len(rows), len(columns), output))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("query_status=failed error=%s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        sys.exit(1)
