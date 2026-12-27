# 🧠 AI Papers Bank

**Your hero AI newsletter** — trending AI research papers, summarized & ranked, plus
trending models from Hugging Face. **Refreshed every 12 hours** (00:00 & 12:00 UTC).

🌐 **Live:** https://mo1998.github.io/ai-papers-bank/
📦 **Source:** https://github.com/mo1998/ai-papers-bank
🚇 **Tunnel mirror:** see `data/tunnel.txt` (cloudflared quick tunnel → this box's `:3210`)

## How it works

```
 Hugging Face APIs                LLM backends (3 workers)
 ─────────────────                ────────────────────────
 daily_papers  ──┐                1. Qwen4 35B A3B  (llama.cpp :8888)
 trendingScore ──┤  pipeline/update.py  →  data/newsletter.json
                 └── fetch → summarize → rank ──  2. gemma3:27b   (Ollama)
                     (arXiv via proxy)             3. extractive
```

1. **Fetch** — `pipeline/update.py` pulls the last 12–24 h of AI papers from
   `huggingface.co/api/daily_papers` (today + yesterday, deduped) and the top
   trending models from `huggingface.co/api/models?sort=trendingScore`.
2. **Summarize** — each top paper's title+abstract goes to an LLM backend chain
   (3 parallel workers): **Qwen4 35B A3B Uncensored** (llama.cpp `:8888`, the
   `atomic-local` provider — baseURL/apiKey read from the opencode config at
   runtime) → fallback **gemma3:27b** (Ollama) → last resort: extractive summary.
3. **Rank** — trend score (0–100) = community upvotes (45) + recency (25) +
   discussion (10) + hot-topic keyword hits (20).
4. **Publish** — `update.sh` commits & pushes; GitHub Pages serves the site.
5. **Schedule** — an OpenCode automation cron fires `update.sh` every 12 h.

## Update manually

```bash
cd /home/user34/AI_papers_bank
./update.sh                 # full run + git push
python3 pipeline/update.py --papers 24 --no-llm          # quick, no LLM
python3 pipeline/update.py --summarizer gemma            # force gemma3:27b
```

Logs: `pipeline/update.log`.

## Layout

| Path | Purpose |
|---|---|
| `index.html`, `app.js`, `styles.css` | the web app (static, no build step) |
| `data/newsletter.json` | latest issue (read by the app) |
| `data/issues/<date>.json` | archive of past issues |
| `data/history.json` | issue index for the picker |
| `pipeline/update.py` | fetch → summarize → rank → write |
| `update.sh` | cron entrypoint: pipeline + git push |