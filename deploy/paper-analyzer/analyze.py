#!/usr/bin/env python3
"""
paper-analyzer: generate an "analysis" for research papers in a Calibre library
and store it in a custom column, without modifying Calibre-Web-Automated.

How it fits in:
  - CWA (stock, from ../docker-compose.yml) ingests PDFs into the Calibre library.
  - This script runs on the EVO-X3 host, scans the library for books whose
    `#analysis` column is still empty, extracts the paper's text, asks a local
    LLM (the EVO-X3's own model, via an OpenAI-compatible endpoint) for a
    structured analysis, and writes it back with `calibredb`.
  - CWA then shows that analysis on the book page and serves it over OPDS /
    KOReader sync, so it reaches the Kindle alongside the paper.

It talks to the library the same way CWA does internally: the official
`calibredb` CLI against the on-disk library path. Run it when ingest is idle
(e.g. once a minute); calibredb takes its own lock on metadata.db.

Prerequisites on the host:
  - calibre (provides `calibredb`):   sudo apt install calibre         (or the .run installer)
  - poppler-utils (provides pdftotext): sudo apt install poppler-utils
  - python3 (stdlib only; no pip packages needed)
  - the `#analysis` custom column must exist (see ../README.md):
        calibredb add_custom_column --library-path <lib> analysis "Analysis" comments

Configuration (environment variables):
  CALIBRE_LIBRARY   path to the library dir mounted at /calibre-library   (required)
  LLM_BASE_URL      OpenAI-compatible base, e.g. http://localhost:11434/v1 (Ollama)
                                                  or http://localhost:8000/v1 (vLLM)
  LLM_MODEL         model name, e.g. qwen3:14b                             (required)
  LLM_API_KEY       bearer token if your endpoint needs one               (optional)
  ANALYSIS_COLUMN   custom column lookup name          (default: #analysis)
  MAX_CHARS         chars of paper text sent to the LLM (default: 16000)
  POLL_SECONDS      0 = run once and exit; >0 = loop    (default: 0)
  DRY_RUN           "1" = print, don't write            (default: 0)

This is a scaffold: the prompt and field handling are meant to be reviewed and
tuned on the box before you trust it on the whole library.
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

LIB = os.environ.get("CALIBRE_LIBRARY")
BASE = os.environ.get("LLM_BASE_URL", "http://localhost:11434/v1").rstrip("/")
MODEL = os.environ.get("LLM_MODEL")
API_KEY = os.environ.get("LLM_API_KEY", "")
COL = os.environ.get("ANALYSIS_COLUMN", "#analysis")
MAX_CHARS = int(os.environ.get("MAX_CHARS", "16000"))
POLL = int(os.environ.get("POLL_SECONDS", "0"))
DRY = os.environ.get("DRY_RUN", "0") == "1"

PROMPT = (
    "You are summarising an academic/technical paper for a personal reading "
    "library. Write a concise analysis in Markdown with these sections: "
    "**Problem**, **Approach**, **Key results** (with the concrete numbers the "
    "paper reports), **Limitations**, and **Why it matters**. Be faithful to the "
    "text; do not invent results. Keep it under 400 words.\n\nPAPER TEXT:\n"
)


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def calibredb(*args):
    """Run calibredb against the library; return stdout (raises on failure)."""
    cmd = ["calibredb", "--library-path", LIB, *args]
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def books_needing_analysis():
    """Book ids that have a PDF/EPUB format but an empty analysis column."""
    out = calibredb("list", "--for-machine", "--fields", f"id,formats,{COL}")
    rows = json.loads(out)
    todo = []
    for b in rows:
        analysis = (b.get(COL) or b.get(COL.lstrip("#")) or "")
        fmts = b.get("formats") or []
        if not str(analysis).strip() and fmts:
            todo.append((b["id"], fmts))
    return todo


def extract_text(formats):
    """Pull text from the first PDF (preferred) else EPUB format path."""
    pdf = next((f for f in formats if f.lower().endswith(".pdf")), None)
    src = pdf or (formats[0] if formats else None)
    if not src:
        return ""
    if src.lower().endswith(".pdf"):
        try:
            r = subprocess.run(
                ["pdftotext", "-q", "-nopgbrk", src, "-"],
                check=True, capture_output=True, text=True,
            )
            return r.stdout[:MAX_CHARS]
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            log(f"  pdftotext failed for {src}: {e}")
            return ""
    # non-PDF: leave extraction to a future handler
    return ""


def ask_llm(text):
    body = json.dumps({
        "model": MODEL,
        "messages": [{"role": "user", "content": PROMPT + text}],
        "temperature": 0.2,
        "stream": False,
    }).encode()
    req = urllib.request.Request(
        f"{BASE}/chat/completions", data=body,
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {API_KEY}"} if API_KEY else {})},
    )
    with urllib.request.urlopen(req, timeout=600) as resp:
        data = json.load(resp)
    return data["choices"][0]["message"]["content"].strip()


def write_analysis(book_id, md):
    if DRY:
        log(f"  [dry-run] would set {COL} on book {book_id} ({len(md)} chars)")
        return
    calibredb("set_metadata", str(book_id), "--field", f"{COL}:{md}")
    log(f"  wrote {COL} on book {book_id} ({len(md)} chars)")


def run_once():
    todo = books_needing_analysis()
    log(f"{len(todo)} book(s) need analysis")
    for book_id, fmts in todo:
        log(f"book {book_id}: extracting text...")
        text = extract_text(fmts)
        if len(text) < 200:
            log("  too little text extracted, skipping")
            continue
        try:
            md = ask_llm(text)
        except Exception as e:  # noqa: BLE001 - log and move on
            log(f"  LLM call failed: {e}")
            continue
        write_analysis(book_id, md)


def main():
    missing = [k for k, v in {"CALIBRE_LIBRARY": LIB, "LLM_MODEL": MODEL}.items() if not v]
    if missing:
        log("Missing required env: " + ", ".join(missing))
        sys.exit(2)
    if not os.path.isdir(LIB):
        log(f"CALIBRE_LIBRARY not found: {LIB}")
        sys.exit(2)
    if POLL <= 0:
        run_once()
        return
    log(f"polling every {POLL}s (Ctrl-C to stop)")
    while True:
        try:
            run_once()
        except Exception as e:  # noqa: BLE001 - keep the loop alive
            log(f"cycle error: {e}")
        time.sleep(POLL)


if __name__ == "__main__":
    main()
