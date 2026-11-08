"""Page-cache file streaming for the ``/files`` mount.

Starlette 1.10's ``FileResponse`` pays a default-executor wakeup per 64 KB
chunk (``anyio.open_file`` + ``await file.read`` inside its handlers), so a
classroom of concurrent video viewers becomes steady thread churn inside the
hub process. ``MmapFileResponse`` keeps the whole HTTP contract that
``FileResponse`` provides -- stat/ETag headers, single and multipart
byte-range, HEAD, disconnect cancellation -- and swaps the chunk source for a
memory map: reads become page-cache faults with no thread hop, and 1 MB
frames cut per-MB ``http.response.body`` writes 16-fold.

Mapping activates for files of at least ``_MAP_MIN_BYTES``; smaller files
(thumbnails, profile icons) are cheaper with one blocking read. Any mapping
failure (empty file, special filesystem, 32-bit address space) falls back to
the stock Starlette reader.
"""

import mmap
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

import anyio
from starlette.responses import FileResponse

_MAP_MIN_BYTES: int = 512 * 1024
# ponytail: per-request mmap setup only pays for itself on big files; small
# fetches stay a single blocking read. Revisit if small-file traffic ever
# shows up as the hot path.


class _MappedFile:
    """``anyio.AsyncFile``-shaped reader over one file's memory map."""

    def __init__(self, mapping: mmap.mmap) -> None:
        self._mapping = mapping
        self._position = 0

    async def seek(self, offset: int) -> int:
        """Set the next read offset and report it, mirroring :meth:`file.seek`."""
        self._position = offset
        return offset

    async def read(self, size: int) -> bytes:
        """Return up to ``size`` bytes from the map, ``b""`` once drained."""
        if size <= 0:
            return b""
        view = self._mapping[self._position:self._position + size]
        self._position += len(view)
        # Fresh bytes rather than a borrowed memoryview: a transfer cancelled
        # mid-body can strand a reference in the transport after the map
        # closes, and the copy costs little next to the read syscalls it
        # removes.
        return bytes(view)

    async def aclose(self) -> None:
        """No-op close; the owning context manager closes the map."""
        return None


class MmapFileResponse(FileResponse):
    """FileResponse whose body reads from the OS page cache without thread hops.

    Starlette's stat/ETag/range/HEAD machinery is inherited untouched; only
    the chunk source changes.
    """

    chunk_size: int = 1 << 20

    @asynccontextmanager
    async def _open_file(self) -> AsyncIterator[anyio.AsyncFile[bytes] | _MappedFile]:
        """Yield the chunk source: an mmap-backed reader, or the stock file."""
        try:
            handle = open(self.path, "rb")
        except OSError:
            # __call__ already stat'ed the file; surface the same OSError the
            # stock reader would raise if it vanished between stat and open.
            raise
        try:
            if os.fstat(handle.fileno()).st_size < _MAP_MIN_BYTES:
                raise ValueError("file is under the mapping floor")
            mapping = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
        except (ValueError, OSError):
            handle.close()
            async with super()._open_file() as stock_file:
                yield stock_file
            return
        try:
            yield _MappedFile(mapping)
        finally:
            # Close is synchronous, so it always runs even when a transfer is
            # cancelled mid-body (the stock path shields anyio's close).
            mapping.close()
            handle.close()
