#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""edit_cycle.py — 学术 PPT 多轮编辑的版本化管理（可对比、可解释、可回退）。

子命令：
  init     把 deck_spec.json 登记为 v1 并构建 decks/v1.pptx
  apply    在 current 版本上应用一组结构化编辑操作，生成新版本并重建 deck
  diff     对比两个版本的 spec，列出逐页逐字段变化
  log      导出 change_log.json（每版改了什么、为什么改、结果如何）
  rollback 把 current 指回某个旧版本（不删除后续版本）
  show     打印某个版本的 spec 摘要

状态文件：<work>/edit_state.json
版本目录：<work>/versions/spec_vN.json, deck_vN.pptx, build_vN.json
"""
import argparse
import copy
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(HERE, "slides_engine.py")
STATE_NAME = "edit_state.json"


class OpError(Exception):
    pass


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def load_state(work):
    p = os.path.join(work, STATE_NAME)
    if not os.path.exists(p):
        raise OpError("未找到 %s，请先运行 init" % STATE_NAME)
    return json.load(open(p, encoding="utf-8"))


def save_state(work, st):
    os.makedirs(work, exist_ok=True)
    with open(os.path.join(work, STATE_NAME), "w", encoding="utf-8", newline="\n") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)


def ver_dir(work, v):
    return os.path.join(work, "versions", "v%d" % v)


def spec_path(work, v):
    return os.path.join(ver_dir(work, v), "spec.json")


def deck_path(work, v):
    return os.path.join(ver_dir(work, v), "deck.pptx")


def _slide(spec, idx):
    slides = spec.get("slides") or []
    if not isinstance(idx, int) or idx < 1 or idx > len(slides):
        raise OpError("slide 序号越界: %r（当前 %d 页）" % (idx, len(slides)))
    return slides[idx - 1]


def _bullet_slot(s, side):
    if s.get("type") == "two_column":
        key = side or "left"
        if key not in ("left", "right"):
            raise OpError("two_column 的 side 只能是 left/right")
        return key
    if "bullets" not in s:
        raise OpError("该页（type=%s）没有 bullets 列表" % s.get("type"))
    return "bullets"


def _norm_item(x):
    return {"text": x, "level": 0} if isinstance(x, str) else x


def apply_op(spec, op):
    if not isinstance(op, dict) or "op" not in op:
        raise OpError("操作必须是带 op 字段的对象: %r" % (op,))
    name = op["op"]
    if name == "set_title":
        _slide(spec, op["slide"])["title"] = str(op["title"])
    elif name == "set_subtitle":
        _slide(spec, op["slide"])["subtitle"] = str(op["subtitle"])
    elif name == "set_notes":
        _slide(spec, op["slide"])["notes"] = str(op["notes"])
    elif name == "set_source":
        _slide(spec, op["slide"])["source"] = str(op["source"])
    elif name == "set_text":
        _slide(spec, op["slide"])["text"] = str(op["text"])
    elif name == "set_caption":
        _slide(spec, op["slide"])["caption"] = str(op["caption"])
    elif name == "set_layout":
        _slide(spec, op["slide"])["layout"] = str(op["layout"])
    elif name == "set_bullet":
        s = _slide(spec, op["slide"])
        key = _bullet_slot(s, op.get("side"))
        items = s[key]
        i = op["index"]
        if not isinstance(i, int) or i < 0 or i >= len(items):
            raise OpError("set_bullet index 越界: %r（该列 %d 条）" % (i, len(items)))
        old = _norm_item(items[i])
        items[i] = {"text": str(op["text"]), "level": int(op.get("level", old.get("level", 0)))}
    elif name == "add_bullet":
        s = _slide(spec, op["slide"])
        key = _bullet_slot(s, op.get("side"))
        items = s.setdefault(key, [])
        it = {"text": str(op["text"]), "level": int(op.get("level", 0))}
        if op.get("index") is None:
            items.append(it)
        else:
            i = op["index"]
            if not isinstance(i, int) or i < 0 or i > len(items):
                raise OpError("add_bullet index 越界: %r" % (i,))
            items.insert(i, it)
    elif name == "remove_bullet":
        s = _slide(spec, op["slide"])
        key = _bullet_slot(s, op.get("side"))
        items = s[key]
        i = op["index"]
        if not isinstance(i, int) or i < 0 or i >= len(items):
            raise OpError("remove_bullet index 越界: %r（该列 %d 条）" % (i, len(items)))
        items.pop(i)
    elif name == "replace_text":
        find = str(op["find"])
        rep = str(op["replace"])
        if not find:
            raise OpError("replace_text 的 find 不能为空")
        hit = 0

        def walk(x):
            nonlocal hit
            if isinstance(x, str):
                if find in x:
                    hit += x.count(find)
                    return x.replace(find, rep)
                return x
            if isinstance(x, list):
                return [walk(v) for v in x]
            if isinstance(x, dict):
                return {k: walk(v) for k, v in x.items()}
            return x

        if op.get("slide") is not None:
            pg = _slide(spec, op["slide"])
            for k in list(pg.keys()):
                pg[k] = walk(pg[k])
        else:
            for k in list(spec.keys()):
                spec[k] = walk(spec[k])
        if hit == 0:
            raise OpError("replace_text 未命中: %r" % find)
    elif name == "set_field":
        path = op.get("path")
        if not isinstance(path, list) or not path:
            raise OpError("set_field 需要 path 数组")
        cur = spec
        for k in path[:-1]:
            if isinstance(k, int):
                cur = cur[k]
            else:
                cur = cur.setdefault(k, {})
        cur[path[-1]] = op["value"]
    elif name == "merge_theme":
        th = op.get("theme")
        if not isinstance(th, dict):
            raise OpError("merge_theme 需要 theme 对象")
        dst = spec.setdefault("theme", {})
        for k, v in th.items():
            if isinstance(v, dict) and isinstance(dst.get(k), dict):
                dst[k].update(v)
            else:
                dst[k] = v
    elif name == "move_slide":
        slides = spec.get("slides") or []
        a, b = op["from"], op["to"]
        if not (1 <= a <= len(slides) and 1 <= b <= len(slides)):
            raise OpError("move_slide 越界: %r -> %r（共 %d 页）" % (a, b, len(slides)))
        item = slides.pop(a - 1)
        slides.insert(b - 1, item)
    elif name == "delete_slide":
        slides = spec.get("slides") or []
        i = op["slide"]
        if not (1 <= i <= len(slides)):
            raise OpError("delete_slide 越界: %r" % i)
        if len(slides) <= 1:
            raise OpError("不能删除最后一页")
        slides.pop(i - 1)
    elif name == "duplicate_slide":
        slides = spec.get("slides") or []
        i = op["slide"]
        if not (1 <= i <= len(slides)):
            raise OpError("duplicate_slide 越界: %r" % i)
        slides.insert(i, copy.deepcopy(slides[i - 1]))
    else:
        raise OpError("未知操作: %s" % name)


def _rel(a, b, path=""):
    """递归比较两个 JSON 值，返回差异列表。"""
    out = []
    if type(a) is not type(b) and not (isinstance(a, (int, float)) and isinstance(b, (int, float))):
        return [{"path": path, "from": a, "to": b}]
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            p = "%s.%s" % (path, k) if path else k
            if k not in a:
                out.append({"path": p, "from": None, "to": b[k]})
            elif k not in b:
                out.append({"path": p, "from": a[k], "to": None})
            else:
                out += _rel(a[k], b[k], p)
    elif isinstance(a, list):
        if a == b:
            return []
        if all(isinstance(x, str) for x in a) and all(isinstance(x, str) for x in b):
            out.append({"path": path, "from": a, "to": b})
        else:
            if len(a) != len(b):
                out.append({"path": path + ".length", "from": len(a), "to": len(b)})
            for i in range(min(len(a), len(b))):
                out += _rel(a[i], b[i], "%s[%d]" % (path, i))
            for i in range(len(a), len(b)):
                out.append({"path": "%s[%d]" % (path, i), "from": None, "to": b[i]})
            for i in range(len(b), len(a)):
                out.append({"path": "%s[%d]" % (path, i), "from": a[i], "to": None})
    else:
        if a != b:
            out.append({"path": path, "from": a, "to": b})
    return out


def diff_specs(a, b):
    res = {"top_level": _rel({k: v for k, v in a.items() if k != "slides"},
                             {k: v for k, v in b.items() if k != "slides"}),
           "slides": []}
    sa, sb = a.get("slides") or [], b.get("slides") or []
    if len(sa) != len(sb):
        res["n_slides"] = {"from": len(sa), "to": len(sb)}
    for i in range(max(len(sa), len(sb))):
        if i >= len(sa):
            res["slides"].append({"slide": i + 1, "change": "added", "title": sb[i].get("title", "")})
            continue
        if i >= len(sb):
            res["slides"].append({"slide": i + 1, "change": "removed", "title": sa[i].get("title", "")})
            continue
        d = _rel(sa[i], sb[i])
        if d:
            res["slides"].append({"slide": i + 1, "change": "modified", "title": sb[i].get("title", sa[i].get("title", "")),
                                  "fields": d})
    res["summary"] = {
        "top_level_fields": len(res["top_level"]),
        "slides_changed": len(res["slides"]),
        "fields_changed": sum(len(x.get("fields") or []) for x in res["slides"]) + len(res["top_level"]),
    }
    return res


def build_version(work, v, template=None):
    """用 slides_engine 的 build 子命令渲染该版本，返回 (ok, report_or_error)。"""
    cmd = [sys.executable, ENGINE, "build", "--spec", spec_path(work, v), "--out", deck_path(work, v),
           "--report", os.path.join(ver_dir(work, v), "build.json")]
    if template:
        cmd += ["--template", template]
    p = subprocess.run(cmd, capture_output=True, text=True,
                       env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), timeout=300)
    if p.returncode != 0:
        return False, {"error": (p.stderr or p.stdout or "").strip()[-2000:], "exit": p.returncode}
    try:
        return True, json.load(open(os.path.join(ver_dir(work, v), "build.json"), encoding="utf-8"))
    except Exception as e:  # pragma: no cover
        return False, {"error": "build report unreadable: %s" % e}


def _summary_entry(st, v, reason, ops, parent, report):
    return {
        "version": v,
        "parent": parent,
        "reason": reason,
        "ops_applied": len(ops or []),
        "ops": ops or [],
        "spec_sha256": sha256_file(spec_path(st, v)),
        "deck_sha256": sha256_file(deck_path(st, v)) if os.path.exists(deck_path(st, v)) else None,
        "n_slides": report.get("n_slides") if report else None,
        "warnings": report.get("warnings", []) if report else [],
        "theme_source": report.get("theme_source") if report else None,
        "created_at": now(),
    }


def cmd_init(args):
    work = os.path.abspath(args.work)
    os.makedirs(os.path.join(work, "versions"), exist_ok=True)
    spec = json.load(open(args.spec, encoding="utf-8"))
    st = {"schema": "edit_cycle/1.0", "work": work, "template": os.path.abspath(args.template) if args.template else None,
          "current": 1, "versions": [], "events": []}
    v = 1
    os.makedirs(ver_dir(work, v), exist_ok=True)
    with open(spec_path(work, v), "w", encoding="utf-8", newline="\n") as f:
        json.dump(spec, f, ensure_ascii=False, indent=2)
    ok, rep = build_version(work, v, st["template"])
    if not ok:
        print(json.dumps({"ok": False, "stage": "build", "detail": rep}, ensure_ascii=False))
        return 1
    st["versions"].append(_summary_entry(work, v, args.reason or "init", [], None, rep))
    st["events"].append({"at": now(), "event": "init", "to": v})
    save_state(work, st)
    print(json.dumps({"ok": True, "current": 1, "n_slides": rep["n_slides"], "warnings": rep["warnings"]},
                     ensure_ascii=False))
    return 0


def cmd_apply(args):
    work = os.path.abspath(args.work)
    st = load_state(work)
    cur = st["current"]
    spec = json.load(open(spec_path(work, cur), encoding="utf-8"))
    raw = json.load(open(args.ops, encoding="utf-8")) if args.ops else {"ops": []}
    if isinstance(raw, list):
        ops, reason = raw, (args.reason or "")
    else:
        ops, reason = raw.get("ops", []), (args.reason or raw.get("reason") or "")
    if args.reason:
        reason = args.reason
    if not reason:
        print(json.dumps({"ok": False, "error": "apply 需要 --reason 或 ops 文件里的 reason，记录修改动机"}, ensure_ascii=False))
        return 1
    new = copy.deepcopy(spec)
    try:
        for i, op in enumerate(ops, 1):
            try:
                apply_op(new, op)
            except OpError as e:
                raise OpError("第 %d 个操作失败: %s" % (i, e))
    except Exception as e:
        print(json.dumps({"ok": False, "stage": "apply_ops", "error": str(e), "current_unchanged": cur}, ensure_ascii=False))
        return 1
    v = max(x["version"] for x in st["versions"]) + 1
    tpl = os.path.abspath(args.template) if args.template else st.get("template")
    os.makedirs(ver_dir(work, v), exist_ok=True)
    with open(spec_path(work, v), "w", encoding="utf-8", newline="\n") as f:
        json.dump(new, f, ensure_ascii=False, indent=2)
    ok, rep = build_version(work, v, tpl)
    if not ok:
        st["events"].append({"at": now(), "event": "apply_failed", "from": cur, "candidate": v, "reason": reason})
        save_state(work, st)
        print(json.dumps({"ok": False, "stage": "build", "detail": rep, "current_unchanged": cur}, ensure_ascii=False))
        return 1
    entry = _summary_entry(work, v, reason, ops, cur, rep)
    prev = [x for x in st["versions"] if x["version"] == cur][0]
    d = diff_specs(spec, new)
    entry["diff_summary"] = d["summary"]
    st["versions"].append(entry)
    st["current"] = v
    st["events"].append({"at": now(), "event": "apply", "from": cur, "to": v, "reason": reason})
    save_state(work, st)
    print(json.dumps({"ok": True, "from": cur, "current": v, "reason": reason, "n_slides": rep["n_slides"],
                      "warnings_before": len(prev.get("warnings") or []), "warnings_after": len(rep["warnings"]),
                      "diff_summary": d["summary"], "deck_sha256": entry["deck_sha256"]}, ensure_ascii=False))
    return 0


def _load_ver_spec(st, work, v):
    if not any(x["version"] == v for x in st["versions"]):
        raise OpError("版本 v%s 不存在" % v)
    return json.load(open(spec_path(work, v), encoding="utf-8"))


def cmd_diff(args):
    work = os.path.abspath(args.work)
    st = load_state(work)
    a, b = args.from_v, args.to_v
    d = diff_specs(_load_ver_spec(st, work, a), _load_ver_spec(st, work, b))
    va = [x for x in st["versions"] if x["version"] == a][0]
    vb = [x for x in st["versions"] if x["version"] == b][0]
    d.update({"from": a, "to": b,
              "deck_changed": va.get("deck_sha256") != vb.get("deck_sha256"),
              "warnings_delta": len(vb.get("warnings") or []) - len(va.get("warnings") or []),
              "reason_of_to": vb.get("reason")})
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
    print(json.dumps(d, ensure_ascii=False))
    return 0


def cmd_log(args):
    work = os.path.abspath(args.work)
    st = load_state(work)
    out = {"schema": "edit_cycle/1.0", "current": st["current"], "template": st.get("template"),
           "versions": st["versions"], "events": st.get("events", []), "exported_at": now()}
    p = args.out or os.path.join(work, "change_log.json")
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps({"ok": True, "path": p, "current": st["current"], "n_versions": len(st["versions"])},
                     ensure_ascii=False))
    return 0


def cmd_rollback(args):
    work = os.path.abspath(args.work)
    st = load_state(work)
    to = args.to
    if not any(x["version"] == to for x in st["versions"]):
        print(json.dumps({"ok": False, "error": "版本 v%s 不存在" % to}, ensure_ascii=False))
        return 1
    frm = st["current"]
    st["current"] = to
    st["events"].append({"at": now(), "event": "rollback", "from": frm, "to": to, "reason": args.reason or ""})
    save_state(work, st)
    print(json.dumps({"ok": True, "from": frm, "current": to}, ensure_ascii=False))
    return 0


def cmd_show(args):
    work = os.path.abspath(args.work)
    st = load_state(work)
    v = args.version or st["current"]
    try:
        spec = _load_ver_spec(st, work, v)
    except OpError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 1
    out = {"version": v, "case_id": spec.get("case_id"), "slides": [{"index": i + 1, "type": s.get("type"),
                                                                     "title": s.get("title", "")}
                                                                    for i, s in enumerate(spec.get("slides") or [])]}
    print(json.dumps(out, ensure_ascii=False))
    return 0


def main():
    ap = argparse.ArgumentParser(description="学术 PPT 多轮编辑版本管理")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init"); p.add_argument("--spec", required=True); p.add_argument("--work", required=True)
    p.add_argument("--template"); p.add_argument("--reason")
    p = sub.add_parser("apply"); p.add_argument("--work", required=True); p.add_argument("--ops")
    p.add_argument("--reason"); p.add_argument("--template")
    p = sub.add_parser("diff"); p.add_argument("--work", required=True)
    p.add_argument("--from", dest="from_v", type=int, required=True); p.add_argument("--to", dest="to_v", type=int, required=True)
    p.add_argument("--out")
    p = sub.add_parser("log"); p.add_argument("--work", required=True); p.add_argument("--out")
    p = sub.add_parser("rollback"); p.add_argument("--work", required=True); p.add_argument("--to", type=int, required=True)
    p.add_argument("--reason")
    p = sub.add_parser("show"); p.add_argument("--work", required=True); p.add_argument("--version", type=int)
    args = ap.parse_args()
    fn = {"init": cmd_init, "apply": cmd_apply, "diff": cmd_diff, "log": cmd_log, "rollback": cmd_rollback, "show": cmd_show}[args.cmd]
    try:
        sys.exit(fn(args))
    except OpError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
