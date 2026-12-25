"""Cross-network tunnel management (Cloudflare, Pinggy SSH, Tailscale, LAN)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .network import get_lan_ips

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
TRYCLOUDFLARE_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
PINGGY_URL_RE = re.compile(r"https://[a-zA-Z0-9.-]*(?:pinggy\.link|pinggy\.io|pinggy\.online)")
TAILSCALE_URL_RE = re.compile(r"https://[a-zA-Z0-9.-]+\.ts\.net(?::\d+)?")


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def find_cloudflared(project_root: Optional[Path] = None) -> Optional[Path]:
    candidates: list[Path] = []
    if project_root:
        candidates.append(project_root / ".tools" / "cloudflared")
        candidates.append(project_root / "bin" / "cloudflared")
    on_path = shutil.which("cloudflared")
    if on_path:
        candidates.append(Path(on_path))
    candidates.extend(
        [
            Path("/opt/homebrew/bin/cloudflared"),
            Path("/usr/local/bin/cloudflared"),
        ]
    )
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def find_tailscale() -> Optional[Path]:
    on_path = shutil.which("tailscale")
    if on_path:
        return Path(on_path)
    for candidate in (
        Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"),
        Path("/opt/homebrew/bin/tailscale"),
        Path("/usr/local/bin/tailscale"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


@dataclass
class TunnelState:
    requested_mode: str = "auto"
    active_mode: str = "lan"
    status: str = "starting"  # starting | online | local-only | error | stopped
    public_url: Optional[str] = None
    lan_urls: list[str] = field(default_factory=list)
    detail: str = ""
    warning: Optional[str] = None
    started_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "requested_mode": self.requested_mode,
            "active_mode": self.active_mode,
            "status": self.status,
            "public_url": self.public_url,
            "lan_urls": self.lan_urls,
            "detail": self.detail,
            "warning": self.warning,
            "started_at": self.started_at,
        }


class TunnelManager:
    """Starts and cleanly shuts down the selected cross-network tunnel."""

    def __init__(
        self,
        port: int,
        mode: str = "auto",
        project_root: Optional[Path] = None,
        interface: Optional[str] = None,
        tunnel_token: Optional[str] = None,
        on_update=None,
    ) -> None:
        self.port = port
        self.requested_mode = mode
        self.project_root = project_root
        self.interface = interface
        self.tunnel_token = tunnel_token
        self._on_update = on_update
        self._proc: Optional[subprocess.Popen] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._tailscale_bin: Optional[Path] = None
        self._tailscale_cleaned = False
        lan_ips = get_lan_ips(interface)
        self.state = TunnelState(
            requested_mode=mode,
            lan_urls=[f"http://{ip}:{port}" for ip in lan_ips],
        )

    def _emit_update(self) -> None:
        if self._on_update:
            try:
                self._on_update(self.get_state())
            except Exception:
                pass

    def get_state(self) -> TunnelState:
        with self._lock:
            return TunnelState(
                requested_mode=self.state.requested_mode,
                active_mode=self.state.active_mode,
                status=self.state.status,
                public_url=self.state.public_url,
                lan_urls=list(self.state.lan_urls),
                detail=self.state.detail,
                warning=self.state.warning,
                started_at=self.state.started_at,
            )

    def _update(self, **kwargs) -> None:
        with self._lock:
            for key, val in kwargs.items():
                setattr(self.state, key, val)
        self._emit_update()

    def start(self, wait_seconds: float = 20.0) -> TunnelState:
        """Start the configured tunnel and wait briefly for its public URL."""
        self._stop_event.clear()
        mode = self.requested_mode

        if mode == "lan":
            primary = self.state.lan_urls[0] if self.state.lan_urls else f"http://127.0.0.1:{self.port}"
            self._update(
                active_mode="lan",
                status="local-only",
                public_url=None,
                detail=f"Local network mode active ({primary}). Same Wi-Fi required.",
            )
            return self.get_state()

        if mode == "auto":
            cf = find_cloudflared(self.project_root)
            if cf or self.tunnel_token:
                mode = "cloudflare"
            elif shutil.which("ssh"):
                mode = "pinggy"
            else:
                self._update(
                    active_mode="lan",
                    status="error",
                    detail="No tunnel tool found (install cloudflared or enable SSH).",
                    warning="Install cloudflared via Start on Mac.command for free HTTPS cross-network access.",
                )
                return self.get_state()

        if mode == "cloudflare":
            return self._start_cloudflare(wait_seconds)
        if mode == "pinggy":
            return self._start_pinggy(wait_seconds)
        if mode in ("tailscale", "tailscale-funnel"):
            return self._start_tailscale(funnel=(mode == "tailscale-funnel"))

        self._update(active_mode=mode, status="error", detail=f"Unsupported tunnel mode: {mode}")
        return self.get_state()

    def _start_cloudflare(self, wait_seconds: float) -> TunnelState:
        cf_bin = find_cloudflared(self.project_root)
        if not cf_bin:
            self._update(
                active_mode="cloudflare",
                status="error",
                detail="cloudflared is not installed. Run './Start on Mac.command' or 'brew install cloudflared'.",
                warning="Tip: run with '--mode pinggy' to use macOS built-in SSH without installing cloudflared.",
            )
            return self.get_state()

        if self.tunnel_token:
            cmd = [
                str(cf_bin),
                "tunnel",
                "--no-autoupdate",
                "run",
                "--token",
                self.tunnel_token,
            ]
            self._update(
                active_mode="cloudflare",
                status="starting",
                detail="Starting named Cloudflare Tunnel (custom domain URL).",
            )
        else:
            cmd = [
                str(cf_bin),
                "tunnel",
                "--no-autoupdate",
                "--url",
                f"http://127.0.0.1:{self.port}",
            ]
            self._update(
                active_mode="cloudflare",
                status="starting",
                detail="Creating free encrypted Cloudflare Quick Tunnel...",
            )

        return self._spawn_and_watch(
            cmd=cmd,
            url_regex=TRYCLOUDFLARE_RE,
            active_mode="cloudflare",
            wait_seconds=wait_seconds,
            ready_detail="Cloudflare HTTPS tunnel online — works on any network worldwide.",
            token_mode=bool(self.tunnel_token),
        )

    def _start_pinggy(self, wait_seconds: float) -> TunnelState:
        ssh_bin = shutil.which("ssh")
        if not ssh_bin:
            self._update(
                active_mode="pinggy",
                status="error",
                detail="OpenSSH client ('ssh') not found on this machine.",
            )
            return self.get_state()

        cmd = [
            ssh_bin,
            "-p",
            "443",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            "ServerAliveInterval=30",
            "-o",
            "ServerAliveCountMax=3",
            "-o",
            "ExitOnForwardFailure=yes",
            "-R0:127.0.0.1:" + str(self.port),
            "a.pinggy.io",
        ]
        self._update(
            active_mode="pinggy",
            status="starting",
            detail="Creating zero-install Pinggy SSH HTTPS tunnel...",
            warning="Free Pinggy tunnels reset after ~60 minutes. Install cloudflared for longer sessions.",
        )
        return self._spawn_and_watch(
            cmd=cmd,
            url_regex=PINGGY_URL_RE,
            active_mode="pinggy",
            wait_seconds=wait_seconds,
            ready_detail="Pinggy HTTPS tunnel online — works on any network.",
        )

    def _start_tailscale(self, funnel: bool) -> TunnelState:
        ts_bin = find_tailscale()
        if not ts_bin:
            self._update(
                active_mode="tailscale-funnel" if funnel else "tailscale",
                status="error",
                detail="Tailscale is not installed. Install Tailscale on Mac mini and iPad, or use '--mode cloudflare'.",
            )
            return self.get_state()

        self._tailscale_bin = ts_bin
        if funnel:
            try:
                proc = subprocess.run(
                    [str(ts_bin), "funnel", "--bg", f"http://127.0.0.1:{self.port}"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                self._update(active_mode="tailscale-funnel", status="error", detail=f"Tailscale Funnel failed: {exc}")
                return self.get_state()
            combined = strip_ansi((proc.stdout or "") + "\n" + (proc.stderr or ""))
            match = TAILSCALE_URL_RE.search(combined)
            if proc.returncode == 0 and match:
                self._update(
                    active_mode="tailscale-funnel",
                    status="online",
                    public_url=match.group(0),
                    detail="Tailscale Funnel HTTPS URL online — works on any network.",
                )
            elif proc.returncode == 0:
                status_out = subprocess.run(
                    [str(ts_bin), "funnel", "status"],
                    capture_output=True,
                    text=True,
                    timeout=8,
                    check=False,
                )
                m2 = TAILSCALE_URL_RE.search(strip_ansi(status_out.stdout or ""))
                self._update(
                    active_mode="tailscale-funnel",
                    status="online" if m2 else "starting",
                    public_url=m2.group(0) if m2 else None,
                    detail="Tailscale Funnel configured." if m2 else combined.strip() or "Check 'tailscale funnel status'.",
                )
            else:
                self._update(
                    active_mode="tailscale-funnel",
                    status="error",
                    detail=combined.strip() or "Enable Funnel in your Tailscale admin console.",
                )
            return self.get_state()

        # Private Tailnet IP (both Mac mini and iPad signed into same Tailscale account)
        try:
            proc = subprocess.run(
                [str(ts_bin), "ip", "-4"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            ip = (proc.stdout or "").strip().splitlines()
            if proc.returncode == 0 and ip:
                url = f"http://{ip[0].strip()}:{self.port}"
                self._update(
                    active_mode="tailscale",
                    status="online",
                    public_url=url,
                    detail="Private Tailscale mesh active — open on any iPad signed into your Tailscale account.",
                )
                return self.get_state()
        except (OSError, subprocess.SubprocessError) as exc:
            self._update(active_mode="tailscale", status="error", detail=f"Tailscale check failed: {exc}")
            return self.get_state()

        self._update(
            active_mode="tailscale",
            status="error",
            detail="Tailscale is installed but not connected. Open Tailscale and sign in first.",
        )
        return self.get_state()

    def _spawn_and_watch(
        self,
        cmd: list[str],
        url_regex: re.Pattern[str],
        active_mode: str,
        wait_seconds: float,
        ready_detail: str,
        token_mode: bool = False,
    ) -> TunnelState:
        found_event = threading.Event()
        last_lines: list[str] = []

        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            self._update(
                active_mode=active_mode,
                status="error",
                detail=f"Could not start {active_mode} tunnel: {exc}",
            )
            return self.get_state()

        self._proc = proc

        def reader() -> None:
            assert proc.stdout is not None
            try:
                for raw_line in proc.stdout:
                    if self._stop_event.is_set():
                        break
                    line = strip_ansi(raw_line).strip()
                    if not line:
                        continue
                    last_lines.append(line)
                    if len(last_lines) > 12:
                        last_lines.pop(0)

                    if token_mode and "Registered tunnel connection" in line:
                        self._update(
                            status="online",
                            detail="Named Cloudflare Tunnel connected (use your configured hostname).",
                        )
                        found_event.set()
                        continue

                    match = url_regex.search(line)
                    if match:
                        url = match.group(0).rstrip("/")
                        if self.get_state().public_url != url:
                            self._update(
                                active_mode=active_mode,
                                status="online",
                                public_url=url,
                                detail=ready_detail,
                            )
                        found_event.set()
            finally:
                rc = proc.poll()
                if not self._stop_event.is_set() and rc is not None and not found_event.is_set():
                    tail = " | ".join(last_lines[-2:]) if last_lines else f"exit code {rc}"
                    self._update(
                        active_mode=active_mode,
                        status="error",
                        detail=f"Tunnel exited before publishing a URL ({tail}).",
                    )
                    found_event.set()

        thread = threading.Thread(target=reader, name=f"macdrop-{active_mode}", daemon=True)
        thread.start()

        found_event.wait(timeout=wait_seconds)
        return self.get_state()

    def stop(self) -> None:
        self._stop_event.set()
        proc = self._proc
        self._proc = None
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        if (
            self.requested_mode == "tailscale-funnel"
            and self._tailscale_bin
            and not self._tailscale_cleaned
        ):
            self._tailscale_cleaned = True
            try:
                subprocess.run(
                    [str(self._tailscale_bin), "funnel", "--bg", "off"],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass
        self._update(status="stopped", detail="Tunnel stopped.")
