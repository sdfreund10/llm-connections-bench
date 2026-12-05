#!/usr/bin/env bash
# Publish a built Astro dist/ to Cloudflare Pages via Wrangler direct upload.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST="${1:-$ROOT/site/dist}"

: "${CF_PAGES_PROJECT:?CF_PAGES_PROJECT is required}"
: "${CLOUDFLARE_API_TOKEN:?CLOUDFLARE_API_TOKEN is required}"
: "${CLOUDFLARE_ACCOUNT_ID:?CLOUDFLARE_ACCOUNT_ID is required}"

if [[ ! -d "$DIST" ]]; then
  echo "Missing dist directory: $DIST" >&2
  exit 1
fi

if command -v wrangler >/dev/null 2>&1; then
  WRANGLER=(wrangler)
else
  # Local / Actions fallback when wrangler is not image-baked.
  WRANGLER=(npx --yes wrangler@4)
fi

echo "Publishing $DIST → Cloudflare Pages project ${CF_PAGES_PROJECT}"
"${WRANGLER[@]}" pages deploy "$DIST" \
  --project-name="$CF_PAGES_PROJECT" \
  --branch=main \
  --commit-dirty=true
