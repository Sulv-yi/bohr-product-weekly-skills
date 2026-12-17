#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""extract_paper.py - extract per-page text, captions, metadata and images from a paper PDF.

Uses poppler CLI tools: pdfinfo, pdftotext -layout (per page), pdfimages -list / -png.
Falls back to pypdf for text when pdftotext is unavailable.  Only extracts what is
actually present in the PDF; never synthesizes text or captions.

Exit codes: 0 success, 2 missing/encrypted/unreadable PDF or required tool failure.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from deck_core import image_dimensions_file, sha256_file, now_iso
except Exception:  # pragma: no cover - standalone safety
    import hashlib
    import struct

    def sha256_file(path):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for c in iter(lambda: f.read(1 << 20), b""):
                h.update(c)
        return h.hexdigest()

    def now_iso():
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def image_dimensions_file(path):
        with open(path, "rb") as f:
            d = f.read()
        if d[:8] == b"\x89PNG\r\n\x1a\n" and len(d) >= 24:
            w, h = struct.unpack(">II", d[16:24])
            return w, h, "png"
        if d[:2] == b"\xff\xd8":
            return None, None, "jpeg"
        return None, None, None


class ExtractionError(Exception):
    pass


CAPTION_RE = re.compile(
    r"^\s*(Figure|Fig\.?|FIGURE|Table|TABLE|\u56fe|\u8868)\s*(\d+[A-Za-z]?)\s*(?:[:：.\-–—|]\s*)?(.*)$")
CAPTION_SEP_RE = re.compile(
    r"^\s*(Figure|Fig\.?|FIGURE|Table|TABLE|\u56fe|\u8868)\s*(\d+[A-Za-z]?)\s*[:：.\-–—|]\s*(\S.*)$")
CAPTION_LOOSE_RE = re.compile(
    r"^\s*(Figure|Fig\.?|FIGURE|Table|TABLE|\u56fe|\u8868)\s*(\d+[A-Za-z]?)\.\s+(\S.*)$")


def _run(cmd, timeout=120):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise ExtractionError("required tool not found: %s" % cmd[0])
    except subprocess.TimeoutExpired:
        raise ExtractionError("tool timed out after %ss: %s" % (timeout, " ".join(cmd[:3])))
    except Exception as e:
        raise ExtractionError("tool execution failed (%s): %s" % (cmd[0], e))


def _norm_label(prefix, num):
    p = prefix.strip().lower()
    if p.startswith("fig"):
        return "Figure", "figure"
    if p == "table":
        return "Table", "table"
    if p == "\u56fe":
        return "\u56fe", "figure"
    if p == "\u8868":
        return "\u8868", "table"
    return prefix.strip(), ("figure" if p.startswith("fig") or p == "\u56fe" else "table")


def extract_captions_from_text(text, page_no):
    """Extract caption candidates from page text. Only lines with a real label + separator
    (or a clearly captioned following line) are kept; continuation lines are appended."""
    lines = text.splitlines()
    out = []
    seen = set()
    i = 0
    while i < len(lines):
        line = lines[i]
        m = CAPTION_SEP_RE.match(line) or CAPTION_LOOSE_RE.match(line)
        if not m:
            i += 1
            continue
        prefix, num, first = m.group(1), m.group(2), m.group(3).strip()
        label, ctype = _norm_label(prefix, num)
        label_full = "%s %s" % (label, num)
        parts = []
        if first:
            parts.append(first)
        j = i + 1
        # continuation lines: stop on blank line, next caption, or after 4 lines
        while j < len(lines) and len(parts) < 5:
            nxt = lines[j].strip()
            if not nxt:
                break
            if CAPTION_SEP_RE.match(lines[j]) or CAPTION_LOOSE_RE.match(lines[j]):
                break
            # if the caption already ends with sentence punctuation, a following line is body text
            if parts and parts[-1].rstrip().endswith((".", "\u3002", "!", "?")):
                break
            # stop if the line looks like a new section heading (short and numbered)
            if re.match(r"^\d+(\.\d+)*\s+[A-Z][A-Za-z].*$", nxt) and len(parts) >= 2:
                break
            parts.append(nxt)
            j += 1
        cap_text = re.sub(r"\s+", " ", " ".join(parts)).strip()
        if cap_text:
            key = (page_no, label_full, cap_text[:80])
            if key not in seen:
                seen.add(key)
                out.append({"type": ctype, "label": label_full, "text": cap_text, "page": page_no})
            i = j
        else:
            i += 1
    return out


def parse_pdfinfo(stdout):
    meta = {}
    for line in stdout.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower().replace(" ", "_")
        meta[key] = v.strip()
    pages = None
    if meta.get("pages", "").isdigit():
        pages = int(meta["pages"])
    page_w = page_h = None
    m = re.search(r"([\d.]+)\s+x\s+([\d.]+)\s+pts", meta.get("page_size", ""))
    if m:
        page_w, page_h = float(m.group(1)), float(m.group(2))
    return meta, pages, page_w, page_h


def parse_pdfimages_list(stdout):
    """Parse `pdfimages -list` rows. Returns list of image dicts (non-smask)."""
    rows = []
    started = False
    for line in stdout.splitlines():
        s = line.strip()
        if not s:
            continue
        if not started:
            if s.lower().startswith("page") and "num" in s.lower():
                started = True
            continue
        parts = s.split()
        if len(parts) < 5 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        typ = parts[2]
        try:
            page = int(parts[0])
            num = int(parts[1])
            width = int(parts[3])
            height = int(parts[4])
        except ValueError:
            continue
        rows.append({"page": page, "num": num, "type": typ, "list_width": width,
                     "list_height": height, "is_mask": typ in ("smask", "mask")})
    return rows


def _extract_with_pypdf(path):
    pages = []
    meta = {}
    try:
        try:
            from pypdf import PdfReader
        except Exception:
            from PyPDF2 import PdfReader
    except Exception:
        raise ExtractionError("pdftotext unavailable and pypdf/PyPDF2 not installed")
    try:
        reader = PdfReader(path)
        if getattr(reader, "is_encrypted", False):
            raise ExtractionError("PDF is encrypted and cannot be extracted")
        for i, page in enumerate(reader.pages, start=1):
            try:
                t = page.extract_text() or ""
            except Exception as e:
                raise ExtractionError("pypdf failed on page %d: %s" % (i, e))
            pages.append((i, t))
        info = getattr(reader, "metadata", None) or {}
        meta = {"title": str(info.get("/Title", "") or ""), "author": str(info.get("/Author", "") or "")}
    except ExtractionError:
        raise
    except Exception as e:
        raise ExtractionError("pypdf extraction failed: %s" % e)
    return meta, pages


def extract_paper(paper, out=None, assets_dir=None, work_dir=None):
    t0 = time.time()
    paper = os.path.abspath(paper)
    if not os.path.isfile(paper):
        raise ExtractionError("paper file not found: %s" % paper)
    out = os.path.abspath(out) if out else os.path.abspath(os.path.splitext(paper)[0] + "_source.json")
    out_parent = os.path.dirname(out)
    assets_dir = os.path.abspath(assets_dir) if assets_dir else os.path.join(out_parent, "paper_assets")
    if work_dir:
        os.makedirs(work_dir, exist_ok=True)
    ext = os.path.splitext(paper)[1].lower()
    warnings = []
    # ---------------- plain text / markdown ----------------
    if ext in (".txt", ".md", ".markdown"):
        try:
            with open(paper, "r", encoding="utf-8") as f:
                text = f.read()
        except Exception as e:
            raise ExtractionError("cannot read text file: %s" % e)
        text = text.replace("\r\n", "\n")
        pages = [{"page": 1, "text": text, "chars": len(text)}]
        caps = extract_captions_from_text(text, 1)
        result = {
            "schema_version": "1.0", "status": "ok", "source_type": "plain_text",
            "source": {"file": os.path.basename(paper), "sha256": sha256_file(paper), "bytes": os.path.getsize(paper)},
            "page_count": 1, "metadata": {"format": ext.lstrip(".")}, "pages": pages,
            "captions": caps, "assets": [], "assets_dir": os.path.relpath(assets_dir, out_parent).replace("\\", "/"),
            "full_text": text,
            "extraction": {"tools": ["stdlib-text"], "warnings": warnings,
                           "extracted_at": now_iso(), "duration_s": round(time.time() - t0, 3)},
        }
        os.makedirs(out_parent, exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        return result
    if ext != ".pdf":
        raise ExtractionError("unsupported input type '%s' (expected .pdf, .txt or .md)" % ext)
    # ---------------- PDF ----------------
    pdfinfo_exe = shutil.which("pdfinfo")
    pdftotext_exe = shutil.which("pdftotext")
    pdfimages_exe = shutil.which("pdfimages")
    if not pdfinfo_exe:
        raise ExtractionError("required tool not found: pdfinfo (poppler-utils)")
    res = _run([pdfinfo_exe, paper], timeout=60)
    if res.returncode != 0:
        stderr = (res.stderr or "").strip()
        if "password" in stderr.lower() or "encrypted" in stderr.lower():
            raise ExtractionError("PDF is encrypted (password required): %s" % stderr[:200])
        raise ExtractionError("pdfinfo failed (not a valid PDF?): %s" % (stderr[:200] or "exit %d" % res.returncode))
    meta_raw, pages_count, page_w, page_h = parse_pdfinfo(res.stdout)
    encrypted = str(meta_raw.get("encrypted", "")).strip().lower() == "yes"
    if encrypted:
        raise ExtractionError("PDF is encrypted; extraction refused (no password supplied)")
    if pages_count is None or pages_count < 1:
        raise ExtractionError("pdfinfo reported no pages for: %s" % os.path.basename(paper))
    metadata = {
        "title": meta_raw.get("title", ""), "author": meta_raw.get("author", ""),
        "subject": meta_raw.get("subject", ""), "keywords": meta_raw.get("keywords", ""),
        "creator": meta_raw.get("creator", ""), "producer": meta_raw.get("producer", ""),
        "creation_date": meta_raw.get("creationdate", ""), "mod_date": meta_raw.get("moddate", ""),
        "pdf_version": meta_raw.get("pdf_version", ""), "page_size_pt": [page_w, page_h],
        "page_count": pages_count, "encrypted": False,
    }
    pages = []
    tools_used = ["pdfinfo"]
    if pdftotext_exe:
        tools_used.append("pdftotext")
        for p in range(1, pages_count + 1):
            r = _run([pdftotext_exe, "-layout", "-enc", "UTF-8", "-f", str(p), "-l", str(p), paper, "-"], timeout=120)
            if r.returncode != 0:
                raise ExtractionError("pdftotext failed on page %d: %s" % (p, (r.stderr or "").strip()[:200]))
            text = r.stdout.replace("\x0c", "").replace("\r\n", "\n")
            pages.append((p, text))
    else:
        warnings.append("pdftotext not found; used pypdf fallback")
        meta2, pages = _extract_with_pypdf(paper)
        tools_used.append("pypdf")
        for k, v in meta2.items():
            if v and not metadata.get(k):
                metadata[k] = v
    empty_pages = []
    page_list = []
    captions = []
    for p, text in pages:
        if not text.strip():
            empty_pages.append(p)
        page_list.append({"page": p, "text": text, "chars": len(text)})
        captions.extend(extract_captions_from_text(text, p))
    if empty_pages:
        warnings.append("pages with no extractable text (possibly scanned/image-only): %s" % empty_pages)
    # ---------------- images ----------------
    assets = []
    list_rows = []
    pdfimages_available = False
    if pdfimages_exe:
        pdfimages_available = True
        r = _run([pdfimages_exe, "-list", paper], timeout=120)
        if r.returncode != 0:
            raise ExtractionError("pdfimages -list failed: %s" % (r.stderr or "").strip()[:200])
        list_rows = parse_pdfimages_list(r.stdout)
        image_rows = [x for x in list_rows if not x["is_mask"]]
        os.makedirs(assets_dir, exist_ok=True)
        # remove previous extracted files with our prefix to avoid stale mapping
        for f in os.listdir(assets_dir):
            if re.match(r"^img-\d+\.(png|jpg|jpeg|ppm|pbm)$", f, re.I):
                try:
                    os.remove(os.path.join(assets_dir, f))
                except OSError:
                    pass
        tmp_dir = tempfile.mkdtemp(prefix="pdfimg_", dir=work_dir) if work_dir else tempfile.mkdtemp(prefix="pdfimg_")
        try:
            r = _run([pdfimages_exe, "-png", "-f", "1", "-l", str(pages_count), paper, os.path.join(tmp_dir, "img")], timeout=300)
            if r.returncode != 0:
                raise ExtractionError("pdfimages extraction failed: %s" % (r.stderr or "").strip()[:200])
            produced = sorted(f for f in os.listdir(tmp_dir) if re.match(r"^img-\d+\.png$", f))
            for idx, fname in enumerate(produced):
                src = os.path.join(tmp_dir, fname)
                dst = os.path.join(assets_dir, fname)
                shutil.copyfile(src, dst)
                w, h, ext2 = image_dimensions_file(dst)
                row = image_rows[idx] if idx < len(image_rows) else None
                rel = os.path.relpath(dst, out_parent).replace("\\", "/")
                assets.append({"file": rel, "page": row["page"] if row else None,
                               "width": w, "height": h, "ext": ext2 or "png",
                               "bytes": os.path.getsize(dst), "sha256": sha256_file(dst),
                               "pdfimages_num": row["num"] if row else None})
            if len(produced) != len(image_rows):
                warnings.append("pdfimages produced %d image files for %d listed image objects; page mapping is best-effort"
                                % (len(produced), len(image_rows)))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        tools_used.append("pdfimages")
    else:
        warnings.append("pdfimages not found; image assets were not extracted")
    result = {
        "schema_version": "1.0", "status": "ok", "source_type": "pdf",
        "source": {"file": os.path.basename(paper), "sha256": sha256_file(paper), "bytes": os.path.getsize(paper)},
        "page_count": pages_count, "metadata": metadata,
        "pages": page_list, "captions": captions, "assets": assets,
        "assets_dir": os.path.relpath(assets_dir, out_parent).replace("\\", "/"),
        "full_text": "\n\n".join(p["text"] for p in page_list),
        "extraction": {"tools": tools_used, "pdfimages_available": pdfimages_available,
                       "pdfimages_list_count": len(list_rows),
                       "empty_pages": empty_pages, "warnings": warnings,
                       "extracted_at": now_iso(), "duration_s": round(time.time() - t0, 3)},
    }
    os.makedirs(out_parent, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description="Extract paper PDF text, captions, metadata and images to JSON.")
    ap.add_argument("--paper", required=True, help="input paper.pdf (or .txt/.md)")
    ap.add_argument("--out", required=True, help="output paper_source.json")
    ap.add_argument("--assets-dir", default=None, help="directory for extracted images (default: <out_dir>/paper_assets)")
    ap.add_argument("--work-dir", default=None, help="optional scratch directory")
    args = ap.parse_args(argv)
    try:
        res = extract_paper(args.paper, args.out, args.assets_dir, args.work_dir)
    except ExtractionError as e:
        msg = str(e)
        try:
            os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
            with open(args.out, "w", encoding="utf-8") as f:
                json.dump({"status": "error", "error": msg, "paper": os.path.basename(args.paper)}, f,
                          ensure_ascii=False, indent=2)
        except Exception:
            pass
        sys.stderr.write("ERROR: %s\n" % msg)
        return 2
    except Exception as e:
        sys.stderr.write("ERROR: unexpected extraction failure: %s\n" % e)
        return 2
    print(json.dumps({"status": "ok", "out": os.path.basename(args.out), "page_count": res["page_count"],
                      "captions": len(res["captions"]), "assets": len(res["assets"]),
                      "warnings": res["extraction"]["warnings"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
