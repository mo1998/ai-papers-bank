#!/usr/bin/env python3
"""
Re-summarize any paper that wasn't summarized by Qwen4 35B.

Sweeps data/newsletter.json + data/issues/*.json; every paper whose
`summarizer` field isn't "qwen4-35b" (old "llm"/"gemma3-27b" labels, or
"extractive") is re-summarized with Qwen4 35B via the llama.cpp API and the
issue file is rewritten in place. Papers whose qwen call fails keep their old
summary and are reported.

Usage: python3 pipeline/retry_summaries.py [--dry-run]
"""

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from update import TARGET_BACKEND, keyword_tags, qwen_summarize  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def retry_file(path: Path, dry_run: bool) -> tuple[int, int]:
    nl = json.loads(path.read_text())
    papers = nl.get("trending_papers", [])
    stale = [p for p in papers if p.get("summarizer") != TARGET_BACKEND]
    if not stale:
        print(f"{path.name}: {len(papers)} papers — all {TARGET_BACKEND} ✓")
        return 0, 0
    print(f"{path.name}: {len(stale)}/{len(papers)} stale → retrying with {TARGET_BACKEND}")
    if dry_run:
        for p in stale:
            print(f"  would retry: {p['title'][:70]}")
        return len(stale), 0

    fixed = 0

    def work(p: dict) -> bool:
        out = qwen_summarize(p["title"], p.get("abstract", ""))
        if not out:
            return False
        p["summary_text"] = out["summary"]
        p["why_it_matters"] = out["why_it_matters"]
        p["tags"] = out["tags"] or keyword_tags(p["title"], p.get("abstract", ""))
        p["summarizer"] = TARGET_BACKEND
        return True

    with ThreadPoolExecutor(max_workers=3) as ex:
        results = list(ex.map(work, stale))

    for p, ok in zip(stale, results):
        mark = "✓" if ok else "✗ kept old"
        print(f"  {mark} {p['title'][:70]}")
        fixed += ok

    if all(p.get("summarizer") == TARGET_BACKEND for p in papers):
        nl["llm"] = TARGET_BACKEND
    path.write_text(json.dumps(nl, indent=1, ensure_ascii=False))
    return fixed, len(stale) - fixed


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    files = [DATA / "newsletter.json"] + sorted((DATA / "issues").glob("*.json"))
    t0 = time.time()
    total_fixed = total_failed = 0
    for f in files:
        if not f.exists():
            continue
        ok, bad = retry_file(f, args.dry_run)
        total_fixed += ok
        total_failed += bad
    print(f"\nDONE in {time.time() - t0:.0f}s — re-summarized: {total_fixed}, failed: {total_failed}")


if __name__ == "__main__":
    main()