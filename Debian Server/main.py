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
import socket

import uvicorn
from starlette.datastructures import URL
from starlette.responses import RedirectResponse, Response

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
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    if scope["type"] != "http":
        return

    path = scope["path"]
    if path == CA_ROUTE:
        await _probe_app_ca(scope, receive, send)
        return
    match = PROBE_BODIES.get(path)
    if match is None:
        authority = dict(scope["headers"]).get(b"host", b"lumina.hub")
        host = URL(f"http://{authority.decode('latin-1')}").hostname or "lumina.hub"
        if ":" in host:
            host = f"[{host}]"
        raw_path = scope.get("raw_path", path.encode("utf-8"))
        query = scope.get("query_string", b"")
        location = (
            f"https://{host}:{PORT}".encode("ascii") + raw_path
            + (b"?" + query if query else b"")
        ).decode("latin-1")
        await RedirectResponse(location, status_code=302)(scope, receive, send)
        return
    status, body, content_type = match
    await Response(
        body.encode(),
        status_code=status,
        headers={
            "cache-control": "no-store",
            **({"content-type": content_type} if content_type else {}),
        },
    )(scope, receive, send)


def _read_ca_certificate() -> str:
    """Read the CA PEM, or an empty string when TLS material is absent."""
    try:
        return cert_paths().ca_cert.read_text(encoding="ascii")
    except OSError:
        return ""


async def _probe_app_ca(scope, receive, send):
    """Serve the hub CA certificate so a client can pin it on first contact."""
    pem = await asyncio.to_thread(_read_ca_certificate)
    if not pem:
        response = Response(
            "Not Found",
            status_code=404,
            media_type="text/plain",
            headers={"cache-control": "no-store"},
        )
    else:
        response = Response(
            pem,
            media_type="application/x-x509-ca-cert",
            headers={"cache-control": "no-store"},
        )
    await response(scope, receive, send)


async def _serve(
    config,
    probe_config,
    listeners: tuple[socket.socket, socket.socket] | None = None,
):
    """Serve HTTPS on the hub port and probes on the plaintext port."""
    hub_server = uvicorn.Server(config)
    probe_server = uvicorn.Server(probe_config)
    servers = (hub_server, probe_server)
    sockets = listeners or (None, None)
    tasks = (
        asyncio.create_task(hub_server.serve(
            sockets=[sockets[0]] if sockets[0] is not None else None,
        )),
        asyncio.create_task(probe_server.serve(
            sockets=[sockets[1]] if sockets[1] is not None else None,
        )),
    )

    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        # Stop both listeners if either exits, then let each Uvicorn server
        # close connections and run the app lifespan shutdown.
        for server in servers:
            server.should_exit = True
        results = await asyncio.gather(*tasks, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result


def _base_config(
    port,
    *,
    server_app=app,
    lifespan="auto",
    ssl_keyfile=None,
    ssl_certfile=None,
):
    """Return the shared Uvicorn configuration for both listeners."""
    return uvicorn.Config(
        app=server_app,
        host=HOST,
        port=port,
        reload=False,
        timeout_keep_alive=60,
        access_log=False,
        lifespan=lifespan,
        ssl_keyfile=ssl_keyfile,
        ssl_certfile=ssl_certfile,
    )


def main(
    listeners: tuple[socket.socket, socket.socket] | None = None,
) -> int:
    """Start the hub. A pre-bound HTTPS/probe pair supports isolated tests."""
    if is_configured():
        key, cert = cert_paths().server_files()
        hub_config = _base_config(
            PORT,
            ssl_keyfile=str(key),
            ssl_certfile=str(cert),
        )
        probe_config = _base_config(
            PROBE_PORT,
            server_app=_probe_app,
            lifespan="off",
        )
        asyncio.run(_serve(hub_config, probe_config, listeners))
        return 0
    uvicorn.run(app, host=HOST, port=PORT, reload=False, timeout_keep_alive=60, access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
