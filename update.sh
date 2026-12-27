#!/usr/bin/env bash
# AI Papers Bank — 12-hourly update job.
# Runs the pipeline (fetch → summarize → rank → write JSON), then publishes:
#   1. git commit + push  → GitHub Pages rebuilds the public site
#   2. tailscale serve    → keeps the local/tailnet copy in sync (same files)
set -uo pipefail

cd /home/user34/AI_papers_bank
LOG="pipeline/update.log"

{
  echo ""
  echo "=================== $(date -u '+%Y-%m-%d %H:%M:%S') UTC ==================="

  # 1. pipeline
  if python3 pipeline/update.py --papers 24 --models 12; then
    echo "[ok] pipeline finished"
  else
    echo "[warn] pipeline exited non-zero (keeping previous data)"
  fi

  # 1b. safety net: re-summarize anything not done by Qwen4 35B (no-op when clean)
  python3 pipeline/retry_summaries.py 2>&1 | tail -3

  # 2. make sure the local static server is up (tunnel + tailscale serve proxy to it)
  if ! pgrep -f "http.server 3210" >/dev/null; then
    nohup python3 -m http.server 3210 --directory /home/user34/AI_papers_bank \
      >/tmp/opencode/http.log 2>&1 &
    echo "[ok] (re)started static server on :3210"
  fi

  # 3. cloudflared quick-tunnel keep-alive (public URL; changes if restarted)
  TUNNEL_LOG=/tmp/opencode/cloudflared.log
  if ! pgrep -f "cloudflared tunnel --url http://127.0.0.1:3210" >/dev/null; then
    setsid nohup /home/user34/AI_papers_bank/bin/cloudflared tunnel \
      --url http://127.0.0.1:3210 --no-autoupdate > "$TUNNEL_LOG" 2>&1 < /dev/null &
    sleep 12
    newurl=$(grep -oE "https://[a-z0-9-]+\.trycloudflare\.com" "$TUNNEL_LOG" | head -1)
    echo "[ok] tunnel (re)started: ${newurl:-URL not found in log}"
    [ -n "$newurl" ] && echo "$newurl" > /home/user34/AI_papers_bank/data/tunnel.txt
  else
    echo "[ok] tunnel alive: $(cat /home/user34/AI_papers_bank/data/tunnel.txt 2>/dev/null)"
  fi

  # 4. publish via git (GitHub Pages)
  if git rev-parse --git-dir >/dev/null 2>&1; then
    git add -A
    if ! git diff --cached --quiet; then
      git -c user.name="AI Papers Bank" -c user.email="papers-bot@ai-papers-bank.local" \
        commit -m "chore: issue $(date -u +%F) $(date -u +%H:%M) UTC" -q
      if git push -q origin HEAD 2>&1; then
        echo "[ok] pushed to origin (GitHub Pages will rebuild)"
      else
        echo "[warn] git push failed — will retry on next run"
      fi
    else
      echo "[ok] no data changes to publish"
    fi
  fi

  # keep last 300 log lines
  tail -n 300 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
} >> "$LOG" 2>&1