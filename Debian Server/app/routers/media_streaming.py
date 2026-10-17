"""Range-capable public media streaming route."""
import asyncio
import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse

from app.database import UPLOAD_DIR
from app.quiz_payloads import is_private_resource_file_path

router = APIRouter()


@router.get("/api/stream/{filename:path}",
            summary="Stream a file",
            description="Streams files with HTTP Range support for partial content (206); quiz definitions and recycled resources are unavailable through raw file routes.",
            tags=["Resources"],
            responses={404: {"description": "File not found"}, 416: {"description": "Range not satisfiable"}})
async def stream_file(filename: str, request: Request):
    """Stream a file with HTTP Range support."""
    if ".." in filename or filename.startswith("/"):
        raise HTTPException(status_code=400, detail="Invalid filename")  # i18n: user-facing error message
    if await is_private_resource_file_path(filename):
        raise HTTPException(status_code=404, detail="File not found.")
    file_path = os.path.normpath(os.path.join(UPLOAD_DIR, filename))
    if not file_path.startswith(os.path.normpath(UPLOAD_DIR)):
        raise HTTPException(status_code=400, detail="Invalid filename")  # i18n: user-facing error message
    if not await asyncio.to_thread(os.path.exists, file_path):
        raise HTTPException(status_code=404, detail="File not found")  # i18n: user-facing error message
    file_size = await asyncio.to_thread(os.path.getsize, file_path)
    range_header = request.headers.get("range")
    if range_header:
        try:
            range_val = range_header.replace("bytes=", "")
            if range_val.startswith("-"):
                suffix = int(range_val[1:])
                start = max(0, file_size - suffix)
                end = file_size - 1
            else:
                start_str, _, end_str = range_val.partition("-")
                start = int(start_str) if start_str else 0
                end = int(end_str) if end_str else file_size - 1
        except ValueError:
            raise HTTPException(status_code=400, detail="Malformed Range header")  # i18n: user-facing error message
        if start >= file_size:
            raise HTTPException(status_code=416, detail="Range not satisfiable")  # i18n: user-facing error message
        end = min(end, file_size - 1)
        if end < start:
            raise HTTPException(status_code=416, detail="Range not satisfiable")  # i18n: user-facing error message
        content_length = end - start + 1

        async def _stream_chunk():
            """Yield the requested range in chunks and close the file handle."""
            file_handle = await asyncio.to_thread(open, file_path, "rb")
            try:
                await asyncio.to_thread(file_handle.seek, start)
                remaining = content_length
                while remaining > 0:
                    chunk = await asyncio.to_thread(file_handle.read, min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk
            finally:
                await asyncio.to_thread(file_handle.close)

        return StreamingResponse(
            _stream_chunk(),
            status_code=206,
            media_type="application/octet-stream",
            headers={
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Content-Length": str(content_length),
                "Accept-Ranges": "bytes",
            }
        )
    return FileResponse(file_path, headers={"Accept-Ranges": "bytes"})
