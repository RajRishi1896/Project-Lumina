"""ZIM article router: fully lazy ZIM content serving.

All articles and assets are served on-demand from the .zim binary.
No HTML extraction to disk. The database stores article metadata
(title, path) for search; content is always read from the ZIM file.

Endpoints:
    /archives       : list all ZIM archives
    /articles       : paginated article browsing
    /search         : ranked title search with pagination
    /page           : article HTML with rewritten asset paths
    /asset          : on-demand asset (image/CSS/JS) from ZIM binary
    /thumbnail      : thumbnail image from disk cache
"""

import asyncio
import logging
import os
import re
import time
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from app.async_db import db_fetch, db_fetch_one
from app.models import ZimArchiveResponse, ZimArticleResponse, ZimPageResponse, ZimSearchResponse
from app.zim_core import (
    _DELETED_ARCHIVES as _DELETED_ARCHIVES,
    _JUNK_FIRST_CHAR_GLOB as _JUNK_FIRST_CHAR_GLOB,
    _MIME_OVERRIDES as _MIME_OVERRIDES,
    _MIN_SEARCH_LEN as _MIN_SEARCH_LEN,
    _fts_quote as _fts_quote,
    _get_mime as _get_mime,
    _rewrite_html_asset_paths as _rewrite_html_asset_paths,
    find_zim_article as _find_article,
    query_zim_search,
    read_zim_entry as read_zim_entry,
)

router = APIRouter()
logger = logging.getLogger("lumina.zim")

ZIM_THUMBS_DIR = os.path.join(os.path.dirname(__file__), "zim_pages", "thumbs")
os.makedirs(ZIM_THUMBS_DIR, exist_ok=True)

# ponytail: archive_id -> libzim.Archive cache. Archive objects are lightweight
# (header-only open, ~0s even for 124GB). Keeps fd open for repeated lookups.
_archive_cache: dict[str, object] = {}

# ponytail: cached article counts. COUNT(*) on 19M rows takes ~1s;
# this avoids it on every browse request. Refreshed every 60s.
_article_count_cache: dict[str, int] = {}
_article_count_ts: dict[str, float] = {}
_COUNT_CACHE_TTL = 60
_COUNT_CACHE_MAX_ENTRIES = 64

# ponytail: cached after first success only; a False result keeps probing
# so a later-completed FTS build is still picked up.
_fts_available: bool | None = None


def invalidate_zim_cache(archive_id: str) -> None:
    """Remove all cached entries for a ZIM archive."""
    _archive_cache.pop(archive_id, None)
    # "_all" is the COUNT cache key for unfiltered listings (empty archive_id):
    # deleting one archive changes every cross-archive total too.
    _article_count_cache.pop("_all", None)
    _article_count_ts.pop("_all", None)
    _article_count_cache.pop(archive_id, None)
    _article_count_ts.pop(archive_id, None)


def _get_archive(archive_id: str, zim_path: str):
    """Get a cached libzim.Archive or open a new one."""
    cached = _archive_cache.get(archive_id)
    if cached is not None:
        return cached
    import libzim

    archive = libzim.Archive(zim_path)
    _archive_cache[archive_id] = archive
    return archive


async def _check_fts() -> bool:
    """Check whether zim_articles_fts exists and contains indexed rows."""
    global _fts_available
    if _fts_available is True:
        return True
    try:
        row = await db_fetch_one("SELECT COUNT(*) AS cnt FROM zim_articles_fts")
        result = row is not None and row["cnt"] > 0
    except Exception:
        return False
    if result:
        _fts_available = True
    return result


async def _get_article_count(archive_id: str, where: str, params: list) -> int:
    """Return the cached or freshly queried article count for an archive filter."""
    cache_key = archive_id or "_all"
    now = time.time()
    cached_ts = _article_count_ts.get(cache_key, 0)
    if cache_key in _article_count_cache and (now - cached_ts) < _COUNT_CACHE_TTL:
        return _article_count_cache[cache_key]
    count_row = await db_fetch_one(
        f"SELECT COUNT(*) as cnt FROM zim_articles za {where}", tuple(params)
    )
    total = count_row["cnt"] if count_row else 0
    if cache_key not in _article_count_cache and len(_article_count_cache) >= _COUNT_CACHE_MAX_ENTRIES:
        oldest = next(iter(_article_count_cache))
        _article_count_cache.pop(oldest)
        _article_count_ts.pop(oldest, None)
    _article_count_cache[cache_key] = total
    _article_count_ts[cache_key] = now
    return total


@router.get(
    "/archives",
    summary="List available ZIM archives",
    description="Lists uploaded archives excluding recycled resources.",
    tags=["ZIM"],
    response_model=list[ZimArchiveResponse],
)
async def list_zim_archives() -> list[ZimArchiveResponse]:
    """List available ZIM archives, newest first."""
    rows = await db_fetch(
        "SELECT id, filename, title, article_count, language, uploaded_at, file_size "
        f"FROM zim_archives WHERE id NOT IN {_DELETED_ARCHIVES} ORDER BY uploaded_at DESC"
    )
    return [
        ZimArchiveResponse(
            id=r["id"], filename=r["filename"], title=r["title"],
            article_count=r["article_count"], language=r["language"],
            uploaded_at=r["uploaded_at"], file_size=r["file_size"],
        )
        for r in rows
    ]


@router.get(
    "/articles",
    summary="Browse ZIM articles with pagination",
    description="Returns articles in stable alphabetical order. "
                "Recycled resources are excluded. Use offset to paginate or archive_id to scope results.",
    tags=["ZIM"],
    response_model=ZimSearchResponse,
)
async def list_zim_articles(
    archive_id: str = Query(default="", max_length=64, description="Filter by archive ID"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
) -> ZimSearchResponse:
    """Browse available articles in stable alphabetical order with pagination."""
    where = (
        "WHERE za.namespace = 'A' AND SUBSTR(TRIM(za.title), 1, 1) "
        f"NOT GLOB '{_JUNK_FIRST_CHAR_GLOB}' AND za.archive_id NOT IN {_DELETED_ARCHIVES}"
    )
    params: list = []
    if archive_id:
        where += " AND za.archive_id = ?"
        params.append(archive_id)

    total = await _get_article_count(archive_id, where, params)
    rows = await db_fetch(
        f"SELECT za.article_id, za.title, za.archive_id, za.has_thumbnail "
        f"FROM zim_articles za {where} "
        f"ORDER BY za.title LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    articles = [
        ZimArticleResponse(
            article_id=r["article_id"], title=r["title"],
            archive_id=r["archive_id"] or "",
            has_thumbnail=bool(r["has_thumbnail"]),
        )
        for r in rows
    ]
    return ZimSearchResponse(
        articles=articles,
        total=total,
        offset=offset,
        has_more=(offset + len(articles)) < total,
    )


async def _search_local(
    query: str,
    archive_id: str = "",
    offset: int = 0,
    limit: int = 50,
) -> ZimSearchResponse:
    """Run a ranked title search against local ZIM articles only."""
    query = " ".join(query.split())
    if len(query) < _MIN_SEARCH_LEN:
        return ZimSearchResponse(articles=[], total=0, offset=offset, has_more=False)
    return await query_zim_search(query, archive_id, offset, limit, has_fts=await _check_fts())


@router.get(
    "/search",
    summary="Search ZIM articles by title with relevance ranking",
    description="Server-side ranked search using FTS5 trigram index. "
                "Results ordered by: exact title match first, then FTS "
                "relevance, then title length. "
                "Recycled resources are excluded. Queries < 3 chars return empty.",
    tags=["ZIM"],
    response_model=ZimSearchResponse,
)
async def search_zim(
    query: str = Query(..., min_length=1, description="Search term"),
    archive_id: str = Query(default="", description="Filter by archive ID"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
) -> ZimSearchResponse:
    """Search available local ZIM articles by title."""
    return await _search_local(query, archive_id, offset, limit)


@router.get(
    "/page",
    summary="Get a ZIM article's HTML content",
    description="Reads an available article; recycled resources return 404.",
    tags=["ZIM"],
    response_model=ZimPageResponse,
    responses={200: {"description": "Article HTML"}, 404: {"description": "Article not found"}},
)
async def get_zim_page(
    article_id: str = Query(..., description="The article ID to retrieve"),
    archive_id: str = Query(default="", description="The ZIM archive ID; scopes the lookup when two archives share article paths"),
):
    """Read available article HTML directly from the ZIM binary."""
    article = await _find_article(article_id, archive_id)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")

    archive_id = article["archive_id"] or ""
    article_path = article["path"] or ""
    if not article_path:
        raise HTTPException(status_code=404, detail="Article path missing from index")

    archive_row = await db_fetch_one(
        "SELECT zim_path FROM zim_archives WHERE id = ?", (archive_id,)
    )
    if not archive_row or not archive_row["zim_path"]:
        raise HTTPException(status_code=404, detail="Archive not found")

    zim_path = archive_row["zim_path"]
    if not await asyncio.to_thread(os.path.isfile, zim_path):
        raise HTTPException(status_code=500, detail="ZIM file missing from disk")

    def _read_article():
        try:
            data, _ = read_zim_entry(_get_archive(archive_id, zim_path), article_path)
            return data.decode("utf-8", errors="replace") if data is not None else None
        except Exception as e:
            logger.error(f"ZIM article read error: {e}")
            return None

    html_content = await asyncio.to_thread(_read_article)
    if html_content is None:
        raise HTTPException(status_code=404, detail="Article not found in ZIM archive")

    html_content = await asyncio.to_thread(
        _rewrite_html_asset_paths, html_content, archive_id, article_path
    )
    return JSONResponse(content={"id": article_id, "html": html_content})


@router.get(
    "/asset",
    summary="Fetch an asset from a ZIM archive on-demand",
    description="Reads a non-HTML asset directly from the .zim binary. "
                "Returns raw bytes; recycled resources return 404.",
    tags=["ZIM"],
    responses={200: {"description": "Asset bytes"}, 404: {"description": "Asset not found"}},
)
async def get_zim_asset(
    archive_id: str = Query(..., description="The ZIM archive ID"),
    path: str = Query(..., description="The asset path within the ZIM"),
):
    """Fetch an asset from an available ZIM archive."""
    archive_row = await db_fetch_one(
        f"SELECT zim_path FROM zim_archives WHERE id = ? AND id NOT IN {_DELETED_ARCHIVES}", (archive_id,)
    )
    if not archive_row or not archive_row["zim_path"]:
        raise HTTPException(status_code=404, detail="Archive not found")

    zim_path = archive_row["zim_path"]
    if not await asyncio.to_thread(os.path.isfile, zim_path):
        raise HTTPException(status_code=500, detail="ZIM file missing from disk")

    def _read_asset():
        try:
            return read_zim_entry(_get_archive(archive_id, zim_path), path)
        except Exception as e:
            logger.error(f"ZIM asset fetch error: {e}")
            return None, None

    data, mime = await asyncio.to_thread(_read_asset)
    if data is None:
        raise HTTPException(status_code=404, detail="Asset not found in ZIM archive")
    return Response(content=data, media_type=mime, headers={"Cache-Control": "public, max-age=86400"})


@router.get(
    "/thumbnail",
    summary="Serve an article's thumbnail image",
    description="Serves cached thumbnails for available articles; recycled resources return 404.",
    tags=["ZIM"],
    responses={404: {"description": "Thumbnail not found"}},
)
async def get_zim_thumbnail(
    article_id: str = Query(..., description="The article ID"),
    archive_id: str = Query(default="", description="The ZIM archive ID; scopes the thumbnail filename"),
):
    """Serve an available article's cached thumbnail image."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", article_id) or (
        archive_id and not re.fullmatch(r"[A-Za-z0-9_-]+", archive_id)
    ):
        raise HTTPException(status_code=404, detail="Thumbnail not found")
    article = await _find_article(article_id, archive_id)
    if not article:
        raise HTTPException(status_code=404, detail="Thumbnail not found")
    archive_id = article["archive_id"] or ""
    candidates = []
    if archive_id:
        candidates.append(os.path.join(ZIM_THUMBS_DIR, f"{archive_id}_{article_id}.png"))
    candidates.append(os.path.join(ZIM_THUMBS_DIR, f"{article_id}.png"))
    for thumb_path in candidates:
        if await asyncio.to_thread(os.path.isfile, thumb_path):
            return FileResponse(thumb_path, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})
    raise HTTPException(status_code=404, detail="Thumbnail not found")
