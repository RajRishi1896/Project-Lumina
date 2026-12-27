#!/usr/bin/env python3
"""Generate the hub's HTTPS material: a local CA and a server certificate.

Creates ``data/tls/hub-ca.{key,crt}`` and ``data/tls/hub.{key,crt}`` using the
system ``openssl`` binary, so no new Python dependency is needed on a hub.
Both private keys are written with mode 600. The run is idempotent: existing
material that is still valid for at least 30 more days is left untouched.
Ordinary renewal preserves the local CA; --force intentionally rotates it.

Usage:
    venv/bin/python scripts/make_hub_cert.py [--force]
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time

HUB_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HUB_ROOT))

from app.tls_config import CertPaths, cert_paths, tls_dir  # noqa: E402

CA_DAYS = 3650
SERVER_DAYS = 825
RENEW_WINDOW_SECONDS = 30 * 24 * 3600
FIXED_NAMES = ("lumina.hub", "localhost")
FIXED_ADDRESSES = ("127.0.0.1", "10.42.0.1")


def _openssl() -> str:
    """Return the openssl executable path."""
    binary = shutil.which("openssl")
    if binary is None:
        raise SystemExit("openssl is required: install it with 'apt install openssl'")
    return binary


def _run(binary: str, *arguments: str) -> str:
    """Run one openssl command and fail loudly on error."""
    result = subprocess.run(
        [binary, *arguments], capture_output=True, text=True, timeout=120
    )
    if result.returncode:
        raise SystemExit(f"openssl {' '.join(arguments[:2])} failed:\n{result.stderr.strip()}")
    return result.stdout.strip()


def _local_addresses() -> list[str]:
    """Return this machine's IPv4 addresses, best effort."""
    ip = shutil.which("ip")
    if ip:
        try:
            result = subprocess.run(
                [ip, "-j", "-4", "addr", "show"],
                capture_output=True, text=True, timeout=5, check=True,
            )
            return list(dict.fromkeys(
                address["local"]
                for interface in json.loads(result.stdout)
                for address in interface.get("addr_info", [])
                if address.get("family") == "inet"
                and not address["local"].startswith("169.254.")
            ))
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            pass
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    return [info[4][0] for info in infos]


def _subject_alt_names() -> str:
    """Build the SAN list, adding any local address the hub answers on."""
    names = [f"DNS:{name}" for name in FIXED_NAMES]
    addresses = list(FIXED_ADDRESSES)
    addresses.extend(a for a in _local_addresses() if a not in addresses)
    return ",".join([*names, *(f"IP:{address}" for address in addresses)])


def _expiry(binary: str, certificate: Path) -> str:
    """Return the certificate's notAfter date as an ISO timestamp."""
    raw = _run(binary, "x509", "-in", str(certificate), "-noout", "-enddate")
    # openssl prints "notAfter=Aug  4 18:51:19 2029 GMT"; ssl parses that form.
    expires = ssl.cert_time_to_seconds(raw.rpartition("=")[2])
    return datetime.datetime.fromtimestamp(
        expires, datetime.timezone.utc
    ).isoformat()


def _is_current(binary: str) -> bool:
    """Whether TLS material is unexpired and covers the current addresses."""
    paths = cert_paths()
    if not paths.all_exist():
        return False
    if subprocess.run(
        [binary, "x509", "-in", str(paths.cert), "-noout", "-checkend", str(RENEW_WINDOW_SECONDS)],
        capture_output=True,
        timeout=60,
    ).returncode != 0:
        return False
    names = _run(binary, "x509", "-in", str(paths.cert), "-noout", "-ext", "subjectAltName")
    actual = {name.strip() for name in names.replace("IP Address:", "IP:").splitlines()[-1].split(",")}
    return actual == set(_subject_alt_names().split(","))


def _generate(binary: str, *, rotate_ca: bool = False) -> None:
    """Create or renew the server certificate, rotating the CA only on request."""
    paths = cert_paths()
    directory = tls_dir()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)

    has_ca_key = paths.ca_key.is_file()
    has_ca_cert = paths.ca_cert.is_file()
    has_leaf = paths.key.exists() or paths.cert.exists()
    if not rotate_ca and has_ca_key != has_ca_cert:
        raise SystemExit("TLS CA files are incomplete; inspect them and use --force to rotate the CA")
    if not rotate_ca and not has_ca_key and has_leaf:
        raise SystemExit("TLS leaf exists without its CA; inspect it and use --force to rotate the CA")
    create_ca = rotate_ca or not has_ca_key

    # OpenSSL creates private files under this restrictive mask. Tighten any
    # existing key first because truncating it would preserve its old mode.
    for key in (paths.ca_key, paths.key):
        if key.exists():
            key.chmod(0o600)
    previous_umask = os.umask(0o077)
    try:
        _generate_files(binary, paths, create_ca)
    finally:
        os.umask(previous_umask)
    for key in (paths.ca_key, paths.key):
        key.chmod(0o600)


def _generate_files(binary: str, paths: CertPaths, create_ca: bool) -> None:
    """Write certificate material after checking CA rotation policy."""
    with tempfile.TemporaryDirectory() as scratch:
        request = Path(scratch) / "hub.csr"
        extensions = Path(scratch) / "hub.ext"
        extensions.write_text(
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\n"
            f"subjectAltName={_subject_alt_names()}\n",
            encoding="utf-8",
        )
        if create_ca:
            _run(
                binary, "req", "-x509", "-newkey", "rsa:2048", "-sha256", "-nodes",
                "-days", str(CA_DAYS), "-keyout", str(paths.ca_key),
                "-out", str(paths.ca_cert), "-subj", "/CN=Lumina Hub Local CA/O=Project Lumina",
                "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                "-addext", "keyUsage=critical,keyCertSign,cRLSign",
            )
        _run(
            binary, "req", "-newkey", "rsa:2048", "-sha256", "-nodes",
            "-keyout", str(paths.key), "-out", str(request), "-subj", "/CN=lumina.hub",
        )
        _run(
            binary, "x509", "-req", "-sha256", "-days", str(SERVER_DAYS),
            "-in", str(request), "-CA", str(paths.ca_cert), "-CAkey", str(paths.ca_key),
            "-set_serial", str(int(time.time())), "-extfile", str(extensions),
            "-out", str(paths.cert),
        )


def main() -> int:
    """Generate TLS material when needed, then report where it landed."""
    parser = argparse.ArgumentParser(description="Generate the hub CA and HTTPS certificate.")
    parser.add_argument("--force", action="store_true", help="rotate the CA and regenerate all TLS material")
    args = parser.parse_args()

    # The server resolves every path from its working directory; match it so
    # this script writes into the hub install root from any calling directory.
    os.chdir(HUB_ROOT)
    binary = _openssl()
    paths = cert_paths()
    if not args.force and _is_current(binary):
        sys.stdout.write(f"TLS material already valid: {paths.cert}\n")
    else:
        _generate(binary, rotate_ca=args.force)
        sys.stdout.write(f"CA:             {paths.ca_cert}\nGenerated cert: {paths.cert}\n")
    sys.stdout.write(f"Valid until: {_expiry(binary, paths.cert)}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
