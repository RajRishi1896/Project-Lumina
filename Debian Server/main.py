"""Lumina EduMesh Hub: Uvicorn launcher.

Starts the FastAPI application (defined in app.api) on 0.0.0.0:8000. When
``data/tls/`` holds a certificate, port 8000 speaks HTTPS and a second,
minimal plaintext listener on port 8080 answers only the operating system's
captive-portal probes: those probes are hard-coded to plain HTTP on port 80,
and this script redirects them from there (see hotspot_http.py). Port 8080
also serves ``/tls/hub-ca.crt`` so a client can pin the hub's CA on first
contact; that certificate is public material. Every other path on 8080 is
redirected to the HTTPS port, and no authenticated route is reachable there.
Without a certificate the hub stays plaintext on 8000 alone, which keeps
development and tests simple.
"""

import asyncio
import sys

import uvicorn

from app.api import app
from app.tls_config import cert_paths, is_configured

HOST = "0.0.0.0"
PORT = 8000
PROBE_PORT = 8080

# The hub's CA certificate, served in the clear so a client can pin it. Public
# material: it authenticates the hub and never signs anything on its own.
CA_ROUTE = "/tls/hub-ca.crt"

# Exact bodies the operating systems expect from a working captive portal.
PROBE_BODIES = {
    "/generate_204": (204, "", ""),
    "/connecttest.txt": (200, "Microsoft Connect Test", "text/plain"),
    "/ncsi.txt": (200, "Microsoft NCSI", "text/plain"),
    "/hotspot-detect.html": (
        200,
        "<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>",
        "text/html",
    ),
}


async def _probe_app(scope, receive, send):
    """Answer OS connectivity probes, serve the CA, redirect everything else."""
    if scope["type"] != "http":
        await _probe_app_default(scope, receive, send)
        return

    path = scope["path"]
    if path == CA_ROUTE:
        await _probe_app_ca(send)
        return
    match = PROBE_BODIES.get(path)
    if match is None:
        authority = dict(scope["headers"]).get(b"host", b"lumina.hub").decode()
        # The Host header carries this listener's port; drop it so the redirect
        # names the HTTPS port instead of "host:8080:8000".
        host = authority.rsplit(":", 1)[0] if ":" in authority else authority
        await _probe_app_redirect(f"https://{host}:{PORT}{path}", scope, receive, send)
        return
    status, body, content_type = match
    await _probe_app_response(status, body, content_type, send)


def _read_ca_certificate() -> str:
    """Read the CA PEM, or an empty string when TLS material is absent."""
    try:
        return cert_paths().ca_cert.read_text(encoding="ascii")
    except OSError:
        return ""


async def _probe_app_ca(send):
    """Serve the hub CA certificate so a client can pin it on first contact."""
    pem = await asyncio.to_thread(_read_ca_certificate)
    if not pem:
        await _probe_app_response(404, "Not Found", "text/plain", send)
        return
    await _probe_app_response(200, pem, "application/x-x509-ca-cert", send)


async def _probe_app_response(status, body, content_type, send):
    """Send one complete response."""
    payload = body.encode()
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [
            (b"content-type", content_type.encode()),
            (b"content-length", str(len(payload)).encode()),
            (b"cache-control", b"no-store"),
        ],
    })
    if payload:
        await send({"type": "http.response.body", "body": payload})


async def _probe_app_redirect(location, scope, receive, send):
    """Send a 302 pointing the caller at the HTTPS port."""
    await send({
        "type": "http.response.start",
        "status": 302,
        "headers": [
            (b"location", location.encode()),
            (b"content-length", b"0"),
        ],
    })
    await send({"type": "http.response.body", "body": b""})


async def _probe_app_default(scope, receive, send):
    """Complete non-HTTP scopes so Uvicorn's protocol handling stays quiet."""
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return


async def _serve_probe(config):
    """Run the probe listener, tolerating a busy port."""
    try:
        await uvicorn.Server(config).serve()
    except OSError as error:
        sys.stderr.write(f"Captive-portal probe listener disabled: {error}\n")


async def _serve(config, probe_config):
    """Serve HTTPS on the hub port and probes on the plaintext port."""
    await asyncio.gather(
        uvicorn.Server(config).serve(),
        _serve_probe(probe_config),
    )


def _base_config(port):
    """Return the shared Uvicorn configuration for both listeners."""
    return uvicorn.Config(
        app=app,
        host=HOST,
        port=port,
        reload=False,
        timeout_keep_alive=60,
        access_log=False,
        lifespan="off" if port == PROBE_PORT else "auto",
    )


def main() -> int:
    """Start the hub. CLI flags are ignored: systemd passes --no-banner."""
    if is_configured():
        key, cert = cert_paths().server_files()
        asyncio.run(_serve(
            _base_config(PORT).load(),
            ssl_keyfile=str(key),
            ssl_certfile=str(cert),
        ))
        return 0
    uvicorn.run(app, host=HOST, port=PORT, reload=False, timeout_keep_alive=60, access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())