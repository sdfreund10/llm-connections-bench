#!/usr/bin/env bash
# Publish site/dist as a Cloudflare Worker with static assets (site/wrangler.toml).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SITE_DIR="$ROOT/site"

: "${CLOUDFLARE_API_TOKEN:?CLOUDFLARE_API_TOKEN is required}"
: "${CLOUDFLARE_ACCOUNT_ID:?CLOUDFLARE_ACCOUNT_ID is required}"

if [[ ! -d "$SITE_DIR/dist" ]]; then
  echo "Missing dist directory: $SITE_DIR/dist" >&2
  exit 1
fi

if command -v wrangler >/dev/null 2>&1; then
  WRANGLER=(wrangler)
else
  WRANGLER=(npx --yes wrangler@4)
fi

echo "Publishing $SITE_DIR/dist → Cloudflare Worker llm-benchmark"
(
  cd "$SITE_DIR"
  "${WRANGLER[@]}" deploy
)
