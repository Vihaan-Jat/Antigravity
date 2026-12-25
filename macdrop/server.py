"""MacDrop HTTP server, REST API, streaming Range/ZIP handlers, and CLI entrypoint."""

from __future__ import annotations

import collections
import datetime
import email.utils
import errno
import hashlib
import html
import http
import http.server
import json
import mimetypes
import os
import posixpath
import re
import secrets
import shutil
import signal
import socket
import socketserver
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import __version__
from .auth import AuthManager, Session, extract_client_ip, is_loopback_ip
from .config import Config, load_config
from .network import NetworkGuard, NetworkStatus, get_lan_ips
from .qr import qr_to_svg, qr_to_terminal
from .tunnels import TunnelManager, TunnelState

STATIC_DIR = Path(__file__).resolve().parent / "static"
CHUNK_SIZE = 256 * 1024  # 256 KB streaming chunks
MAX_TEXT_PREVIEW_BYTES = 512 * 1024
MAX_JSON_BODY_BYTES = 256 * 1024
MAX_ACTIVITY_LOG = 40

SAFE_INLINE_MIMES = {
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/avif",
    "image/bmp",
    "video/mp4",
    "video/webm",
    "video/quicktime",
    "video/x-m4v",
    "audio/mpeg",
    "audio/mp4",
    "audio/x-m4a",
    "audio/wav",
    "audio/ogg",
    "audio/flac",
    "audio/aac",
    "application/pdf",
}

TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".json",
    ".csv",
    ".tsv",
    ".log",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".conf",
    ".py",
    ".js",
    ".ts",
    ".jsx",
    ".tsx",
    ".css",
    ".html",
    ".htm",
    ".xml",
    ".svg",
    ".sh",
    ".zsh",
    ".bash",
    ".swift",
    ".go",
    ".rs",
    ".c",
    ".h",
    ".cpp",
    ".java",
    ".sql",
    ".env",
}

STATIC_ALLOWLIST = {
    "styles.css": "text/css; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "host.js": "application/javascript; charset=utf-8",
    "favicon.svg": "image/svg+xml",
}

INVALID_FILENAME_CHARS_RE = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]')
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")

# Ensure common Apple media types are recognized.
mimetypes.add_type("video/quicktime", ".mov")
mimetypes.add_type("video/x-m4v", ".m4v")
mimetypes.add_type("audio/x-m4a", ".m4a")
mimetypes.add_type("image/heic", ".heic")
mimetypes.add_type("image/heif", ".heif")
mimetypes.add_type("image/avif", ".avif")
mimetypes.add_type("image/webp", ".webp")


def _safe_filename(raw_name: str) -> str:
    base = os.path.basename(raw_name.replace("\\", "/")).strip()
    base = INVALID_FILENAME_CHARS_RE.sub("_", base).strip(". ")
    if not base or base in (".", ".."):
        return f"upload-{int(time.time())}"
    if len(base) > 200:
        stem, ext = os.path.splitext(base)
        base = stem[: 200 - len(ext)] + ext
    return base


def _content_disposition(filename: str, inline: bool = False) -> str:
    disp = "inline" if inline else "attachment"
    ascii_fallback = re.sub(r'[^a-zA-Z0-9._ -]', "_", filename).strip() or "download"
    encoded = urllib.parse.quote(filename, safe="")
    return f"{disp}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"


def _format_bytes(num: int) -> str:
    size = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{num} B"


def _classify_file(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp", ".heic", ".heif", ".svg", ".tiff"):
        return "image"
    if ext in (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"):
        return "video"
    if ext in (".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".aiff"):
        return "audio"
    if ext == ".pdf":
        return "pdf"
    if ext in (".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".dmg"):
        return "archive"
    if ext in (".doc", ".docx", ".pages", ".rtf", ".odt", ".xls", ".xlsx", ".numbers", ".ppt", ".pptx", ".key"):
        return "document"
    if ext in TEXT_EXTENSIONS:
        return "code" if ext in (".py", ".js", ".ts", ".jsx", ".tsx", ".css", ".html", ".json", ".yaml", ".yml", ".toml", ".sh", ".swift", ".go", ".rs", ".c", ".cpp", ".java", ".sql", ".xml") else "text"
    return "file"


def _guess_mime(path: Path) -> str:
    mime, _ = mimetypes.guess_type(str(path))
    return mime or "application/octet-stream"


@dataclass
class TransferEvent:
    timestamp: float
    action: str  # download | zip | upload | mkdir | delete | login
    target: str
    size: int
    client_ip: str

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp,
            "action": self.action,
            "target": self.target,
            "size": self.size,
            "size_human": _format_bytes(self.size) if self.size else "",
            "client_ip": self.client_ip,
        }


class MacDropState:
    """Shared thread-safe runtime state for the HTTP server."""

    def __init__(
        self,
        config: Config,
        auth: AuthManager,
        network_guard: NetworkGuard,
        tunnel: Optional[TunnelManager] = None,
    ) -> None:
        self.config = config
        self.auth = auth
        self.network_guard = network_guard
        self.tunnel = tunnel
        self.root = config.shared_dir.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.trust_proxy_headers = config.tunnel_mode != "lan"
        self.started_at = time.time()
        self._lock = threading.Lock()
        self._activity: collections.deque[TransferEvent] = collections.deque(maxlen=MAX_ACTIVITY_LOG)
        self._network_status: NetworkStatus = network_guard.evaluate()
        self._shutdown_callback = None
        self.bound_port = config.port

    def set_shutdown_callback(self, cb) -> None:
        self._shutdown_callback = cb

    def request_shutdown(self) -> None:
        cb = self._shutdown_callback
        if cb:
            threading.Thread(target=cb, daemon=True).start()

    def refresh_network_status(self) -> NetworkStatus:
        status = self.network_guard.evaluate()
        with self._lock:
            self._network_status = status
        return status

    def get_network_status(self) -> NetworkStatus:
        with self._lock:
            return self._network_status

    def log_activity(self, action: str, target: str, size: int, client_ip: str) -> None:
        with self._lock:
            self._activity.appendleft(
                TransferEvent(
                    timestamp=time.time(),
                    action=action,
                    target=target,
                    size=size,
                    client_ip=client_ip,
                )
            )

    def get_activity(self) -> list[dict]:
        with self._lock:
            return [ev.to_dict() for ev in self._activity]

    def resolve_safe_path(self, rel_path: str, must_exist: bool = True) -> tuple[Path, str]:
        """Resolve a user-supplied relative path strictly inside self.root."""
        raw = urllib.parse.unquote(rel_path or "")
        if "\x00" in raw:
            raise ValueError("Invalid null byte in path.")
        cleaned = raw.replace("\\", "/").lstrip("/")
        if cleaned:
            parts = [p for p in cleaned.split("/") if p]
            if any(p == ".." for p in parts):
                raise PermissionError("Path traversal is not permitted.")
            if not self.config.show_hidden and any(p.startswith(".") for p in parts):
                raise PermissionError("Hidden files are disabled.")
            normalized_rel = posixpath.normpath("/".join(parts))
            if normalized_rel in (".", ""):
                normalized_rel = ""
        else:
            normalized_rel = ""

        candidate = (self.root / normalized_rel) if normalized_rel else self.root
        resolved = candidate.resolve(strict=False)

        # Strict containment check — blocks both '..' and symlinks escaping root.
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise PermissionError("Access outside shared folder is blocked.") from exc

        if must_exist and not resolved.exists():
            raise FileNotFoundError(f"Not found: {normalized_rel or '/'}")

        return resolved, normalized_rel

    def build_pair_url(self) -> tuple[Optional[str], Optional[str], Optional[str]]:
        """Return (display_base_url, full_pair_url, qr_svg)."""
        base_url: Optional[str] = None
        if self.tunnel:
            tstate = self.tunnel.get_state()
            if tstate.public_url:
                base_url = tstate.public_url.rstrip("/")
            elif tstate.lan_urls:
                base_url = tstate.lan_urls[0].rstrip("/")
        if not base_url:
            lan = get_lan_ips(self.config.interface)
            if lan:
                base_url = f"http://{lan[0]}:{self.bound_port}"
            else:
                base_url = f"http://127.0.0.1:{self.bound_port}"

        if self.auth.require_auth:
            pair_url = f"{base_url}/?k={urllib.parse.quote(self.auth.pair_token, safe='')}"
        else:
            pair_url = f"{base_url}/"
        try:
            svg = qr_to_svg(pair_url, border=3, error_level="M")
        except ValueError:
            svg = None
        return base_url, pair_url, svg

    def folder_summary(self) -> dict:
        file_count = 0
        total_bytes = 0
        try:
            for root_dir, dirs, files in os.walk(self.root):
                if not self.config.show_hidden:
                    dirs[:] = [d for d in dirs if not d.startswith(".")]
                for fname in files:
                    if not self.config.show_hidden and fname.startswith("."):
                        continue
                    fp = Path(root_dir) / fname
                    try:
                        resolved = fp.resolve()
                        resolved.relative_to(self.root)
                        if resolved.is_file():
                            file_count += 1
                            total_bytes += resolved.stat().st_size
                    except (OSError, ValueError):
                        continue
        except OSError:
            pass
        return {
            "files": file_count,
            "total_bytes": total_bytes,
            "total_human": _format_bytes(total_bytes),
        }


def _unique_destination(folder: Path, filename: str) -> Path:
    dest = folder / filename
    if not dest.exists():
        return dest
    stem, ext = os.path.splitext(filename)
    for counter in range(1, 1000):
        cand = folder / f"{stem} ({counter}){ext}"
        if not cand.exists():
            return cand
    return folder / f"{stem}-{secrets.token_hex(4)}{ext}"


class MacDropHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, handler_class, state: MacDropState) -> None:
        self.state = state
        super().__init__(server_address, handler_class)

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, TimeoutError)):
            return
        super().handle_error(request, client_address)


class MacDropHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"MacDrop/{__version__}"
    sys_version = ""

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        # Quiet clean server output; transfers are logged in the host dashboard.
        return

    @property
    def state(self) -> MacDropState:
        return self.server.state  # type: ignore[attr-defined]

    def _is_direct_local_host_request(self) -> bool:
        """Allow /host console strictly for direct loopback connections (never via tunnel)."""
        remote_ip = self.client_address[0]
        if not is_loopback_ip(remote_ip):
            return False
        proxy_markers = ("CF-Connecting-IP", "CF-Ray", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP")
        if any(self.headers.get(h) for h in proxy_markers):
            return False
        host_hdr = (self.headers.get("Host") or "").lower().split(":")[0]
        if host_hdr and host_hdr not in ("127.0.0.1", "localhost", "[::1]"):
            return False
        return True

    def _client_ip(self) -> str:
        return extract_client_ip(
            self.headers,
            self.client_address[0],
            trust_proxy=self.state.trust_proxy_headers,
        )

    def _is_https_request(self) -> bool:
        proto = (self.headers.get("X-Forwarded-Proto") or "").lower()
        return proto == "https"

    def _apply_security_headers(self, csp_override: Optional[str] = None) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        csp = csp_override or (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; "
            "media-src 'self' blob:; "
            "frame-src 'self' blob:; "
            "connect-src 'self'; "
            "base-uri 'none'; "
            "form-action 'self'; "
            "frame-ancestors 'self';"
        )
        self.send_header("Content-Security-Policy", csp)

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        extra_headers: Optional[dict[str, str]] = None,
        cache_control: str = "no-store",
        csp_override: Optional[str] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        self._apply_security_headers(csp_override=csp_override)
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_json(
        self,
        status: int,
        payload: dict,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8", extra_headers=extra_headers)

    def _redirect(self, location: str, extra_headers: Optional[dict[str, str]] = None) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self._apply_security_headers()
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()

    def _read_json_body(self) -> dict:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return {}
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header.") from exc
        if length < 0 or length > MAX_JSON_BODY_BYTES:
            raise ValueError("Request body too large.")
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("JSON body must be an object.")
        return parsed

    def _serve_html_file(self, filename: str) -> None:
        path = STATIC_DIR / filename
        if not path.is_file():
            self._send_json(404, {"error": f"Missing template: {filename}"})
            return
        self._send_bytes(200, path.read_bytes(), "text/html; charset=utf-8")

    def _require_session(self, api: bool = False) -> Optional[Session]:
        session = self.state.auth.validate_session(self.headers.get("Cookie"))
        if session is not None:
            return session
        if api:
            self._send_json(401, {"error": "Authentication required."})
        else:
            self._redirect("/login")
        return None

    def _check_network_allowed(self, api: bool = False) -> bool:
        net = self.state.get_network_status()
        if net.allowed:
            return True
        if api:
            self._send_json(
                503,
                {
                    "error": "Mac mini is not on the allowed network.",
                    "reason": net.reason,
                },
            )
        else:
            safe_reason = html.escape(net.reason)
            body = (
                "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>MacDrop — Network Paused</title>"
                "<link rel='stylesheet' href='/static/styles.css'></head>"
                "<body class='auth-body'><main class='auth-card'>"
                "<h1>Transfer paused</h1>"
                f"<p class='muted'>{safe_reason}</p>"
                "<p class='muted'>Reconnect the Mac mini to the allowed network to resume access.</p>"
                "</main></body></html>"
            ).encode("utf-8")
            self._send_bytes(503, body, "text/html; charset=utf-8")
        return False

    def _require_csrf(self, session: Session) -> bool:
        token = self.headers.get("X-CSRF-Token")
        if self.state.auth.verify_csrf(session, token):
            return True
        self._send_json(403, {"error": "Invalid or missing CSRF token."})
        return False

    # ---------------- Routing ----------------

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        # Static assets
        if path == "/favicon.svg":
            return self._serve_static("favicon.svg")
        if path.startswith("/static/"):
            fname = path[len("/static/") :]
            return self._serve_static(fname)

        # Local-only Mac pairing console
        if path == "/host":
            if not self._is_direct_local_host_request():
                return self._send_json(403, {"error": "Host console is only available directly on the Mac mini."})
            return self._serve_html_file("host.html")
        if path == "/api/host/status":
            if not self._is_direct_local_host_request():
                return self._send_json(403, {"error": "Host API is only available directly on the Mac mini."})
            return self._handle_host_status()

        # Login page
        if path == "/login":
            if self.state.auth.validate_session(self.headers.get("Cookie")) is not None:
                return self._redirect("/")
            return self._serve_html_file("login.html")

        # QR pairing token exchange: /?k=<token>
        if path == "/" and "k" in query and query["k"]:
            token = query["k"][0]
            client_ip = self._client_ip()
            session = self.state.auth.authenticate_pair_token(token, client_ip)
            if session is not None:
                cookie = self.state.auth.make_session_cookie(session, secure=self._is_https_request())
                self.state.log_activity("login", "QR pair login", 0, client_ip)
                return self._redirect("/", extra_headers={"Set-Cookie": cookie})
            return self._redirect("/login?error=invalid_link")

        # Main iPad/desktop file browser
        if path == "/":
            if not self._require_session(api=False):
                return
            if not self._check_network_allowed(api=False):
                return
            return self._serve_html_file("index.html")

        # Protected API routes
        if path.startswith("/api/"):
            if path == "/api/health":
                net = self.state.get_network_status()
                return self._send_json(200, {"ok": True, "network_allowed": net.allowed, "version": __version__})

            session = self._require_session(api=True)
            if not session:
                return
            if not self._check_network_allowed(api=True):
                return

            if path == "/api/meta":
                return self._handle_meta(session)
            if path == "/api/files":
                return self._handle_list_files(query)
            if path == "/api/download":
                return self._handle_download(query)
            if path == "/api/text":
                return self._handle_text_preview(query)
            if path == "/api/zip":
                rel = query.get("path", [""])[0]
                return self._handle_zip_paths([rel])

        self._send_json(404, {"error": "Not found."})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        # Local-only host actions
        if path in ("/api/host/regenerate", "/api/host/stop"):
            if not self._is_direct_local_host_request():
                return self._send_json(403, {"error": "Host API is only available directly on the Mac mini."})
            if self.headers.get("X-MacDrop-Local") != "1":
                return self._send_json(403, {"error": "Missing local control header."})
            if path == "/api/host/regenerate":
                self.state.auth.regenerate_credentials()
                return self._handle_host_status()
            self._send_json(200, {"ok": True, "message": "Stopping MacDrop server."})
            self.state.request_shutdown()
            return

        # Auth endpoints
        if path == "/api/auth/login":
            return self._handle_login()
        if path == "/api/auth/logout":
            self.state.auth.revoke_session(self.headers.get("Cookie"))
            clear = self.state.auth.clear_session_cookie(secure=self._is_https_request())
            return self._send_json(200, {"ok": True}, extra_headers={"Set-Cookie": clear})

        # Protected API endpoints
        session = self._require_session(api=True)
        if not session:
            return
        if not self._check_network_allowed(api=True):
            return
        if not self._require_csrf(session):
            return

        if path == "/api/upload":
            return self._handle_upload(query)
        if path == "/api/mkdir":
            return self._handle_mkdir()
        if path == "/api/delete":
            return self._handle_delete()
        if path == "/api/zip":
            try:
                body = self._read_json_body()
            except ValueError as exc:
                return self._send_json(400, {"error": str(exc)})
            paths = body.get("paths")
            if not isinstance(paths, list) or not paths:
                return self._send_json(400, {"error": "Provide a non-empty 'paths' list."})
            return self._handle_zip_paths([str(p) for p in paths])

        self._send_json(404, {"error": "Not found."})

    # ---------------- Static & Auth Handlers ----------------

    def _serve_static(self, fname: str) -> None:
        if "/" in fname or "\\" in fname or fname not in STATIC_ALLOWLIST:
            return self._send_json(404, {"error": "Static asset not found."})
        fp = STATIC_DIR / fname
        if not fp.is_file():
            return self._send_json(404, {"error": "Static asset missing."})
        self._send_bytes(
            200,
            fp.read_bytes(),
            STATIC_ALLOWLIST[fname],
            cache_control="no-cache",
        )

    def _handle_login(self) -> None:
        client_ip = self._client_ip()
        try:
            body = self._read_json_body()
        except ValueError as exc:
            return self._send_json(400, {"error": str(exc)})
        pin = str(body.get("pin", "")).strip()
        if not pin:
            return self._send_json(400, {"error": "Please enter the passcode shown on your Mac mini."})
        session, retry_after = self.state.auth.authenticate_pin(pin, client_ip)
        if session is None:
            if retry_after > 0:
                return self._send_json(
                    429,
                    {
                        "error": f"Too many attempts. Try again in {retry_after} seconds.",
                        "retry_after": retry_after,
                    },
                    extra_headers={"Retry-After": str(retry_after)},
                )
            return self._send_json(401, {"error": "Incorrect passcode."})

        cookie = self.state.auth.make_session_cookie(session, secure=self._is_https_request())
        self.state.log_activity("login", "Passcode sign-in", 0, client_ip)
        self._send_json(
            200,
            {"ok": True, "csrf_token": session.csrf_token},
            extra_headers={"Set-Cookie": cookie},
        )

    # ---------------- Host Console Handlers ----------------

    def _handle_host_status(self) -> None:
        net = self.state.get_network_status()
        tunnel_state = self.state.tunnel.get_state().to_dict() if self.state.tunnel else TunnelState().to_dict()
        base_url, pair_url, qr_svg = self.state.build_pair_url()
        self._send_json(
            200,
            {
                "version": __version__,
                "shared_dir": str(self.state.root),
                "folder_name": self.state.root.name or str(self.state.root),
                "summary": self.state.folder_summary(),
                "port": self.state.bound_port,
                "require_auth": self.state.auth.require_auth,
                "pin": self.state.auth.pin if self.state.auth.require_auth else None,
                "base_url": base_url,
                "pair_url": pair_url,
                "qr_svg": qr_svg,
                "tunnel": tunnel_state,
                "network": net.to_dict(),
                "active_sessions": self.state.auth.active_session_count(),
                "read_only": self.state.config.read_only,
                "allow_delete": self.state.config.allow_delete,
                "allowed_ssids": self.state.config.allowed_ssids,
                "allowed_subnets": self.state.config.allowed_subnets,
                "allowed_gateways": self.state.config.allowed_gateways,
                "uptime_seconds": int(time.time() - self.state.started_at),
                "activity": self.state.get_activity(),
            },
        )

    # ---------------- File Browser API Handlers ----------------

    def _handle_meta(self, session: Session) -> None:
        net = self.state.get_network_status()
        t_mode = self.state.tunnel.get_state().active_mode if self.state.tunnel else self.state.config.tunnel_mode
        t_status = self.state.tunnel.get_state().status if self.state.tunnel else "local-only"
        self._send_json(
            200,
            {
                "version": __version__,
                "csrf_token": session.csrf_token,
                "require_auth": self.state.auth.require_auth,
                "read_only": self.state.config.read_only,
                "allow_delete": self.state.config.allow_delete,
                "max_upload_mb": self.state.config.max_upload_mb,
                "max_zip_mb": self.state.config.max_zip_mb,
                "folder_name": self.state.root.name or "MacDrop",
                "tunnel_mode": t_mode,
                "tunnel_status": t_status,
                "network_guard_enabled": net.guard_enabled,
                "network_allowed": net.allowed,
                "network_reason": net.reason,
            },
        )

    def _entry_dict(self, item: Path, rel_path: str) -> Optional[dict]:
        try:
            resolved = item.resolve()
            resolved.relative_to(self.state.root)
            stat = resolved.stat()
        except (OSError, ValueError):
            return None
        is_dir = resolved.is_dir()
        kind = "folder" if is_dir else _classify_file(resolved)
        mime = "inode/directory" if is_dir else _guess_mime(resolved)
        can_preview_inline = (not is_dir) and (mime in SAFE_INLINE_MIMES)
        can_preview_text = (not is_dir) and (resolved.suffix.lower() in TEXT_EXTENSIONS)
        return {
            "name": item.name,
            "path": rel_path,
            "is_dir": is_dir,
            "size": 0 if is_dir else stat.st_size,
            "size_human": "" if is_dir else _format_bytes(stat.st_size),
            "mtime": stat.st_mtime,
            "kind": kind,
            "mime": mime,
            "ext": resolved.suffix.lower().lstrip(".") if not is_dir else "",
            "can_preview": can_preview_inline or can_preview_text,
            "preview_mode": (
                "text" if can_preview_text and not can_preview_inline else
                ("inline" if can_preview_inline else "none")
            ),
        }

    def _handle_list_files(self, query: dict[str, list[str]]) -> None:
        rel_req = query.get("path", [""])[0]
        search = query.get("q", [""])[0].strip().lower()
        sort_by = query.get("sort", ["name"])[0].lower()
        order = query.get("order", ["asc"])[0].lower()

        try:
            target, norm_rel = self.state.resolve_safe_path(rel_req, must_exist=True)
        except PermissionError as exc:
            return self._send_json(403, {"error": str(exc)})
        except FileNotFoundError as exc:
            return self._send_json(404, {"error": str(exc)})
        except ValueError as exc:
            return self._send_json(400, {"error": str(exc)})

        if not target.is_dir():
            return self._send_json(400, {"error": "Requested path is not a folder."})

        entries: list[dict] = []
        if search:
            max_results = 400
            for root_dir, dirs, files in os.walk(target):
                if not self.state.config.show_hidden:
                    dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                else:
                    dirs.sort()
                root_path = Path(root_dir)
                for name in dirs + sorted(files):
                    if not self.state.config.show_hidden and name.startswith("."):
                        continue
                    if search not in name.lower():
                        continue
                    fp = root_path / name
                    try:
                        item_rel = fp.relative_to(self.state.root).as_posix()
                    except ValueError:
                        continue
                    info = self._entry_dict(fp, item_rel)
                    if info:
                        entries.append(info)
                    if len(entries) >= max_results:
                        break
                if len(entries) >= max_results:
                    break
        else:
            try:
                children = list(target.iterdir())
            except OSError as exc:
                return self._send_json(500, {"error": f"Unable to read folder: {exc}"})
            for child in children:
                if not self.state.config.show_hidden and child.name.startswith("."):
                    continue
                child_rel = f"{norm_rel}/{child.name}" if norm_rel else child.name
                info = self._entry_dict(child, child_rel)
                if info:
                    entries.append(info)

        reverse = order == "desc"
        if sort_by == "size":
            entries.sort(key=lambda e: (not e["is_dir"], e["size"] * (-1 if reverse else 1), e["name"].lower()))
        elif sort_by == "date":
            entries.sort(key=lambda e: (not e["is_dir"], e["mtime"] * (-1 if reverse else 1), e["name"].lower()))
        else:
            entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()), reverse=False)
            if reverse:
                dirs_only = [e for e in entries if e["is_dir"]]
                files_only = [e for e in entries if not e["is_dir"]]
                dirs_only.reverse()
                files_only.reverse()
                entries = dirs_only + files_only

        # Breadcrumbs
        breadcrumbs = [{"name": self.state.root.name or "MacDrop", "path": ""}]
        if norm_rel:
            acc: list[str] = []
            for part in norm_rel.split("/"):
                acc.append(part)
                breadcrumbs.append({"name": part, "path": "/".join(acc)})

        total_bytes = sum(e["size"] for e in entries if not e["is_dir"])
        self._send_json(
            200,
            {
                "path": norm_rel,
                "parent": posixpath.dirname(norm_rel) if "/" in norm_rel else ("" if norm_rel else None),
                "breadcrumbs": breadcrumbs,
                "entries": entries,
                "stats": {
                    "count": len(entries),
                    "folders": sum(1 for e in entries if e["is_dir"]),
                    "files": sum(1 for e in entries if not e["is_dir"]),
                    "total_bytes": total_bytes,
                    "total_human": _format_bytes(total_bytes),
                },
                "searching": bool(search),
            },
        )

    def _handle_text_preview(self, query: dict[str, list[str]]) -> None:
        rel_req = query.get("path", [""])[0]
        try:
            fp, norm_rel = self.state.resolve_safe_path(rel_req, must_exist=True)
        except (PermissionError, FileNotFoundError, ValueError) as exc:
            code = 403 if isinstance(exc, PermissionError) else (404 if isinstance(exc, FileNotFoundError) else 400)
            return self._send_json(code, {"error": str(exc)})
        if not fp.is_file():
            return self._send_json(400, {"error": "Not a regular file."})
        stat = fp.stat()
        truncated = stat.st_size > MAX_TEXT_PREVIEW_BYTES
        with fp.open("rb") as fh:
            raw = fh.read(MAX_TEXT_PREVIEW_BYTES)
        text = raw.decode("utf-8", errors="replace")
        self._send_json(
            200,
            {
                "name": fp.name,
                "path": norm_rel,
                "size": stat.st_size,
                "size_human": _format_bytes(stat.st_size),
                "truncated": truncated,
                "text": text,
            },
        )

    def _handle_download(self, query: dict[str, list[str]]) -> None:
        rel_req = query.get("path", [""])[0]
        want_inline = query.get("inline", ["0"])[0] == "1"

        try:
            fp, norm_rel = self.state.resolve_safe_path(rel_req, must_exist=True)
        except PermissionError as exc:
            return self._send_json(403, {"error": str(exc)})
        except FileNotFoundError as exc:
            return self._send_json(404, {"error": str(exc)})
        except ValueError as exc:
            return self._send_json(400, {"error": str(exc)})

        if not fp.is_file():
            return self._send_json(400, {"error": "Requested path is a folder. Use ZIP download."})

        stat = fp.stat()
        file_size = stat.st_size
        mime = _guess_mime(fp)
        allow_inline = want_inline and (mime in SAFE_INLINE_MIMES)
        if not allow_inline and want_inline:
            mime = "application/octet-stream"

        etag = f'"{stat.st_mtime_ns:x}-{file_size:x}"'
        last_mod = email.utils.formatdate(stat.st_mtime, usegmt=True)

        start = 0
        end = file_size - 1
        status = 200
        range_hdr = self.headers.get("Range")
        if range_hdr and file_size > 0:
            match = RANGE_RE.match(range_hdr.strip())
            if match:
                s_str, e_str = match.groups()
                if s_str == "" and e_str == "":
                    return self._send_bytes(416, b"", "text/plain", {"Content-Range": f"bytes */{file_size}"})
                if s_str == "":
                    suffix = int(e_str)
                    start = max(0, file_size - suffix)
                    end = file_size - 1
                else:
                    start = int(s_str)
                    end = int(e_str) if e_str else file_size - 1
                if start >= file_size or start > end:
                    return self._send_bytes(416, b"", "text/plain", {"Content-Range": f"bytes */{file_size}"})
                end = min(end, file_size - 1)
                status = 206

        length = 0 if file_size == 0 else (end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Disposition", _content_disposition(fp.name, inline=allow_inline))
        self.send_header("ETag", etag)
        self.send_header("Last-Modified", last_mod)
        self.send_header("Cache-Control", "private, max-age=60" if allow_inline else "no-store")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self._apply_security_headers()
        self.end_headers()

        if self.command == "HEAD" or length == 0:
            return

        sent = 0
        try:
            with fp.open("rb") as fh:
                if start:
                    fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
                    sent += len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            return

        if not allow_inline or start == 0:
            self.state.log_activity("download", norm_rel or fp.name, sent, self._client_ip())

    def _handle_zip_paths(self, rel_paths: list[str]) -> None:
        max_bytes = self.state.config.max_zip_mb * 1024 * 1024
        collected: list[tuple[Path, str]] = []
        total_bytes = 0

        for rel in rel_paths:
            try:
                target, norm_rel = self.state.resolve_safe_path(rel, must_exist=True)
            except PermissionError as exc:
                return self._send_json(403, {"error": str(exc)})
            except FileNotFoundError as exc:
                return self._send_json(404, {"error": str(exc)})
            except ValueError as exc:
                return self._send_json(400, {"error": str(exc)})

            if target.is_file():
                sz = target.stat().st_size
                total_bytes += sz
                if total_bytes > max_bytes:
                    return self._send_json(
                        413,
                        {"error": f"Selected files exceed ZIP limit ({self.state.config.max_zip_mb} MB). Download individually."},
                    )
                arcname = target.name
                collected.append((target, arcname))
            elif target.is_dir():
                base_arc = target.name if norm_rel else (self.state.root.name or "MacDrop")
                for root_dir, dirs, files in os.walk(target):
                    if not self.state.config.show_hidden:
                        dirs[:] = [d for d in dirs if not d.startswith(".")]
                    for fname in files:
                        if not self.state.config.show_hidden and fname.startswith("."):
                            continue
                        fp = Path(root_dir) / fname
                        try:
                            resolved = fp.resolve()
                            resolved.relative_to(self.state.root)
                        except (OSError, ValueError):
                            continue
                        if not resolved.is_file():
                            continue
                        sz = resolved.stat().st_size
                        total_bytes += sz
                        if total_bytes > max_bytes:
                            return self._send_json(
                                413,
                                {"error": f"Folder exceeds ZIP limit ({self.state.config.max_zip_mb} MB). Download subfolders or files directly."},
                            )
                        inner = resolved.relative_to(target).as_posix()
                        collected.append((resolved, f"{base_arc}/{inner}"))

        if not collected:
            return self._send_json(400, {"error": "No files available to zip."})

        # Deduplicate arcnames safely
        seen_names: dict[str, int] = {}
        final_items: list[tuple[Path, str]] = []
        for fp, arc in collected:
            if arc not in seen_names:
                seen_names[arc] = 0
                final_items.append((fp, arc))
            else:
                seen_names[arc] += 1
                stem, ext = os.path.splitext(arc)
                final_items.append((fp, f"{stem} ({seen_names[arc]}){ext}"))

        zip_label = (
            f"{Path(rel_paths[0]).name or self.state.root.name or 'MacDrop'}.zip"
            if len(rel_paths) == 1
            else f"MacDrop-{datetime.datetime.now().strftime('%Y%m%d-%H%M')}.zip"
        )
        zip_label = _safe_filename(zip_label)
        if not zip_label.lower().endswith(".zip"):
            zip_label += ".zip"

        # Already-compressed media/archives use ZIP_STORED for maximum speed on Mac mini.
        compressed_exts = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".mp4", ".mov", ".m4v", ".mp3", ".m4a", ".aac", ".zip", ".gz", ".tgz", ".7z", ".rar", ".pdf"}

        with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as tmp:
            with zipfile.ZipFile(tmp, mode="w", allowZip64=True) as zf:
                for fp, arc in final_items:
                    method = zipfile.ZIP_STORED if fp.suffix.lower() in compressed_exts else zipfile.ZIP_DEFLATED
                    zf.write(fp, arcname=arc, compress_type=method)
            tmp.seek(0, os.SEEK_END)
            zip_size = tmp.tell()
            tmp.seek(0)

            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(zip_size))
            self.send_header("Content-Disposition", _content_disposition(zip_label, inline=False))
            self.send_header("Cache-Control", "no-store")
            self._apply_security_headers()
            self.end_headers()

            if self.command != "HEAD":
                try:
                    while True:
                        chunk = tmp.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return

        self.state.log_activity("zip", f"{zip_label} ({len(final_items)} files)", zip_size, self._client_ip())

    def _handle_upload(self, query: dict[str, list[str]]) -> None:
        if self.state.config.read_only:
            return self._send_json(403, {"error": "Server is running in read-only mode."})

        dir_req = query.get("path", [""])[0]
        raw_name = query.get("filename", [""])[0] or self.headers.get("X-Filename", "")
        raw_name = urllib.parse.unquote(raw_name)
        filename = _safe_filename(raw_name)

        try:
            target_dir, norm_dir = self.state.resolve_safe_path(dir_req, must_exist=True)
        except (PermissionError, FileNotFoundError, ValueError) as exc:
            code = 403 if isinstance(exc, PermissionError) else (404 if isinstance(exc, FileNotFoundError) else 400)
            return self._send_json(code, {"error": str(exc)})
        if not target_dir.is_dir():
            return self._send_json(400, {"error": "Upload destination is not a folder."})

        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return self._send_json(411, {"error": "Content-Length header is required for uploads."})
        try:
            content_len = int(raw_len)
        except ValueError:
            return self._send_json(400, {"error": "Invalid Content-Length header."})

        max_bytes = self.state.config.max_upload_mb * 1024 * 1024
        if content_len < 0 or content_len > max_bytes:
            return self._send_json(
                413,
                {"error": f"File exceeds max upload size ({self.state.config.max_upload_mb} MB)."},
            )

        dest = _unique_destination(target_dir, filename)
        tmp_path = target_dir / f".macdrop-upload-{secrets.token_hex(8)}.part"
        written = 0
        try:
            with tmp_path.open("wb") as out:
                remaining = content_len
                while remaining > 0:
                    chunk = self.rfile.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        raise IOError("Upload stream ended prematurely.")
                    out.write(chunk)
                    written += len(chunk)
                    remaining -= len(chunk)
            os.replace(tmp_path, dest)
        except Exception as exc:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            return self._send_json(500, {"error": f"Upload failed: {exc}"})

        rel_saved = f"{norm_dir}/{dest.name}" if norm_dir else dest.name
        self.state.log_activity("upload", rel_saved, written, self._client_ip())
        self._send_json(
            201,
            {
                "ok": True,
                "name": dest.name,
                "path": rel_saved,
                "size": written,
                "size_human": _format_bytes(written),
            },
        )

    def _handle_mkdir(self) -> None:
        if self.state.config.read_only:
            return self._send_json(403, {"error": "Server is running in read-only mode."})
        try:
            body = self._read_json_body()
            parent, norm_parent = self.state.resolve_safe_path(str(body.get("path", "")), must_exist=True)
        except (PermissionError, FileNotFoundError, ValueError) as exc:
            code = 403 if isinstance(exc, PermissionError) else (404 if isinstance(exc, FileNotFoundError) else 400)
            return self._send_json(code, {"error": str(exc)})
        if not parent.is_dir():
            return self._send_json(400, {"error": "Parent path is not a folder."})
        folder_name = _safe_filename(str(body.get("name", "")))
        if not folder_name:
            return self._send_json(400, {"error": "Invalid folder name."})
        new_dir = parent / folder_name
        if new_dir.exists():
            return self._send_json(409, {"error": f"'{folder_name}' already exists."})
        new_dir.mkdir(parents=False, exist_ok=False)
        rel = f"{norm_parent}/{folder_name}" if norm_parent else folder_name
        self.state.log_activity("mkdir", rel, 0, self._client_ip())
        self._send_json(201, {"ok": True, "name": folder_name, "path": rel})

    def _handle_delete(self) -> None:
        if self.state.config.read_only or not self.state.config.allow_delete:
            return self._send_json(403, {"error": "Remote deletion is disabled. Start with --allow-delete to enable."})
        try:
            body = self._read_json_body()
            target, norm_rel = self.state.resolve_safe_path(str(body.get("path", "")), must_exist=True)
        except (PermissionError, FileNotFoundError, ValueError) as exc:
            code = 403 if isinstance(exc, PermissionError) else (404 if isinstance(exc, FileNotFoundError) else 400)
            return self._send_json(code, {"error": str(exc)})
        if not norm_rel or target == self.state.root:
            return self._send_json(400, {"error": "Cannot delete the shared root folder."})
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
        except OSError as exc:
            return self._send_json(500, {"error": f"Could not delete item: {exc}"})
        self.state.log_activity("delete", norm_rel, 0, self._client_ip())
        self._send_json(200, {"ok": True, "deleted": norm_rel})


def _bind_server(host: str, port: int, state: MacDropState) -> MacDropHTTPServer:
    try:
        return MacDropHTTPServer((host, port), MacDropHandler, state)
    except OSError as exc:
        if port != 0 and exc.errno == errno.EADDRINUSE:
            print(f"  Port {port} is already in use; selecting an available port...")
            return MacDropHTTPServer((host, 0), MacDropHandler, state)
        raise


def _print_banner(state: MacDropState) -> None:
    net = state.get_network_status()
    tstate = state.tunnel.get_state() if state.tunnel else TunnelState()
    base_url, pair_url, _svg = state.build_pair_url()
    host_url = f"http://127.0.0.1:{state.bound_port}/host"

    print("\n" + "=" * 62)
    print(f"  MacDrop v{__version__}  —  Mac mini to iPad File Bridge")
    print("=" * 62)
    print(f"  Shared folder : {state.root}")
    print(f"  Mac console   : {host_url}")
    print(f"  Connection    : {tstate.active_mode.upper()} ({tstate.status})")
    if net.guard_enabled:
        flag = "OK" if net.allowed else "PAUSED"
        print(f"  Network lock  : [{flag}] {net.reason}")
    else:
        print(f"  Network lock  : Off (active IP: {net.snapshot.ip_address or 'unknown'})")
    if tstate.public_url:
        print(f"  iPad URL      : {tstate.public_url}")
    elif tstate.lan_urls:
        print(f"  LAN URL       : {tstate.lan_urls[0]}")
    if state.auth.require_auth:
        print(f"  Passcode PIN  : {state.auth.pin}")
    print(f"  Access mode   : {'Read-only (Mac -> iPad)' if state.config.read_only else 'Two-way (Download + Upload)'}")
    if tstate.warning:
        print(f"  Note          : {tstate.warning}")
    if tstate.status == "error":
        print(f"  Tunnel issue  : {tstate.detail}")
    print("-" * 62)
    if pair_url:
        try:
            print("  Scan with your iPad camera to connect immediately:\n")
            print(qr_to_terminal(pair_url, border=2, error_level="M"))
        except ValueError:
            print(f"  Open on iPad: {pair_url}")
    print("=" * 62)
    print("  Press Ctrl+C to stop.\n")


def run_server(config: Config, project_root: Optional[Path] = None) -> int:
    auth = AuthManager(
        pin=config.pin,
        require_auth=config.require_auth,
        session_ttl_hours=config.session_ttl_hours,
    )
    guard = NetworkGuard(
        allowed_ssids=config.allowed_ssids,
        allowed_subnets=config.allowed_subnets,
        allowed_gateways=config.allowed_gateways,
        interface=config.interface,
    )

    if guard.enabled:
        status = guard.evaluate()
        if not status.allowed:
            if config.wait_for_network:
                print(f"[MacDrop] Waiting for allowed network... ({status.reason})")
                while not status.allowed:
                    try:
                        time.sleep(min(5.0, config.network_check_interval))
                    except KeyboardInterrupt:
                        return 0
                    status = guard.evaluate()
                print(f"[MacDrop] Network matched: {status.reason}")
            else:
                print(f"[MacDrop] Blocked by network guard: {status.reason}", file=sys.stderr)
                print("  Tip: connect to the allowed network, or add '--wait-for-network'.", file=sys.stderr)
                return 2

    state = MacDropState(config=config, auth=auth, network_guard=guard)
    httpd = _bind_server(config.host, config.port, state)
    state.bound_port = httpd.server_address[1]

    tunnel = TunnelManager(
        port=state.bound_port,
        mode=config.tunnel_mode,
        project_root=project_root,
        interface=config.interface,
        tunnel_token=config.tunnel_token,
    )
    state.tunnel = tunnel

    stop_event = threading.Event()

    def trigger_shutdown(*_args) -> None:
        if not stop_event.is_set():
            stop_event.set()
            threading.Thread(target=httpd.shutdown, daemon=True).start()

    state.set_shutdown_callback(trigger_shutdown)
    signal.signal(signal.SIGINT, trigger_shutdown)
    signal.signal(signal.SIGTERM, trigger_shutdown)

    # Start tunnel before printing banner so the live HTTPS URL & QR appear immediately.
    if config.tunnel_mode != "lan":
        print(f"[MacDrop] Starting '{config.tunnel_mode}' cross-network tunnel...")
    tunnel.start(wait_seconds=22.0)

    # Periodically re-check the network guard while serving.
    def network_watcher() -> None:
        if not guard.enabled:
            return
        while not stop_event.wait(config.network_check_interval):
            state.refresh_network_status()

    watcher_thread = threading.Thread(target=network_watcher, name="macdrop-netwatch", daemon=True)
    watcher_thread.start()

    _print_banner(state)

    if config.open_host:
        host_url = f"http://127.0.0.1:{state.bound_port}/host"
        threading.Timer(0.6, lambda: webbrowser.open(host_url)).start()

    try:
        httpd.serve_forever(poll_interval=0.4)
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        tunnel.stop()
        httpd.server_close()
        print("\n[MacDrop] Stopped cleanly.")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    project_root = Path(__file__).resolve().parent.parent
    try:
        config = load_config(argv, project_root=project_root)
    except Exception as exc:
        print(f"[MacDrop] Configuration error: {exc}", file=sys.stderr)
        return 1
    return run_server(config, project_root=project_root)


if __name__ == "__main__":
    raise SystemExit(main())
