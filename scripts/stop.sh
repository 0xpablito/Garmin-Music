#!/usr/bin/env bash
set -euo pipefail

echo "Arrêt de GarminYTM Sync et des tunnels HTTPS..."

for TS_BIN in "$(command -v tailscale 2>/dev/null || true)" \
              "/Applications/Tailscale.app/Contents/MacOS/Tailscale" \
              "/opt/homebrew/bin/tailscale" \
              "/usr/local/bin/tailscale"; do
    if [[ -n "$TS_BIN" && -x "$TS_BIN" ]]; then
        "$TS_BIN" funnel reset >/dev/null 2>&1 || true
        "$TS_BIN" down >/dev/null 2>&1 || true
        break
    fi
done

osascript -e 'quit app "Tailscale"' >/dev/null 2>&1 || true
pkill -f "GarminYTMSync|desktop_app\.py|run\.py" >/dev/null 2>&1 || true
pkill -f "cloudflared" >/dev/null 2>&1 || true

echo "GarminYTM Sync et Tailscale sont arrêtés."
