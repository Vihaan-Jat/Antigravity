"""Network detection and specific-network guard (macOS + Linux)."""

from __future__ import annotations

import ipaddress
import platform
import re
import socket
import subprocess
import time
from dataclasses import dataclass, field
from typing import Optional


def _run_cmd(cmd: list[str], timeout: float = 3.0) -> str:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _netmask_hex_to_prefix(mask_hex: str) -> Optional[int]:
    try:
        mask_int = int(mask_hex, 16)
        ip = ipaddress.IPv4Address(mask_int)
        return ipaddress.IPv4Network(f"0.0.0.0/{ip}").prefixlen
    except (ValueError, TypeError):
        return None


@dataclass
class NetworkSnapshot:
    timestamp: float
    os_name: str
    interface: Optional[str] = None
    ip_address: Optional[str] = None
    interfaces: list[dict] = field(default_factory=list)
    ssid: Optional[str] = None
    ssid_redacted: bool = False
    gateway: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp,
            "os": self.os_name,
            "interface": self.interface,
            "ip_address": self.ip_address,
            "interfaces": self.interfaces,
            "ssid": self.ssid,
            "ssid_redacted": self.ssid_redacted,
            "gateway": self.gateway,
        }


@dataclass
class NetworkStatus:
    allowed: bool
    reason: str
    snapshot: NetworkSnapshot
    guard_enabled: bool

    def to_dict(self) -> dict:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "guard_enabled": self.guard_enabled,
            "snapshot": self.snapshot.to_dict(),
        }


def _detect_primary_ip() -> Optional[str]:
    """Best-effort detection of the primary outbound IPv4 address."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.5)
        try:
            sock.connect(("1.1.1.1", 80))
            return sock.getsockname()[0]
        finally:
            sock.close()
    except OSError:
        return None


def _parse_macos_ifconfig(output: str) -> list[dict]:
    items: list[dict] = []
    current_iface: Optional[str] = None
    for line in output.splitlines():
        iface_match = re.match(r"^([a-zA-Z0-9]+):\s+flags=", line)
        if iface_match:
            current_iface = iface_match.group(1)
            continue
        if not current_iface:
            continue
        inet_match = re.search(
            r"\binet\s+(\d+\.\d+\.\d+\.\d+)\s+netmask\s+(0x[0-9a-fA-F]+|\d+\.\d+\.\d+\.\d+)",
            line,
        )
        if inet_match:
            ip = inet_match.group(1)
            if ip.startswith("127."):
                continue
            mask_raw = inet_match.group(2)
            prefix = (
                _netmask_hex_to_prefix(mask_raw)
                if mask_raw.startswith("0x")
                else ipaddress.IPv4Network(f"0.0.0.0/{mask_raw}").prefixlen
            )
            cidr = f"{ip}/{prefix}" if prefix is not None else ip
            items.append({"name": current_iface, "ip": ip, "cidr": cidr})
    return items


def _detect_macos_ssid(iface: str) -> tuple[Optional[str], bool]:
    # macOS Sonoma/Sequoia+: ipconfig getsummary is the most reliable command.
    summary = _run_cmd(["ipconfig", "getsummary", iface])
    if summary:
        match = re.search(r"^\s*SSID\s*:\s*(.+?)\s*$", summary, re.MULTILINE)
        if match:
            val = match.group(1).strip()
            if val.lower() in ("<redacted>", "redacted"):
                return None, True
            if val:
                return val, False

    # Fallback: networksetup -getairportnetwork
    out = _run_cmd(["networksetup", "-getairportnetwork", iface])
    match = re.search(r"Current Wi-Fi Network:\s*(.+?)\s*$", out)
    if match:
        val = match.group(1).strip()
        if val.lower() in ("<redacted>", "redacted"):
            return None, True
        return val, False
    return None, False


def _detect_macos_default_route() -> tuple[Optional[str], Optional[str]]:
    out = _run_cmd(["route", "-n", "get", "default"])
    iface = None
    gateway = None
    m_iface = re.search(r"^\s*interface:\s*(\S+)", out, re.MULTILINE)
    if m_iface:
        iface = m_iface.group(1)
    m_gw = re.search(r"^\s*gateway:\s*(\S+)", out, re.MULTILINE)
    if m_gw:
        gateway = m_gw.group(1)
    return iface, gateway


def _parse_linux_interfaces() -> list[dict]:
    out = _run_cmd(["ip", "-4", "-o", "addr", "show", "scope", "global"])
    items: list[dict] = []
    for line in out.splitlines():
        match = re.match(r"^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+/\d+)", line)
        if match:
            iface, cidr = match.group(1), match.group(2)
            ip = cidr.split("/")[0]
            if not ip.startswith("127."):
                items.append({"name": iface, "ip": ip, "cidr": cidr})
    return items


def _detect_linux_default_route() -> tuple[Optional[str], Optional[str]]:
    out = _run_cmd(["ip", "route", "show", "default"])
    iface = None
    gateway = None
    m_gw = re.search(r"\bvia\s+(\d+\.\d+\.\d+\.\d+)", out)
    if m_gw:
        gateway = m_gw.group(1)
    m_dev = re.search(r"\bdev\s+(\S+)", out)
    if m_dev:
        iface = m_dev.group(1)
    return iface, gateway


def _detect_linux_ssid(iface: Optional[str]) -> Optional[str]:
    cmd = ["iwgetid", "-r"] + ([iface] if iface else [])
    val = _run_cmd(cmd).strip()
    return val or None


def get_network_snapshot(interface: Optional[str] = None) -> NetworkSnapshot:
    os_name = platform.system().lower()
    snap = NetworkSnapshot(timestamp=time.time(), os_name=os_name)

    if os_name == "darwin":
        ifaces = _parse_macos_ifconfig(_run_cmd(["ifconfig"]))
        default_iface, gateway = _detect_macos_default_route()
        target_iface = interface or default_iface or (ifaces[0]["name"] if ifaces else "en0")
        snap.interfaces = ifaces
        snap.interface = target_iface
        snap.gateway = gateway
        snap.ssid, snap.ssid_redacted = _detect_macos_ssid(target_iface)
        for entry in ifaces:
            if entry["name"] == target_iface:
                snap.ip_address = entry["ip"]
                break
        if not snap.ip_address:
            snap.ip_address = _detect_primary_ip()
    else:
        ifaces = _parse_linux_interfaces()
        default_iface, gateway = _detect_linux_default_route()
        target_iface = interface or default_iface or (ifaces[0]["name"] if ifaces else None)
        snap.interfaces = ifaces
        snap.interface = target_iface
        snap.gateway = gateway
        snap.ssid = _detect_linux_ssid(target_iface)
        for entry in ifaces:
            if entry["name"] == target_iface:
                snap.ip_address = entry["ip"]
                break
        if not snap.ip_address:
            snap.ip_address = _detect_primary_ip()

    return snap


def get_lan_ips(interface: Optional[str] = None) -> list[str]:
    snap = get_network_snapshot(interface)
    ips: list[str] = []
    if interface:
        for entry in snap.interfaces:
            if entry["name"] == interface and entry["ip"] not in ips:
                ips.append(entry["ip"])
    else:
        for entry in snap.interfaces:
            if entry["ip"] not in ips:
                ips.append(entry["ip"])
    if snap.ip_address and snap.ip_address not in ips and not snap.ip_address.startswith("127."):
        ips.insert(0, snap.ip_address)
    return ips


class NetworkGuard:
    """Checks whether the host machine is currently on an allowed network."""

    def __init__(
        self,
        allowed_ssids: Optional[list[str]] = None,
        allowed_subnets: Optional[list[str]] = None,
        allowed_gateways: Optional[list[str]] = None,
        interface: Optional[str] = None,
    ) -> None:
        self.allowed_ssids = [s.strip() for s in (allowed_ssids or []) if s.strip()]
        self.allowed_gateways = [g.strip() for g in (allowed_gateways or []) if g.strip()]
        self.allowed_subnets: list[ipaddress.IPv4Network] = []
        for raw in allowed_subnets or []:
            cleaned = raw.strip()
            if not cleaned:
                continue
            net = ipaddress.ip_network(cleaned, strict=False)
            if not isinstance(net, ipaddress.IPv4Network):
                raise ValueError(f"Only IPv4 CIDR subnets are currently supported: {cleaned}")
            self.allowed_subnets.append(net)
        self.interface = interface

    @property
    def enabled(self) -> bool:
        return bool(self.allowed_ssids or self.allowed_subnets or self.allowed_gateways)

    def evaluate(self, snapshot: Optional[NetworkSnapshot] = None) -> NetworkStatus:
        snap = snapshot or get_network_snapshot(self.interface)
        if not self.enabled:
            return NetworkStatus(
                allowed=True,
                reason="Any network allowed",
                snapshot=snap,
                guard_enabled=False,
            )

        reasons: list[str] = []

        if self.allowed_ssids:
            if snap.ssid and snap.ssid in self.allowed_ssids:
                return NetworkStatus(True, f"Connected to Wi-Fi '{snap.ssid}'", snap, True)
            if snap.ssid_redacted:
                reasons.append(
                    "macOS redacted the Wi-Fi SSID (grant Location Services to Terminal/Python "
                    "or use --allowed-subnet / --allowed-gateway instead)"
                )
            elif snap.ssid:
                reasons.append(
                    f"Wi-Fi '{snap.ssid}' is not in allowed list ({', '.join(self.allowed_ssids)})"
                )
            else:
                reasons.append(
                    f"Not connected to an allowed Wi-Fi network ({', '.join(self.allowed_ssids)})"
                )

        if self.allowed_subnets:
            candidate_ips = []
            if self.interface:
                candidate_ips = [e["ip"] for e in snap.interfaces if e["name"] == self.interface]
            else:
                candidate_ips = [e["ip"] for e in snap.interfaces]
                if snap.ip_address and snap.ip_address not in candidate_ips:
                    candidate_ips.append(snap.ip_address)
            for raw_ip in candidate_ips:
                try:
                    ip = ipaddress.IPv4Address(raw_ip)
                except ValueError:
                    continue
                for net in self.allowed_subnets:
                    if ip in net:
                        return NetworkStatus(
                            True,
                            f"IP {ip} matches allowed subnet {net}",
                            snap,
                            True,
                        )
            subnet_list = ", ".join(str(n) for n in self.allowed_subnets)
            reasons.append(
                f"Active IP ({snap.ip_address or 'none'}) is outside allowed subnet(s): {subnet_list}"
            )

        if self.allowed_gateways:
            if snap.gateway and snap.gateway in self.allowed_gateways:
                return NetworkStatus(
                    True,
                    f"Default gateway {snap.gateway} matches allowed list",
                    snap,
                    True,
                )
            reasons.append(
                f"Default gateway ({snap.gateway or 'none'}) is not in allowed list "
                f"({', '.join(self.allowed_gateways)})"
            )

        return NetworkStatus(
            allowed=False,
            reason="; ".join(reasons) or "Network check failed",
            snapshot=snap,
            guard_enabled=True,
        )
