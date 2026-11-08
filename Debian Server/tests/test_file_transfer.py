"""Byte-level pins for ``MmapFileResponse``, the /files body source.

The live-hub flows round-trip uploads through the mount end to end, but the
small fixtures there cannot catch boundary mistakes. These tests pin the
mmap-backed subclass directly: chunk-boundary correctness, byte-range slices
including exact chunk multiples, HEAD, multipart ranges, and the fallback
paths (small file floor, empty file).
"""

import asyncio

from app.file_transfer import MmapFileResponse, _MAP_MIN_BYTES

_CHUNK = 16


class _Sixteen(MmapFileResponse):
    chunk_size = _CHUNK


def _collect(response: MmapFileResponse, scope: dict) -> list[dict]:
    """Drive ``response`` with fake ASGI plumbing and return its send log."""
    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    async def receive() -> dict:
        return {"type": "http.disconnect"}

    asyncio.run(response(scope, receive, send))
    return sent


def _scope(method: str = "GET", range_header: bytes | None = None) -> dict:
    headers: list[tuple[bytes, bytes]] = []
    if range_header is not None:
        headers.append((b"range", range_header))
    return {
        "type": "http",
        "method": method,
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "headers": headers,
    }


def _headers(sent: list[dict]) -> dict[str, str]:
    return {key.decode().lower(): value.decode() for key, value in sent[0]["headers"]}


def _body(sent: list[dict]) -> bytes:
    return b"".join(m["body"] for m in sent if m["type"] == "http.response.body")


def test_full_body_crosses_chunk_boundaries(tmp_path, monkeypatch) -> None:
    """Exact chunk multiples still terminate cleanly and preserve every byte."""
    monkeypatch.setattr("app.file_transfer._MAP_MIN_BYTES", _CHUNK)
    data = bytes(range(256)) * 10
    path = tmp_path / "lesson.bin"
    path.write_bytes(data)
    sent = _collect(_Sixteen(path), _scope())
    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 200
    assert _headers(sent)["content-length"] == str(len(data))
    assert _body(sent) == data
    assert sent[-1]["more_body"] is False


def test_single_range_slices_and_exact_multiple(tmp_path, monkeypatch) -> None:
    """Range windows mid-chunk and at exact chunk multiples return exact bytes."""
    monkeypatch.setattr("app.file_transfer._MAP_MIN_BYTES", _CHUNK)
    data = bytes(range(48))
    path = tmp_path / "history.bin"
    path.write_bytes(data)
    for span, expected in ((b"bytes=10-30", data[10:31]), (b"bytes=16-47", data[16:48])):
        sent = _collect(_Sixteen(path), _scope(range_header=span))
        assert sent[0]["status"] == 206
        start, end = int(span.split(b"=")[1].split(b"-")[0]), int(span.split(b"-")[-1])
        assert _headers(sent)["content-range"] == f"bytes {start}-{end}/{len(data)}"
        assert _headers(sent)["content-length"] == str(len(expected))
        assert _body(sent) == expected


def test_head_reports_length_without_body(tmp_path, monkeypatch) -> None:
    """HEAD answers full headers and an empty final frame."""
    monkeypatch.setattr("app.file_transfer._MAP_MIN_BYTES", _CHUNK)
    data = b"router firmware notes guide every class"
    path = tmp_path / "notes.bin"
    path.write_bytes(data)
    sent = _collect(_Sixteen(path), _scope(method="HEAD"))
    assert sent[0]["status"] == 200
    assert _headers(sent)["content-length"] == str(len(data))
    assert _body(sent) == b""


def test_multipart_ranges_preserve_part_bytes(tmp_path, monkeypatch) -> None:
    """Two disjoint ranges embed both payloads behind their own markers."""
    monkeypatch.setattr("app.file_transfer._MAP_MIN_BYTES", _CHUNK)
    data = bytes(range(20))
    path = tmp_path / "science.bin"
    path.write_bytes(data)
    sent = _collect(_Sixteen(path), _scope(range_header=b"bytes=0-3,10-13"))
    headers = _headers(sent)
    assert sent[0]["status"] == 206
    assert headers["content-type"].startswith("multipart/byteranges; boundary=")
    boundary = headers["content-type"].split("boundary=")[1].encode("latin-1")
    joined = b"--" + boundary + b"".join(
        m["body"] for m in sent if m["type"] == "http.response.body"
    )
    parts = [
        block.split(b"\r\n\r\n", 1)[1].removesuffix(b"\r\n")
        for block in joined.split(b"--" + boundary)
        if b"\r\n\r\n" in block
    ]
    assert [p for p in parts if p] == [data[0:4], data[10:14]]
    assert int(headers["content-length"]) == len(_body(sent))


def test_small_files_take_the_stock_read_path(tmp_path) -> None:
    """Files under ``_MAP_MIN_BYTES`` stream correct bytes with no mapping."""
    data = b"odyssey-class-unit-four"
    path = tmp_path / "small.bin"
    path.write_bytes(data)
    assert len(data) < _MAP_MIN_BYTES
    sent = _collect(_Sixteen(path), _scope())
    assert sent[0]["status"] == 200
    assert _body(sent) == data


def test_empty_file_serves_zero_length(tmp_path) -> None:
    """A 0-byte upload maps to an empty 200 instead of a mapping error."""
    path = tmp_path / "empty.bin"
    path.write_bytes(b"")
    sent = _collect(_Sixteen(path), _scope())
    assert sent[0]["status"] == 200
    assert _headers(sent)["content-length"] == "0"
    assert _body(sent) == b""
