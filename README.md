# MacDrop

A lightweight, **zero-dependency Python file server** built for any **Mac mini** so you can transfer files to (and from) your **iPad** — **even when your Mac mini and iPad are on completely different networks** (for example, Mac mini on home/office Wi-Fi and iPad on 5G/hotspot or another Wi-Fi).

- **Pure Python standard library** — no `pip install` or virtual environment needed.
- **Cross-network by default** — automatically creates an encrypted HTTPS tunnel (`cloudflared` Quick Tunnel, or zero-install built-in `ssh` Pinggy fallback).
- **Specific-network lock** — optionally restrict the server to run only on a chosen Wi-Fi SSID, IP subnet CIDR, or router gateway (with automatic pause/resume if the Mac leaves that network).
- **Instant QR pairing** — opens a local Mac control console with a scannable SVG QR code, remote HTTPS link, backup 6-digit passcode, and live transfer log.
- **iPad-first web UI** — adaptive Light/Dark mode, list & grid views, image/video/audio/PDF/text previews, HTTP Range resume for large files, one-tap folder/multi-file ZIP downloads, and streaming drag-and-drop uploads.

---

## Quick Start on Your Mac mini (3 Steps)

### 1. Open this repository on your Mac mini
In **Terminal** on the Mac mini:
```bash
git clone https://github.com/Vihaan-Jat/Antigravity.git ~/MacDrop-Server
cd ~/MacDrop-Server
```
*(Or download the repo ZIP from GitHub and unzip it anywhere.)*

### 2. Start the server
Either **double-click `Start on Mac.command`** in Finder (if macOS asks on first run, right-click → **Open**), or run:
```bash
./start.sh
```
On first launch, MacDrop can optionally install **`cloudflared`** automatically (free, no account needed). If you skip it, MacDrop immediately falls back to macOS's built-in `ssh` via Pinggy.

MacDrop creates `~/MacDrop` (your shared folder), starts an encrypted remote HTTPS URL, prints a QR code in Terminal, and opens the **Mac Host Console** (`http://127.0.0.1:8420/host`) in your browser.

### 3. Scan on your iPad (any network)
Point your iPad's camera at the QR code on the Mac mini screen. Safari opens your files directly — signed in securely with an `HttpOnly` session cookie, whether your iPad is on cellular 5G or a totally different Wi-Fi.

> Tip: Tap **Share → Save to Files** or simply tap any file's download button to save directly into the iPad **Files** app.

---

## Lock It to a Specific Network

Copy `config.example.json` to `config.json` (which is gitignored) or pass CLI flags:

```bash
# Recommended on modern macOS (works without Location Services permission)
python3 macdrop.py --allowed-subnet "192.168.1.0/24" --open-host

# Lock to a specific router gateway IP
python3 macdrop.py --allowed-gateway "192.168.1.1" --wait-for-network

# Lock to a specific Wi-Fi network name (SSID)
python3 macdrop.py --allowed-ssid "HomeWiFi" --wait-for-network
```

> **macOS note:** On newer versions of macOS (Sequoia 15+), Apple redacts the Wi-Fi SSID from CLI tools unless Terminal has **Location Services** enabled. Using `--allowed-subnet` or `--allowed-gateway` works reliably on every Mac mini with no extra permissions.

If you add `--wait-for-network`, MacDrop quietly waits until the Mac mini joins that specific network before starting, and automatically pauses remote requests (`503`) if the Mac leaves that network.

---

## Cross-Network Modes (`--mode`)

| Mode | Same Network Needed? | Account Needed? | Notes |
| --- | --- | --- | --- |
| `auto` *(default)* | No | No | Uses `cloudflared` if installed, else zero-install Pinggy SSH |
| `cloudflare` | No | No | Free `https://*.trycloudflare.com` tunnel (best reliability & speed) |
| `pinggy` | No | No | Uses built-in macOS `ssh` — zero install (free sessions reset ~60 min) |
| `tailscale` | No | Free Tailscale account | Private encrypted WireGuard mesh between your Mac mini & iPad |
| `tailscale-funnel` | No | Free Tailscale account | Persistent HTTPS URL via Tailscale Funnel |
| `lan` | Yes | No | Local Wi-Fi only (no internet tunnel) |

Want a **permanent custom URL** with Cloudflare? Pass `--tunnel-token <TOKEN>` (or set `MACDROP_TUNNEL_TOKEN`).

---

## Useful Flags

| Flag | Default | Description |
| --- | --- | --- |
| `--dir PATH` | `~/MacDrop` | Folder on the Mac mini to share |
| `--port PORT` | `8420` | Local TCP port (picks a free port if busy) |
| `--pin CODE` | Random 6 digits | Custom passcode (4–64 chars) |
| `--read-only` | Off | Mac → iPad downloads only (hides upload & new folder) |
| `--allow-delete` | Off | Enable deleting files from the web UI |
| `--max-upload-mb N` | `2048` | Max upload size per file (streamed to disk) |
| `--max-zip-mb N` | `1024` | Max uncompressed size for ZIP downloads |
| `--show-hidden` | Off | Include dotfiles (hidden by default for safety) |
| `--interface IFACE` | Auto | Monitor/bind a specific interface (e.g. `en0`) |
| `--open-host` | Off | Auto-open the Mac mini QR pairing console |

---

## Security Built In

- **Loopback-only binding** in every remote tunnel mode (`127.0.0.1`).
- **Local-only `/host` console** — blocked to all tunnel/proxy requests (`CF-Connecting-IP`, `X-Forwarded-For`, etc.) so only someone at the Mac mini sees the QR code, PIN, and Stop button.
- **Mandatory passcode & token auth** on remote tunnels, `hmac.compare_digest` timing-safe checks, brute-force lockout, `HttpOnly; SameSite=Lax; Secure` session cookies, and CSRF tokens on all write actions.
- **Path traversal & symlink-escape protection** via canonical `resolve()` containment checks inside your chosen shared folder.
- **Safe inline previews** — potentially executable types (`.html`, `.svg`, `.xml`) are never rendered inline on the app origin; code/text files are previewed safely via JSON + `textContent`.
- **Atomic streaming uploads** — large files stream directly to `.part` temp files and never fill RAM; existing files are auto-renamed instead of overwritten.

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
