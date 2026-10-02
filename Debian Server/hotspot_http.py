"""Manage the hotspot's IPv4 HTTP redirect without changing LAN firewall rules.

Port 80 traffic is redirected to the plaintext probe port, never to the hub
port: the operating systems probe the captive portal with plain HTTP, and the
hub port speaks HTTPS once ``data/tls/`` holds a certificate (see ADR-008).
"""

import argparse
import re
import shlex
import shutil
import subprocess
import sys


GATEWAY = "10.42.0.1/32"
COMMENT = "lumina-hotspot-http-v1"
MAX_MANAGED_RULES = 16

# The plaintext captive-portal probe listener opened by main.py.
REDIRECT_PORT = 8080
# Releases before the split listener redirected to the plaintext hub port.
# Still recognised so an upgrade can replace those rules instead of refusing
# to touch a rule it wrote itself.
LEGACY_REDIRECT_PORTS = ("8000",)


def _interface(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,15}", value):
        raise ValueError("Invalid hotspot interface")
    return value


def _run(iptables: str, args: list[str]) -> str:
    result = subprocess.run(
        [iptables, "-w", "5", "-t", "nat", *args],
        check=True, capture_output=True, text=True, timeout=10,
    )
    return result.stdout


def _managed_rules(iptables: str) -> list[tuple[str, list[str]]]:
    managed = []
    for line in _run(iptables, ["-S", "PREROUTING"]).splitlines():
        rule = shlex.split(line)
        if "--comment" not in rule or rule[rule.index("--comment") + 1] != COMMENT:
            continue
        if rule[:2] != ["-A", "PREROUTING"] or len(rule[2:]) % 2:
            raise ValueError("Unexpected managed HTTP rule; inspect it before changing it")
        pairs = list(zip(rule[2::2], rule[3::2]))
        interfaces = [value for key, value in pairs if key == "-i"]
        ports = [value for key, value in pairs if key == "--to-ports"]
        expected = {
            ("-d", GATEWAY), ("-p", "tcp"), ("-m", "tcp"),
            ("--dport", "80"), ("-m", "comment"), ("--comment", COMMENT),
            ("-j", "REDIRECT"),
        }
        if (len(interfaces) != 1 or len(ports) != 1
                or ports[0] not in (str(REDIRECT_PORT), *LEGACY_REDIRECT_PORTS)
                or len(pairs) != len(expected) + 2
                or set(pairs) != expected | {("-i", interfaces[0]),
                                             ("--to-ports", ports[0])}):
            raise ValueError("Unexpected managed HTTP rule; inspect it before changing it")
        managed.append((_interface(interfaces[0]), rule[2:]))
    if len(managed) > MAX_MANAGED_RULES:
        raise ValueError("Too many managed HTTP rules; inspect them before changing them")
    return managed


def apply(iptables: str, interface: str) -> None:
    """Install one constrained rule, retaining existing rules if insertion fails."""
    interface = _interface(interface)
    existing = _managed_rules(iptables)
    target = str(REDIRECT_PORT)
    mine = [rule for owner, rule in existing if owner == interface]
    if not any(target in rule for rule in mine):
        _run(iptables, [
            "-A", "PREROUTING", "-i", interface, "-d", GATEWAY, "-p", "tcp",
            "-m", "tcp", "--dport", "80", "-m", "comment", "--comment", COMMENT,
            "-j", "REDIRECT", "--to-ports", target,
        ])
    # Drop the leftovers, including a rule left on the old port by an upgrade.
    for rule in mine:
        if target not in rule:
            _run(iptables, ["-D", "PREROUTING", *rule])


def remove(iptables: str) -> None:
    """Remove only validated rules bearing this helper's ownership marker."""
    for _, rule in _managed_rules(iptables):
        _run(iptables, ["-D", "PREROUTING", *rule])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("apply", "remove"))
    parser.add_argument("--interface")
    args = parser.parse_args()
    if args.action == "apply" and args.interface is None:
        parser.error("apply requires --interface")
    iptables = shutil.which("iptables")
    if not iptables:
        parser.error("iptables is required for the hotspot HTTP redirect")
    try:
        if args.action == "apply":
            apply(iptables, args.interface)
        else:
            remove(iptables)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.stderr.write(f"Hotspot HTTP configuration failed: {error}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
