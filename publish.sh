#!/usr/bin/env bash
# One-shot publish: create GitHub repo, push, enable Pages. Idempotent.
set -uo pipefail
cd /home/user34/AI_papers_bank

echo "== gh auth =="
gh auth status 2>&1 || { echo "NOT AUTHENTICATED"; exit 1; }
gh auth setup-git 2>&1 | tail -1

OWNER=$(gh api user -q .login)
echo "== owner: $OWNER =="

REPO="ai-papers-bank"
if gh repo view "$OWNER/$REPO" >/dev/null 2>&1; then
  echo "== repo exists, ensuring remote + push =="
  git remote remove origin 2>/dev/null
else
  echo "== creating repo =="
  git remote remove origin 2>/dev/null
  gh repo create "$REPO" --public --source=. --remote=origin --push 2>&1 | tail -2
fi
git remote add origin "https://github.com/$OWNER/$REPO.git" 2>/dev/null || true
git push -u origin main 2>&1 | tail -2

echo "== enabling Pages =="
gh api "repos/$OWNER/$REPO/pages" -X POST \
  -f "source[branch]=main" -f "source[path]=/" 2>&1 | jq -r '.html_url // .message // "created/existing"' || true

echo "== pages status =="
for i in 1 2 3 4 5 6; do
  st=$(gh api "repos/$OWNER/$REPO/pages" 2>/dev/null | jq -r '.status // "?"' )
  url=$(gh api "repos/$OWNER/$REPO/pages" 2>/dev/null | jq -r '.html_url // "?"')
  echo "  attempt $i: status=$st url=$url"
  [ "$st" = "built" ] && break
  sleep 10
done

echo "== public URL check =="
for i in 1 2 3 4 5 6 7 8; do
  code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 15 "$url/")
  echo "  $url/ -> $code"
  [ "$code" = "200" ] && break
  sleep 15
done
echo "PUBLISH DONE"