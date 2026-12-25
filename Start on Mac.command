#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT_DIR"

clear
echo "=============================================================="
echo "  MacDrop — Mac mini to iPad Cross-Network File Bridge"
echo "=============================================================="
echo ""

if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 was not found on this Mac."
  echo "Install it via Xcode Command Line Tools by running:"
  echo "  xcode-select --install"
  echo ""
  read -r -p "Press Enter to close..." _
  exit 1
fi

HAS_CF=0
if command -v cloudflared >/dev/null 2>&1 || [[ -x "$ROOT_DIR/.tools/cloudflared" ]] || [[ -x "/opt/homebrew/bin/cloudflared" ]] || [[ -x "/usr/local/bin/cloudflared" ]]; then
  HAS_CF=1
fi

if [[ "$HAS_CF" -eq 0 ]]; then
  echo "Tip: Cloudflare Tunnel ('cloudflared') gives the fastest, most reliable"
  echo "free HTTPS link across different networks (no account needed, no 60-min reset)."
  echo ""
  read -r -p "Install cloudflared automatically now? [Y/n] " reply
  reply="${reply:-Y}"
  if [[ "$reply" =~ ^[Yy]$ ]]; then
    bash "$ROOT_DIR/start.sh" --install-cloudflared || {
      echo ""
      echo "Could not install cloudflared. Falling back to built-in Pinggy SSH tunnel."
      echo ""
    }
  else
    echo "Skipping — MacDrop will use macOS built-in SSH (Pinggy) tunnel automatically."
    echo ""
  fi
fi

# Ensure default shared folder exists when config.json isn't overriding it
if [[ ! -f "$ROOT_DIR/config.json" ]]; then
  mkdir -p "$HOME/MacDrop"
  if [[ "$(uname -s)" == "Darwin" ]] && [[ -z "$(ls -A "$HOME/MacDrop" 2>/dev/null || true)" ]]; then
    echo "Created shared folder: $HOME/MacDrop"
    echo "Drag any files you want on your iPad into that folder!"
    open "$HOME/MacDrop" >/dev/null 2>&1 || true
    echo ""
  fi
fi

echo "Starting MacDrop and opening the QR pairing page in your browser..."
echo ""
exec python3 "$ROOT_DIR/macdrop.py" --open-host "$@"
