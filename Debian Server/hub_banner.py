"""Pure helpers for hub addresses, WiFi QR payloads, banner text, and file writes.

Kept separate from ``hub_network.py`` so both modules stay inside the server
file-size limit. No system probes run here; only string parsing/formatting and
the atomic change-only file writer live in this module.
"""
from __future__ import annotations

import os
from pathlib import Path

HOTSPOT_IP = "10.42.0.1"
HOTSPOT_SSID = "Lumina Hub"
HOTSPOT_PASSWORD = "lumina2026"
HUB_PORT = 8000


def parse_interface_addresses(ip_output: str) -> dict[str, list[str]]:
    """Group global IPv4 addresses by interface from ``ip -4 -o addr`` output."""
    interfaces: dict[str, list[str]] = {}
    for line in ip_output.splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[2] != "inet":
            continue
        interface = parts[1].split("@", 1)[0]
        address = parts[3].split("/", 1)[0]
        interfaces.setdefault(interface, []).append(address)
    return interfaces


def parse_lan_addresses(ip_output: str) -> list[str]:
    """Return non-hotspot, non-loopback IPv4 addresses from ``ip -4 -o addr``."""
    addresses: list[str] = []
    for interface_addresses in parse_interface_addresses(ip_output).values():
        for address in interface_addresses:
            if (
                address == HOTSPOT_IP
                or address.startswith("127.")
                or address.startswith("169.254.")
                or address in addresses
            ):
                continue
            addresses.append(address)
    return sorted(addresses)


def parse_hotspot_active(ip_output: str) -> bool:
    """Whether the hotspot gateway address is currently assigned."""
    return any(
        HOTSPOT_IP in addresses
        for addresses in parse_interface_addresses(ip_output).values()
    )


def parse_default_route(route_output: str) -> tuple[str, str]:
    """Return ``(gateway, device)`` for the preferred IPv4 default route."""
    fallback_device = ""
    for line in route_output.splitlines():
        parts = line.split()
        if not parts or parts[0] != "default":
            continue
        device = (
            parts[parts.index("dev") + 1]
            if "dev" in parts and len(parts) > parts.index("dev") + 1
            else ""
        )
        gateway = (
            parts[parts.index("via") + 1]
            if "via" in parts and len(parts) > parts.index("via") + 1
            else ""
        )
        if device and gateway:
            return gateway, device
        if device and not fallback_device:
            fallback_device = device
    return "", fallback_device


def hub_urls(addresses: list[str], *, hotspot_active: bool = True) -> list[str]:
    """Return router-LAN URLs first, then the hotspot URL when it is active."""
    urls = [f"https://{address}:{HUB_PORT}" for address in addresses]
    if hotspot_active:
        urls.append(f"https://{HOTSPOT_IP}:{HUB_PORT}")
    return urls


class WifiQrError(RuntimeError):
    """Raised when the connected WiFi network or its QR payload is missing."""


def _qr_escape(value: str) -> str:
    """Escape ZXing WiFi QR meta characters."""
    return "".join(f"\\{character}" if character in '\\;,:,"' else character for character in value)


def wifi_qr_payload(ssid: str, password: str = "", key_mgmt: str = "wpa-psk") -> str:
    """Build the WiFi QR payload for a network, or raise when credentials are absent."""
    ssid = (ssid or "").strip()
    if not ssid:
        raise WifiQrError("WiFi network name is empty")
    kind = (key_mgmt or "").strip().lower()
    if kind in ("", "none", "open"):
        return f"WIFI:T:nopass;S:{_qr_escape(ssid)};;"
    auth = "WEP" if "wep" in kind else ("SAE" if "sae" in kind else "WPA")
    if not password:
        raise WifiQrError(f"WiFi password is not available for {ssid}")
    return f"WIFI:T:{auth};S:{_qr_escape(ssid)};P:{_qr_escape(password)};;"


def render_issue(  # noqa: PLR0913
    addresses: list[str],
    qr_block: str = "",
    *,
    hotspot_active: bool = True,
    wifi_ssid: str = "",
    wifi_password: str = "",
    qr_error: str = "",
    wifi_address: str = "",
) -> str:
    """Build the boot console banner with the server WiFi IP and WiFi QR code."""
    lines = [
        "",
        "============================================================",
        "   LUMINA HUB",
        "============================================================",
        "",
    ]
    server_address = wifi_address or (addresses[0] if addresses else "")
    if server_address:
        lines.append(f"   Server (WiFi):        https://{server_address}:{HUB_PORT}")
    elif not hotspot_active:
        lines.append("   Server: waiting for a network address...")
    if hotspot_active:
        lines.append(f"   Server (hotspot):     https://{HOTSPOT_IP}:{HUB_PORT}")
    lines.append("")
    if hotspot_active:
        lines.extend(
            (
                f"   Hotspot:  {HOTSPOT_SSID}",
                f"   Password: {HOTSPOT_PASSWORD}",
                "",
                "   Scan QR to connect to WiFi:",
                "",
            )
        )
        if qr_block:
            lines.extend((qr_block, ""))
        if qr_error:
            lines.extend((f"   QR error: {qr_error}", ""))
        lines.extend(
            (
                "   Then open in browser:",
                f"   https://{HOTSPOT_IP}:{HUB_PORT}",
                "",
            )
        )
    else:
        if wifi_ssid:
            lines.append(f"   WiFi:     {wifi_ssid}")
            if wifi_password:
                lines.append(f"   Password: {wifi_password}")
            lines.append("")
        if qr_error:
            lines.extend((f"   QR error: {qr_error}", ""))
        elif qr_block:
            lines.extend(("   Scan QR to connect to WiFi:", "", qr_block, ""))
        if server_address:
            lines.extend(
                (
                    "   Then open in browser:",
                    f"   https://{server_address}:{HUB_PORT}",
                    "",
                )
            )
    if addresses:
        lines.extend(
            (
                "   Devices on the same WiFi/router: open the WiFi/router address above.",
                "",
            )
        )
    lines.extend(
        (
            "============================================================",
            "",
        )
    )
    return "\n".join(lines)


def _write_if_changed(path: Path, content: str, *, mode: int | None = None) -> bool:
    """Atomically replace a file only when its contents change."""
    try:
        if path.read_text(encoding="utf-8") == content:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.lumina.tmp")
    temporary.write_text(content, encoding="utf-8")
    if mode is not None:
        os.chmod(temporary, mode)
    os.replace(temporary, path)
    return True


def render_lan_dns(interface: str, gateway: str = "") -> str:
    """Build /etc/dnsmasq.d/lumina-lan.conf for the wired LAN side."""
    lines = ["# Managed by Lumina Hub (hub_network.py); do not edit."]
    if interface:
        lines.extend(
            (
                f"server={gateway}" if gateway else "no-resolv",
                "",
                "bind-interfaces",
                f"interface={interface}",
                f"no-dhcp-interface={interface}",
                "port=53",
                "domain-needed",
                "bogus-priv",
                "",
            )
        )
    else:
        lines.extend(
            (
                "# No wired LAN address yet; stay on loopback until one appears.",
                "listen-address=127.0.0.1",
                "bind-interfaces",
                "no-resolv",
                "port=53",
                "",
            )
        )
    return "\n".join(lines)
