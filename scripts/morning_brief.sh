#!/usr/bin/env bash
# Morning brief, Phase A: collect today's read-only snapshot and flags on this Mac.
# Usage: bash scripts/morning_brief.sh [--only area,area]
# Writes snapshot-<day>.json and flags-<day>.json to ~/Downloads/Claude/Morning brief/data.
# Never echoes credentials: the env files are read by the Python CLI, not printed.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CLAUDE_DIR="$HOME/Downloads/Claude"
OUT="${BRIEF_OUT:-$CLAUDE_DIR/Morning brief/data}"
SHOPIFY_ENV="${BRIEF_SHOPIFY_ENV:-$CLAUDE_DIR/Mithila Shopify Reports/shopify.env}"
SHIPROCKET_ENV="${BRIEF_SHIPROCKET_ENV:-$CLAUDE_DIR/GENERAL/creator-tracker/.env}"

# shopify.env names its keys SHOP / CLIENT_ID / CLIENT_SECRET; the Tracker reads SHOPIFY_*.
if [[ -f "$SHOPIFY_ENV" ]]; then
  while IFS='=' read -r key value; do
    value="${value%\"}"; value="${value#\"}"
    case "$key" in
      SHOP) export SHOPIFY_SHOP="$value" ;;
      CLIENT_ID) export SHOPIFY_CLIENT_ID="$value" ;;
      CLIENT_SECRET) export SHOPIFY_CLIENT_SECRET="$value" ;;
    esac
  done < <(tr -d '\r' < "$SHOPIFY_ENV")
fi

ENV_ARGS=()
[[ -f "$SHIPROCKET_ENV" ]] && ENV_ARGS+=(--env-file "$SHIPROCKET_ENV")

cd "$HERE"   # the Tracker's own .env (SP-API and Ads) is read from here by app.config
mkdir -p "$OUT"
# `${arr[@]+...}`: macOS /bin/bash 3.2 treats an empty array as unbound under `set -u`.
exec .venv/bin/python -m app.brief --out "$OUT" ${ENV_ARGS[@]+"${ENV_ARGS[@]}"} "$@"
