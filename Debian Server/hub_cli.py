"""Command-line entry point for ``hub_network.py``."""
import argparse
import sys

from hub_network import (
    _banner_content,
    _run,
    hub_urls,
    parse_hotspot_active,
    parse_lan_addresses,
    refresh,
    render_issue,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--print", action="store_true", help="print the console banner only")
    parser.add_argument("--urls", action="store_true", help="print hub URLs, one per line")
    parser.add_argument("--no-restart", action="store_true", help="do not restart lumina-hub")
    parser.add_argument("--quiet", action="store_true", help="print only errors")
    parser.add_argument("--redraw", action="store_true", help="force the console banner to redraw")
    args = parser.parse_args()

    if args.print or args.urls:
        ip_output = _run(["ip", "-4", "-o", "addr", "show"])
        addresses = parse_lan_addresses(ip_output)
        hotspot_active = parse_hotspot_active(ip_output)
        if args.print:
            banner = _banner_content(ip_output)
            if banner["qr_error"]:
                print(f"[ERROR] Could not build WiFi QR code: {banner['qr_error']}", file=sys.stderr)  # noqa: T201
            sys.stdout.write(
                render_issue(
                    addresses,
                    str(banner["qr_block"]),
                    hotspot_active=hotspot_active,
                    wifi_ssid=str(banner["wifi_ssid"]),
                    wifi_password=str(banner["wifi_password"]),
                    qr_error=str(banner["qr_error"]),
                    wifi_address=str(banner["wifi_address"]),
                )
            )
        else:
            print("\n".join(hub_urls(addresses, hotspot_active=hotspot_active)))  # noqa: T201
        return 0

    result = refresh(restart=not args.no_restart, redraw=args.redraw)
    if result["qr_error"]:
        print(f"[ERROR] Could not build WiFi QR code: {result['qr_error']}", file=sys.stderr)  # noqa: T201
    if not args.quiet:
        urls = hub_urls(
            result["addresses"], hotspot_active=bool(result["hotspot_active"])
        )
        print(f"[INFO] Hub network refreshed ({' '.join(urls) or 'no address yet'})")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
