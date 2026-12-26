#!/usr/bin/env bash
# Keeps the cloudflared quick tunnel + static server alive between 12h runs.
# Launched detached; also re-armed by update.sh.
set -u
REPO=/home/user34/AI_papers_bank
TUNNEL_LOG=/tmp/opencode/cloudflared.log
while true; do
  if ! pgrep -f "http.server 3210" >/dev/null; then
    nohup python3 -m http.server 3210 --directory "$REPO" >/tmp/opencode/http.log 2>&1 &
  fi
  if ! pgrep -f "cloudflared tunnel --url http://127.0.0.1:3210" >/dev/null; then
    setsid nohup "$REPO/bin/cloudflared" tunnel --url http://127.0.0.1:3210 --no-autoupdate \
      > "$TUNNEL_LOG" 2>&1 < /dev/null &
    sleep 12
    newurl=$(grep -oE "https://[a-z0-9-]+\.trycloudflare\.com" "$TUNNEL_LOG" | head -1)
    [ -n "$newurl" ] && echo "$newurl" > "$REPO/data/tunnel.txt"
    echo "$(date -u '+%F %T') tunnel restarted: $newurl" >> /tmp/opencode/tunnel_watch.log
  fi
  sleep 300
done