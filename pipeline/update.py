#!/usr/bin/env python3
"""
AI Papers Bank — newsletter pipeline.

Every 12 hours this script:
  1. Pulls the latest AI papers from Hugging Face's daily-papers feed
     (community-ranked, with upvotes + abstracts + arXiv ids).
  2. Pulls trending models from the Hugging Face Hub API.
  3. Summarizes each top paper with a local LLM (Ollama / gemma3:27b),
     falling back to an extractive summary if the LLM is unavailable.
  4. Scores & ranks papers by a "trend score" (upvotes, recency,
     discussion, hot-topic keywords).
  5. Writes data/newsletter.json + data/history.json (the web app reads these).

Usage:  python3 pipeline/update.py [--papers N] [--no-llm]
"""

import argparse
import json
import math
import os
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(exist_ok=True)

HF_DAILY = "https://huggingface.co/api/daily_papers"
HF_MODELS = "https://huggingface.co/api/models"
OLLAMA_CHAT = "http://localhost:11434/api/chat"
OLLAMA_MODEL = "gemma3:27b"

# Primary summarizer: Qwen4 35B A3B (AtomicChat Q8_0) served by llama.cpp on
# :8888 — the same provider that powers the OpenCode agent. baseURL/apiKey are
# read from ~/.config/opencode/opencode.json at runtime so no secret lands in
# the (public) repo. Env vars QWEN_BASE_URL / QWEN_API_KEY override.
QWEN_MODEL = "qwen4-35b-a3b-uncensored"
QWEN_FALLBACK_BASE = "http://127.0.0.1:8888/v1"

# arXiv API is firewalled from this box; r.jina.ai proxies it (raw XML via
# X-Return-Format: text). If the proxy fails we simply continue with HF only.
JINA_PROXY = "https://r.jina.ai/"
ARXIV_QUERY = (
    "https://export.arxiv.org/api/query?search_query="
    + urllib.parse.quote(
        "cat:cs.AI OR cat:cs.CL OR cat:cs.LG OR cat:cs.CV OR cat:cs.NE OR cat:cs.MA"
    )
    + "&sortBy=submittedDate&sortOrder=descending&max_results=50"
)
ATOM = {"a": "http://www.w3.org/2005/Atom"}

UA = {"User-Agent": "AI-Papers-Bank/1.0 (newsletter bot)"}

HOT_KEYWORDS = [
    "llm", "large language model", "agent", "agentic", "reasoning",
    "multimodal", "vision-language", "diffusion", "reinforcement learning",
    "rlhf", "alignment", "benchmark", "transformer", "attention",
    "retrieval", "rag", "fine-tuning", "quantization", "distillation",
    "mixture of experts", "moe", "speech", "audio", "video", "robot",
    "code generation", "safety", "interpretability", "in-context",
    "chain of thought", "test-time", "scaling", "efficient", "open-source",
    "world model", "planning", "tool use", "memory", "guardrail",
]

SYSTEM_PROMPT = (
    "You are the editor of a popular AI research newsletter. "
    "You read a paper's title and abstract and write for smart practitioners "
    "who are not necessarily specialists. Be concrete, no fluff, no hedging. "
    "You always answer with valid JSON only."
)


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------

def hf_daily_papers(date_str: str | None = None, limit: int = 100) -> list[dict]:
    params = {"limit": limit}
    if date_str:
        params["date"] = date_str
    try:
        r = requests.get(HF_DAILY, params=params, headers=UA, timeout=30)
        r.raise_for_status()
        return r.json()
    except Exception as e:  # noqa: BLE001
        print(f"  ! daily_papers({date_str}) failed: {e}", file=sys.stderr)
        return []


def hf_trending_models(limit: int = 15) -> list[dict]:
    try:
        r = requests.get(
            HF_MODELS,
            params={"sort": "trendingScore", "direction": "-1", "limit": limit},
            headers=UA,
            timeout=30,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:  # noqa: BLE001
        print(f"  ! trending models failed: {e}", file=sys.stderr)
        return []


def arxiv_recent() -> list[dict]:
    """Freshest cs.AI/CL/LG/CV/NE/MA submissions via the jina proxy (raw XML)."""
    try:
        r = requests.get(
            JINA_PROXY + ARXIV_QUERY,
            headers={**UA, "X-Return-Format": "text"},
            timeout=60,
        )
        r.raise_for_status()
        root = ET.fromstring(r.text)
        out = []
        for e in root.findall("a:entry", ATOM):
            raw_id = (e.findtext("a:id", "", ATOM) or "").rsplit("/", 1)[-1]
            pid = re.sub(r"v\d+$", "", raw_id)
            title = re.sub(r"\s+", " ", e.findtext("a:title", "", ATOM) or "").strip()
            if not pid or not title:
                continue
            out.append({
                "id": pid,
                "title": title,
                "abstract": re.sub(r"\s+", " ", e.findtext("a:summary", "", ATOM) or "").strip(),
                "authors": [
                    (a.findtext("a:name", "", ATOM) or "").strip()
                    for a in e.findall("a:author", ATOM)
                ][:12],
                "upvotes": 0,
                "comments": 0,
                "published_at": e.findtext("a:published", "", ATOM),
                "source": "arxiv",
            })
        print(f"  {len(out)} recent papers from arXiv (via proxy)")
        return out
    except Exception as e:  # noqa: BLE001
        print(f"  ! arxiv proxy failed (continuing with HF only): {e}", file=sys.stderr)
        return []


def parse_date(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def collect_papers() -> tuple[list[dict], int]:
    """Merge HF daily papers (today+yesterday) with the freshest arXiv listings."""
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")

    raw: dict[str, dict] = {}
    for d in (today, yesterday):
        for item in hf_daily_papers(d):
            p = item.get("paper") or {}
            pid = p.get("id")
            if not pid or not p.get("title"):
                continue
            if pid not in raw:
                raw[pid] = {
                    "id": pid,
                    "title": re.sub(r"\s+", " ", p["title"]).strip(),
                    "abstract": re.sub(r"\s+", " ", (p.get("summary") or "")).strip(),
                    "authors": [
                        a.get("name", "") for a in (p.get("authors") or [])[:12]
                    ],
                    "upvotes": int(p.get("upvotes") or 0),
                    "comments": int(item.get("numComments") or 0),
                    "published_at": p.get("publishedAt"),
                    "source": "huggingface",
                }
    # freshest arXiv submissions (via jina proxy) — fills gaps HF hasn't picked up
    for p in arxiv_recent():
        raw.setdefault(p["id"], p)

    papers = list(raw.values())
    papers.sort(key=lambda x: (x["upvotes"], x["published_at"] or ""), reverse=True)
    return papers, len(papers)


def select_top(papers: list[dict], n: int) -> list[dict]:
    """~70% community-ranked HF papers + ~30% freshest arXiv submissions."""
    hf = [p for p in papers if p["source"] == "huggingface"]
    ax = [p for p in papers if p["source"] == "arxiv"]
    hf_top = hf[: max(1, int(n * 0.7))]
    chosen_ids = {p["id"] for p in hf_top}
    ax_fill = [p for p in ax if p["id"] not in chosen_ids][: n - len(hf_top)]
    return (hf_top + ax_fill)[:n]


# --------------------------------------------------------------------------
# Summarization (local LLM with extractive fallback)
# --------------------------------------------------------------------------

def extractive_summary(abstract: str, n_sentences: int = 3) -> str:
    sentences = re.split(r"(?<=[.!?])\s+", abstract)
    out = [s for s in sentences[:n_sentences] if len(s) > 30]
    return " ".join(out) or abstract[:400]


def keyword_tags(title: str, abstract: str) -> list[str]:
    text = (title + " " + abstract).lower()
    found = []
    for kw in HOT_KEYWORDS:
        if kw in text:
            label = kw.title() if kw not in ("llm", "rag", "rlhf", "moe") else kw.upper()
            found.append(label)
        if len(found) >= 5:
            break
    return found or ["AI"]


def parse_json_obj(text: str) -> dict | None:
    text = (text or "").strip()
    if text.startswith("{"):
        try:
            return json.loads(text)
        except Exception:  # noqa: BLE001
            pass
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:  # noqa: BLE001
            pass
    return None


def qwen_endpoint_cfg() -> tuple[str, str]:
    """baseURL + apiKey of the atomic-local provider, from the opencode config."""
    cfg_path = Path.home() / ".config" / "opencode" / "opencode.json"
    try:
        cfg = json.loads(cfg_path.read_text())
        st = cfg["providers"]["atomic-local"]["settings"]
        return st.get("baseURL") or QWEN_FALLBACK_BASE, st.get("apiKey") or ""
    except Exception:  # noqa: BLE001
        return (
            os.environ.get("QWEN_BASE_URL", QWEN_FALLBACK_BASE),
            os.environ.get("QWEN_API_KEY", ""),
        )


def qwen_available() -> bool:
    base, key = qwen_endpoint_cfg()
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        r = requests.get(base + "/models", headers=headers, timeout=6)
        r.raise_for_status()
        return any(QWEN_MODEL in (m.get("id") or "") for m in r.json().get("data", []))
    except Exception:  # noqa: BLE001
        return False


def qwen_summarize(title: str, abstract: str) -> dict | None:
    """Primary backend: Qwen4 35B A3B via the llama.cpp OpenAI-compatible API."""
    base, key = qwen_endpoint_cfg()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    payload = {
        "model": QWEN_MODEL,
        "temperature": 0.4,
        # headroom for reasoning_content + the JSON answer (finish_reason=length
        # used to truncate the JSON and force a gemma3 fallback)
        "max_tokens": 1500,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"Title: {title}\n\nAbstract:\n{abstract[:2400]}\n\n"
                    'Return JSON: {"summary": "2-3 plain-English sentences on '
                    'what the paper does and its main contribution", '
                    '"why_it_matters": "1 sentence on why an AI practitioner '
                    'should care", "tags": ["3-5 short topic tags"]}'
                ),
            },
        ],
    }
    for attempt in range(2):
        try:
            r = requests.post(
                base + "/chat/completions", json=payload, headers=headers, timeout=180
            )
            r.raise_for_status()
            obj = parse_json_obj(r.json()["choices"][0]["message"]["content"])
            if obj and obj.get("summary"):
                return {
                    "summary": str(obj["summary"]).strip(),
                    "why_it_matters": str(obj.get("why_it_matters", "")).strip(),
                    "tags": [str(t).strip() for t in (obj.get("tags") or [])[:6]],
                }
        except Exception as e:  # noqa: BLE001
            if attempt == 1:
                print(f"  ! qwen failed for '{title[:40]}': {e}", file=sys.stderr)
            time.sleep(2)
    return None


def gemma_summarize(title: str, abstract: str) -> dict | None:
    """Fallback backend: gemma3:27b via Ollama."""
    payload = {
        "model": OLLAMA_MODEL,
        "format": "json",
        "stream": False,
        "options": {"temperature": 0.4, "num_predict": 420},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"Title: {title}\n\nAbstract:\n{abstract[:2400]}\n\n"
                    'Return JSON: {"summary": "2-3 plain-English sentences on '
                    'what the paper does and its main contribution", '
                    '"why_it_matters": "1 sentence on why an AI practitioner '
                    'should care", "tags": ["3-5 short topic tags"]}'
                ),
            },
        ],
    }
    for attempt in range(2):
        try:
            r = requests.post(OLLAMA_CHAT, json=payload, timeout=180)
            r.raise_for_status()
            obj = parse_json_obj(r.json()["message"]["content"])
            if obj and obj.get("summary"):
                return {
                    "summary": str(obj["summary"]).strip(),
                    "why_it_matters": str(obj.get("why_it_matters", "")).strip(),
                    "tags": [str(t).strip() for t in (obj.get("tags") or [])[:6]],
                }
        except Exception as e:  # noqa: BLE001
            if attempt == 1:
                print(f"  ! gemma failed for '{title[:40]}': {e}", file=sys.stderr)
            time.sleep(2)
    return None


def summarize_all(papers: list[dict], backends: list[tuple[str, object]]) -> None:
    """Try each backend in order per paper; extractive as last resort."""
    total = len(papers)
    done = 0

    def work(i: int, p: dict) -> None:
        nonlocal done
        out = None
        for name, fn in backends:
            out = fn(p["title"], p["abstract"])  # type: ignore[operator]
            if out:
                out["backend"] = name
                break
        if out:
            p["summary_text"] = out["summary"]
            p["why_it_matters"] = out["why_it_matters"]
            p["tags"] = out["tags"] or keyword_tags(p["title"], p["abstract"])
            p["summarizer"] = out["backend"]
        else:
            p["summary_text"] = extractive_summary(p["abstract"])
            p["why_it_matters"] = ""
            p["tags"] = keyword_tags(p["title"], p["abstract"])
            p["summarizer"] = "extractive"
        done += 1
        if done % 5 == 0 or done == total:
            print(f"  summarized {done}/{total}")

    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = [ex.submit(work, i, p) for i, p in enumerate(papers)]
        for f in as_completed(futs):
            f.result()


# --------------------------------------------------------------------------
# Ranking
# --------------------------------------------------------------------------

def trend_score(p: dict, now: datetime) -> int:
    up = p["upvotes"]
    s_up = 45 * min(1.0, math.log10(up + 1) / math.log10(61))

    pub = parse_date(p["published_at"])
    if pub:
        age_h = max(0.0, (now - pub).total_seconds() / 3600)
        s_rec = 25 * max(0.0, 1 - age_h / 120)  # linear decay over 5 days
    else:
        s_rec = 10

    s_com = 10 * min(1.0, p["comments"] / 8)

    text = p["title"].lower()
    hits = sum(1 for kw in HOT_KEYWORDS if kw in text)
    s_kw = 20 * min(1.0, hits / 3)

    return max(1, min(100, round(s_up + s_rec + s_com + s_kw)))


def rank_papers(papers: list[dict], now: datetime) -> None:
    for p in papers:
        p["score"] = trend_score(p, now)
        p["url_abs"] = f"https://arxiv.org/abs/{p['id']}"
        p["url_pdf"] = f"https://arxiv.org/pdf/{p['id']}"
        p["url_hf"] = f"https://huggingface.co/papers/{p['id']}"
    papers.sort(key=lambda x: (-x["score"], -x["upvotes"]))
    for i, p in enumerate(papers, 1):
        p["rank"] = i


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def normalize_models(models: list[dict]) -> list[dict]:
    out = []
    for m in models:
        out.append({
            "id": m.get("id") or m.get("modelId"),
            "likes": m.get("likes", 0),
            "downloads": m.get("downloads", 0),
            "trending_score": m.get("trendingScore", 0),
            "pipeline_tag": m.get("pipeline_tag"),
            "tags": (m.get("tags") or [])[:8],
            "created_at": m.get("createdAt"),
            "url": f"https://huggingface.co/{m.get('id') or m.get('modelId')}",
        })
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--papers", type=int, default=24, help="papers to summarize/rank")
    ap.add_argument("--models", type=int, default=12, help="trending models to include")
    ap.add_argument(
        "--summarizer",
        choices=["auto", "qwen", "gemma", "extractive"],
        default="auto",
        help="auto: qwen4-35b (llama.cpp :8888) → gemma3:27b (ollama) → extractive",
    )
    ap.add_argument("--no-llm", action="store_true", help="alias for --summarizer extractive")
    args = ap.parse_args()

    now = datetime.now(timezone.utc)
    issue = now.strftime("%Y-%m-%d")

    print(f"[1/5] fetching HF daily papers ...")
    papers, scanned = collect_papers()
    if not papers:
        print("FATAL: no papers fetched", file=sys.stderr)
        sys.exit(1)
    print(f"  {scanned} unique papers collected")

    top = select_top(papers, args.papers)

    print(f"[2/5] fetching {args.models} trending models ...")
    models = normalize_models(hf_trending_models(args.models))
    print(f"  {len(models)} models")

    use_llm = not args.no_llm
    backends: list[tuple[str, object]] = []
    if use_llm:
        if args.summarizer in ("auto", "qwen"):
            if qwen_available():
                backends.append(("qwen4-35b", qwen_summarize))
            else:
                print("  ! qwen4-35b not reachable on :8888; trying gemma3")
        if args.summarizer in ("auto", "gemma"):
            try:
                r = requests.get("http://localhost:11434/api/tags", timeout=5)
                names = [m["name"] for m in r.json().get("models", [])]
                if any(n.startswith(OLLAMA_MODEL) for n in names):
                    backends.append(("gemma3-27b", gemma_summarize))
                else:
                    print(f"  ! {OLLAMA_MODEL} not in ollama ({names})")
            except Exception:  # noqa: BLE001
                print("  ! ollama unreachable")
    if not backends:
        print("  ! no LLM backends available; extractive summaries")

    print(f"[3/5] summarizing {len(top)} papers (backends: {[b[0] for b in backends] or ['extractive']}) ...")
    t0 = time.time()
    summarize_all(top, backends)
    print(f"  took {time.time() - t0:.0f}s")

    print("[4/5] ranking ...")
    rank_papers(top, now)

    all_slim = [
        {
            "id": p["id"], "title": p["title"], "upvotes": p["upvotes"],
            "comments": p["comments"], "published_at": p["published_at"],
            "url_abs": f"https://arxiv.org/abs/{p['id']}",
            "url_hf": f"https://huggingface.co/papers/{p['id']}",
        }
        for p in papers[:80]
    ]

    newsletter = {
        "issue": issue,
        "generated_at": now.isoformat(),
        "next_issue_at": (now + timedelta(hours=12)).isoformat(),
        "llm": backends[0][0] if backends else None,
        "sources": {
            "papers": "huggingface.co/api/daily_papers (today + yesterday) + arXiv cs.AI/CL/LG/CV/NE/MA (via proxy)",
            "models": "huggingface.co/api/models?sort=trendingScore",
        },
        "stats": {
            "papers_scanned": scanned,
            "papers_summarized": len(top),
            "models_tracked": len(models),
        },
        "trending_papers": top,
        "all_papers": all_slim,
        "trending_models": models,
    }

    (DATA_DIR / "newsletter.json").write_text(json.dumps(newsletter, indent=1, ensure_ascii=False))
    print(f"[5/5] wrote data/newsletter.json ({(DATA_DIR / 'newsletter.json').stat().st_size // 1024} KB)")

    # per-issue archive (the web app's issue picker reads these)
    issues_dir = DATA_DIR / "issues"
    issues_dir.mkdir(exist_ok=True)
    (issues_dir / f"{issue}.json").write_text(json.dumps(newsletter, indent=1, ensure_ascii=False))

    # history
    hist_path = DATA_DIR / "history.json"
    history = []
    if hist_path.exists():
        try:
            history = json.loads(hist_path.read_text())
        except Exception:  # noqa: BLE001
            history = []
    history = [h for h in history if h.get("issue") != issue]
    history.insert(0, {
        "issue": issue,
        "generated_at": now.isoformat(),
        "papers_summarized": len(top),
        "papers_scanned": scanned,
        "top_titles": [p["title"] for p in top[:5]],
    })
    hist_path.write_text(json.dumps(history[:60], indent=1, ensure_ascii=False))
    print(f"  history: {len(history[:60])} issues")
    print("DONE")


if __name__ == "__main__":
    main()