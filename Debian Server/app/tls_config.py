"""Locate the hub's TLS material and report whether HTTPS is configured.

Paths are resolved relative to the working directory, matching every other
on-disk location in the server (see ``DB_PATH`` in :mod:`app.database`): the
systemd unit sets the hub install root as the working directory.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

TLS_DIR = Path("data") / "tls"


def tls_dir() -> Path:
    """Resolve the directory holding this hub's TLS material."""
    return TLS_DIR


@dataclass(frozen=True)
class CertPaths:
    """The four files that make up the hub's HTTPS identity."""

    key: Path
    cert: Path
    ca_key: Path
    ca_cert: Path

    def server_files(self) -> tuple[Path, Path]:
        """Return the key and certificate pair Uvicorn needs."""
        return self.key, self.cert

    def all_exist(self) -> bool:
        """Whether every certificate file is present on disk."""
        return all(path.is_file() for path in (self.key, self.cert, self.ca_key, self.ca_cert))


def cert_paths() -> CertPaths:
    """Resolve the CA and server certificate paths for this hub."""
    return CertPaths(
        key=TLS_DIR / "hub.key",
        cert=TLS_DIR / "hub.crt",
        ca_key=TLS_DIR / "hub-ca.key",
        ca_cert=TLS_DIR / "hub-ca.crt",
    )


def is_configured() -> bool:
    """Whether the hub can serve HTTPS without generating anything first."""
    return cert_paths().key.is_file() and cert_paths().cert.is_file()


def secure_cookie_default() -> bool:
    """Whether session cookies should carry the ``Secure`` flag by default."""
    return is_configured()