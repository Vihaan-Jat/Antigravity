"""Configuration loading, validation, and CLI parsing for MacDrop."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

DEFAULT_PORT = 8420
DEFAULT_SHARED_DIR = Path.home() / "MacDrop"
VALID_TUNNEL_MODES = (
    "auto",
    "cloudflare",
    "pinggy",
    "tailscale",
    "tailscale-funnel",
    "lan",
)


def _split_csv(value: Optional[str]) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


@dataclass
class Config:
    shared_dir: Path = field(default_factory=lambda: DEFAULT_SHARED_DIR)
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    tunnel_mode: str = "auto"
    tunnel_token: Optional[str] = None
    pin: Optional[str] = None
    require_auth: bool = True
    read_only: bool = False
    allow_delete: bool = False
    show_hidden: bool = False
    max_upload_mb: int = 2048
    max_zip_mb: int = 1024
    allowed_ssids: list[str] = field(default_factory=list)
    allowed_subnets: list[str] = field(default_factory=list)
    allowed_gateways: list[str] = field(default_factory=list)
    interface: Optional[str] = None
    wait_for_network: bool = False
    network_check_interval: float = 15.0
    open_host: bool = False
    session_ttl_hours: int = 24
    config_path: Optional[Path] = None

    def normalized(self) -> "Config":
        self.shared_dir = Path(self.shared_dir).expanduser().resolve()
        if self.tunnel_mode not in VALID_TUNNEL_MODES:
            raise ValueError(
                f"Invalid tunnel mode '{self.tunnel_mode}'. "
                f"Choose from: {', '.join(VALID_TUNNEL_MODES)}"
            )
        if not (0 <= self.port <= 65535):
            raise ValueError(f"Port must be between 0 and 65535, got {self.port}.")
        if self.max_upload_mb < 1:
            raise ValueError("max_upload_mb must be at least 1.")
        if self.max_zip_mb < 1:
            raise ValueError("max_zip_mb must be at least 1.")
        if self.network_check_interval < 2:
            self.network_check_interval = 2.0
        # Remote tunnels must always enforce authentication.
        if self.tunnel_mode != "lan":
            self.require_auth = True
        if self.read_only:
            self.allow_delete = False
        return self

    def to_public_dict(self) -> dict:
        data = asdict(self)
        data["shared_dir"] = str(self.shared_dir)
        data["config_path"] = str(self.config_path) if self.config_path else None
        data.pop("pin", None)
        data.pop("tunnel_token", None)
        return data


def _load_json_config(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)
    if not isinstance(raw, dict):
        raise ValueError(f"Config file {path} must contain a JSON object.")
    return raw


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="macdrop",
        description=(
            "MacDrop — Transfer files from any Mac mini to your iPad across "
            "different networks with optional network-lock protection."
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to a JSON config file (defaults to ./config.json if present).",
    )
    parser.add_argument(
        "--dir",
        dest="shared_dir",
        type=Path,
        default=None,
        help=f"Folder on the Mac to share (default: {DEFAULT_SHARED_DIR}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"Local TCP port (default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--host",
        type=str,
        default=None,
        help="Local bind address (defaults to 127.0.0.1 for tunnels, 0.0.0.0 for LAN).",
    )
    parser.add_argument(
        "--mode",
        dest="tunnel_mode",
        choices=VALID_TUNNEL_MODES,
        default=None,
        help=(
            "Connection mode: 'auto' (Cloudflare -> Pinggy SSH), 'cloudflare', "
            "'pinggy', 'tailscale', 'tailscale-funnel', or 'lan'."
        ),
    )
    parser.add_argument(
        "--tunnel-token",
        type=str,
        default=None,
        help="Optional Cloudflare named tunnel token for a permanent custom URL.",
    )
    parser.add_argument(
        "--pin",
        type=str,
        default=None,
        help="Custom passcode/PIN (4-64 chars). Auto-generated if omitted.",
    )
    parser.add_argument(
        "--no-auth",
        action="store_true",
        default=False,
        help="Disable passcode ONLY in local '--mode lan' mode.",
    )
    parser.add_argument(
        "--read-only",
        action="store_true",
        default=False,
        help="Only allow Mac -> iPad downloads (disable uploads & new folders).",
    )
    parser.add_argument(
        "--allow-delete",
        action="store_true",
        default=False,
        help="Allow deleting files from the shared folder via the web UI.",
    )
    parser.add_argument(
        "--show-hidden",
        action="store_true",
        default=False,
        help="Show dotfiles such as .env or .git inside the shared folder.",
    )
    parser.add_argument(
        "--max-upload-mb",
        type=int,
        default=None,
        help="Maximum upload size per file in MB (default: 2048).",
    )
    parser.add_argument(
        "--max-zip-mb",
        type=int,
        default=None,
        help="Maximum combined uncompressed size for ZIP downloads in MB (default: 1024).",
    )
    parser.add_argument(
        "--allowed-ssid",
        dest="allowed_ssids",
        type=str,
        default=None,
        help="Comma-separated Wi-Fi SSID name(s) the Mac must be connected to.",
    )
    parser.add_argument(
        "--allowed-subnet",
        dest="allowed_subnets",
        type=str,
        default=None,
        help="Comma-separated CIDR subnet(s) the Mac must belong to (e.g. 192.168.1.0/24).",
    )
    parser.add_argument(
        "--allowed-gateway",
        dest="allowed_gateways",
        type=str,
        default=None,
        help="Comma-separated default router/gateway IP(s) allowed (e.g. 192.168.1.1).",
    )
    parser.add_argument(
        "--interface",
        type=str,
        default=None,
        help="Specific network interface to monitor or bind (e.g. en0).",
    )
    parser.add_argument(
        "--wait-for-network",
        action="store_true",
        default=False,
        help="Wait until the Mac connects to the allowed network before serving.",
    )
    parser.add_argument(
        "--network-check-interval",
        type=float,
        default=None,
        help="Seconds between network guard checks (default: 15).",
    )
    parser.add_argument(
        "--open-host",
        action="store_true",
        default=False,
        help="Open the local Mac pairing dashboard (with QR code) in your browser.",
    )
    parser.add_argument(
        "--session-ttl-hours",
        type=int,
        default=None,
        help="How long an iPad session stays signed in (default: 24 hours).",
    )
    return parser


def load_config(argv: Optional[list[str]] = None, project_root: Optional[Path] = None) -> Config:
    parser = build_parser()
    args = parser.parse_args(argv)

    cfg_path = args.config
    if cfg_path is None and project_root is not None:
        candidate = project_root / "config.json"
        if candidate.is_file():
            cfg_path = candidate

    raw: dict = {}
    if cfg_path is not None:
        cfg_path = Path(cfg_path).expanduser().resolve()
        if not cfg_path.is_file():
            raise FileNotFoundError(f"Config file not found: {cfg_path}")
        raw = _load_json_config(cfg_path)

    def _list_field(key: str, cli_csv: Optional[str]) -> list[str]:
        if cli_csv is not None:
            return _split_csv(cli_csv)
        val = raw.get(key)
        if isinstance(val, list):
            return [str(v).strip() for v in val if str(v).strip()]
        if isinstance(val, str):
            return _split_csv(val)
        return []

    import os

    tunnel_mode = args.tunnel_mode or raw.get("tunnel_mode") or os.environ.get("MACDROP_MODE") or "auto"
    default_host = "0.0.0.0" if tunnel_mode == "lan" else "127.0.0.1"
    host = args.host or raw.get("host") or default_host
    port = args.port if args.port is not None else int(raw.get("port", DEFAULT_PORT))
    shared_dir = args.shared_dir or raw.get("shared_dir") or os.environ.get("MACDROP_DIR") or DEFAULT_SHARED_DIR
    pin = args.pin or raw.get("pin") or os.environ.get("MACDROP_PIN") or None
    tunnel_token = args.tunnel_token or raw.get("tunnel_token") or os.environ.get("MACDROP_TUNNEL_TOKEN") or None

    require_auth = bool(raw.get("require_auth", True))
    if args.no_auth:
        if tunnel_mode != "lan":
            raise ValueError("--no-auth is only allowed when running with '--mode lan'.")
        require_auth = False

    cfg = Config(
        shared_dir=Path(shared_dir),
        host=str(host),
        port=port,
        tunnel_mode=str(tunnel_mode),
        tunnel_token=tunnel_token,
        pin=str(pin) if pin is not None else None,
        require_auth=require_auth,
        read_only=bool(args.read_only or raw.get("read_only", False)),
        allow_delete=bool(args.allow_delete or raw.get("allow_delete", False)),
        show_hidden=bool(args.show_hidden or raw.get("show_hidden", False)),
        max_upload_mb=int(args.max_upload_mb if args.max_upload_mb is not None else raw.get("max_upload_mb", 2048)),
        max_zip_mb=int(args.max_zip_mb if args.max_zip_mb is not None else raw.get("max_zip_mb", 1024)),
        allowed_ssids=_list_field("allowed_ssids", args.allowed_ssids),
        allowed_subnets=_list_field("allowed_subnets", args.allowed_subnets),
        allowed_gateways=_list_field("allowed_gateways", args.allowed_gateways),
        interface=args.interface or raw.get("interface") or None,
        wait_for_network=bool(args.wait_for_network or raw.get("wait_for_network", False)),
        network_check_interval=float(
            args.network_check_interval
            if args.network_check_interval is not None
            else raw.get("network_check_interval", 15.0)
        ),
        open_host=bool(args.open_host or raw.get("open_host", False)),
        session_ttl_hours=int(
            args.session_ttl_hours
            if args.session_ttl_hours is not None
            else raw.get("session_ttl_hours", 24)
        ),
        config_path=cfg_path,
    )
    return cfg.normalized()
