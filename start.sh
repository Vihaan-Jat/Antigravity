#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT_DIR"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[MacDrop] Python 3 is required. On macOS, run: xcode-select --install"
  exit 1
fi

install_cloudflared_macos() {
  local arch raw_arch asset tmpdir url
  raw_arch="$(uname -m)"
  if [[ "$raw_arch" == "arm64" ]]; then
    arch="arm64"
  else
    arch="amd64"
  fi

  if command -v brew >/dev/null 2>&1; then
    echo "[MacDrop] Installing cloudflared via Homebrew..."
    brew install cloudflared && return 0
  fi

  asset="cloudflared-darwin-${arch}.tgz"
  url="https://github.com/cloudflare/cloudflared/releases/latest/download/${asset}"
  tmpdir="$(mktemp -d)"
  echo "[MacDrop] Downloading official Cloudflare binary (${asset})..."
  mkdir -p "$ROOT_DIR/.tools"
  curl -fL --progress-bar "$url" -o "$tmpdir/$asset"
  tar -xzf "$tmpdir/$asset" -C "$tmpdir"
  mv "$tmpdir/cloudflared" "$ROOT_DIR/.tools/cloudflared"
  chmod +x "$ROOT_DIR/.tools/cloudflared"
  # Remove macOS Gatekeeper quarantine flag if present so Finder launches smoothly.
  if command -v xattr >/dev/null 2>&1; then
    xattr -d com.apple.quarantine "$ROOT_DIR/.tools/cloudflared" 2>/dev/null || true
  fi
  rm -rf "$tmpdir"
  echo "[MacDrop] Installed cloudflared to $ROOT_DIR/.tools/cloudflared"
}

if [[ "${1:-}" == "--install-cloudflared" ]]; then
  shift
  if [[ "$(uname -s)" == "Darwin" ]]; then
    install_cloudflared_macos
  else
    echo "[MacDrop] Please install cloudflared from https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"
  fi
fi

exec python3 "$ROOT_DIR/macdrop.py" "$@"
