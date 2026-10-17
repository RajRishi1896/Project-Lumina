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

import os
import re
import time
import asyncio
import logging
import mimetypes
from html import unescape
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from app.models import ZimArchiveResponse, ZimArticleResponse, ZimPageResponse, ZimSearchResponse
from app.async_db import db_fetch, db_fetch_one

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

# Retained archive/index rows must not bypass the resource recycle bin.
_DELETED_ARCHIVES = (
    "(SELECT z.id FROM zim_archives z JOIN resources r ON r.filename = z.filename "
    "WHERE r.resource_type = 'kiwix' AND r.status = 'deleted')"
)


def invalidate_zim_cache(archive_id: str) -> None:
    """Remove all cached entries for a ZIM archive."""
    _archive_cache.pop(archive_id, None)
    # "_all" is the COUNT cache key for unfiltered listings (empty archive_id):
    # deleting one archive changes every cross-archive total too.
    _article_count_cache.pop("_all", None)
    _article_count_ts.pop("_all", None)
    _article_count_cache.pop(archive_id, None)
    _article_count_ts.pop(archive_id, None)


_MIME_OVERRIDES = {
    '.js': 'application/javascript',
    '.xml': 'application/xml',
    '.ogg': 'video/ogg',
    '.wav': 'audio/wav',
    '.ico': 'image/x-icon',
    '.csv': 'text/csv',
}


def _get_mime(path: str) -> str:
    """Return the MIME type for a file extension, defaulting to octet-stream."""
    ext = os.path.splitext(path)[1].lower()
    return _MIME_OVERRIDES.get(ext) or mimetypes.guess_type('x' + ext)[0] or 'application/octet-stream'


def _rewrite_html_asset_paths(html: str, archive_id: str, article_path: str = '') -> str:
    """Resolve article-relative assets without corrupting HTML or CSS syntax."""
    def _make_zim_url(asset_path: str) -> str:
        parts = urlsplit(unescape(asset_path.strip()))
        if parts.scheme or parts.netloc or not parts.path:
            return asset_path
        path = unquote(urljoin('/' + article_path, parts.path)).lstrip('/')
        query = urlencode({'archive_id': archive_id, 'path': path}, quote_via=quote)
        fragment = '#' + parts.fragment if parts.fragment else ''
        return f'/zim/asset?{query}{fragment}'

    def _replace_attr(match):
        attr = match.group(1)
        quote = match.group(2)
        url = match.group(3)
        return f'{attr}{quote}{_make_zim_url(url)}{quote}'

    html = re.sub(r'((?:src|href|poster|data-src)\s*=\s*)(["\'])(.*?)\2',
                  _replace_attr, html, flags=re.IGNORECASE | re.DOTALL)

    def _replace_srcset(match):
        attr = match.group(1)
        quote = match.group(2)
        value = match.group(3)
        if 'data:' in value:
            return match.group(0)
        rewritten = re.sub(r'(^|,\s*)([^,\s]+)',
                           lambda m: m.group(1) + _make_zim_url(m.group(2)), value)
        return f'{attr}{quote}{rewritten}{quote}'

    html = re.sub(r'(srcset\s*=\s*)(["\'])(.*?)\2', _replace_srcset, html,
                  flags=re.IGNORECASE | re.DOTALL)

    def _replace_css_url(match):
        prefix = match.group(1)
        quote = match.group(2)
        url = match.group(3).strip()
        return f'{prefix}{quote}{_make_zim_url(url)}{quote}{match.group(4)}'

    html = re.sub(r"""(url\(\s*)(["']?)([^"')]+)\2(\s*\))""", _replace_css_url,
                  html, flags=re.IGNORECASE)
    return html


def _get_archive(archive_id: str, zim_path: str):
    """Get a cached libzim.Archive or open a new one."""
    cached = _archive_cache.get(archive_id)
    if cached is not None:
        return cached
    import libzim
    archive = libzim.Archive(zim_path)
    _archive_cache[archive_id] = archive
    return archive


# ── Search ranking ───────────────────────────────────────────────────

# ponytail: FTS5 trigram tokenizer requires queries >= 3 chars.
# Shorter queries return empty results (no useful trigrams).
_MIN_SEARCH_LEN = 3

# ponytail: ranking = exact title match first, then FTS bm25 relevance.
# ORDER BY adds LENGTH(title), title for deterministic pagination.


def _fts_quote(query: str) -> str:
    """Wrap query in double quotes for FTS5 trigram literal matching.

    The trigram tokenizer interprets certain characters (+, *, -, etc.) as
    FTS5 query operators. Wrapping in double quotes forces literal matching.
    """
    return '"' + query.replace('"', '""') + '"'


# ponytail: cached after first success only; a False result keeps probing
# so a later-completed FTS build is still picked up.
_fts_available: bool | None = None


async def _check_fts() -> bool:
    """Check if zim_articles_fts table exists AND has data.

    The table may exist but be empty if the FTS5 build was interrupted
    (e.g. ANALYZE hung before the commit). In that case, callers should
    fall back to LIKE-based search. Runs via the async helper so the
    COUNT query stays off the event loop. A successful check is cached
    module-level and never re-probed.
    """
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


# ── Endpoints ────────────────────────────────────────────────────────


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


# First-character deny-list for /zim/articles: a title starting with one of
# these ASCII punctuation chars (or a space) is junk ('! (CONFIG.SYS…').
# The inverted allow-list ([0-9A-Za-z] OR unicode>127) was needed because an
# ASCII-only allow-list hides every non-Latin script (Devanagari, Tamil,
# Kannada, Telugu, CJK, accented Latin); the deny-list needs no script
# knowledge and additionally hides whitespace-only titles. GLOB bracket
# order matters: ']' first and '-' last are literals, no backslash escapes.
# The apostrophe is SQL-doubled (''): this pattern is embedded verbatim in
# the query text below, never passed as a bind parameter.
_JUNK_FIRST_CHAR_GLOB = '[]!"#$%&\'\'()*+,./:;<=>?@\\[^_`{|}~ -]*'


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
    """Browse available articles in stable alphabetical order with pagination.

    Args:
        archive_id: Restrict to a single archive; empty means all archives.
        offset: Pagination offset.
        limit: Maximum number of articles (1-500).

    Returns:
        A ZimSearchResponse with articles and the total count.
    """
    # Filter junk titles ('!', '!!', '! (CONFIG.SYS…') so the Wiki tab
    # starts at real articles. Applied to the COUNT too or totals lie.
    # Deny-list on the first character: ASCII punctuation/space-led titles
    # are junk; digits, letters, and every non-Latin script stay visible.
    where = ("WHERE za.namespace = 'A' AND SUBSTR(TRIM(za.title), 1, 1) "
             f"NOT GLOB '{_JUNK_FIRST_CHAR_GLOB}' AND za.archive_id NOT IN {_DELETED_ARCHIVES}")
    params: list = []
    if archive_id:
        where += " AND za.archive_id = ?"
        params.append(archive_id)

    cache_key = archive_id or "_all"
    now = time.time()
    cached_ts = _article_count_ts.get(cache_key, 0)
    if cache_key in _article_count_cache and (now - cached_ts) < _COUNT_CACHE_TTL:
        total = _article_count_cache[cache_key]
    else:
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
    """Run a ranked title search against local ZIM articles only.

    Args:
        query: Search term (short queries return empty results).
        archive_id: Restrict to a single archive, or empty for all.
        offset: Pagination offset.
        limit: Maximum results.

    Returns:
        A ZimSearchResponse with local articles, total, offset, and has_more.
    """
    query = " ".join(query.split())
    if len(query) < _MIN_SEARCH_LEN:
        return ZimSearchResponse(articles=[], total=0, offset=offset, has_more=False)

    has_fts = await _check_fts()
    fts_query = _fts_quote(query)

    if has_fts:
        where_fts = f"zim_articles_fts MATCH ? AND za.archive_id NOT IN {_DELETED_ARCHIVES}"
        base_params: list = [fts_query]
        if archive_id:
            where_fts += " AND za.archive_id = ?"
            base_params.append(archive_id)

        count_row = await db_fetch_one(
            f"SELECT COUNT(*) as cnt FROM zim_articles za "
            f"JOIN zim_articles_fts fts ON za.id = fts.rowid "
            f"WHERE {where_fts}",
            tuple(base_params),
        )
        total = count_row["cnt"] if count_row else 0

        rows = await db_fetch(
            f"SELECT za.article_id, za.title, za.archive_id, za.has_thumbnail "
            f"FROM zim_articles za "
            f"JOIN zim_articles_fts fts ON za.id = fts.rowid "
            f"WHERE {where_fts} "
            f"ORDER BY (TRIM(za.title) = TRIM(?)) DESC, fts.rank, LENGTH(za.title), za.title "
            f"LIMIT ? OFFSET ?",
            (*base_params, query, limit, offset),
        )
    else:
        pattern = f"%{query}%"
        where = f"WHERE za.title LIKE ? AND za.archive_id NOT IN {_DELETED_ARCHIVES}"
        base_params = [pattern]
        if archive_id:
            where += " AND za.archive_id = ?"
            base_params.append(archive_id)

        count_row = await db_fetch_one(
            f"SELECT COUNT(*) as cnt FROM zim_articles za {where}",
            tuple(base_params),
        )
        total = count_row["cnt"] if count_row else 0

        rows = await db_fetch(
            f"SELECT za.article_id, za.title, za.archive_id, za.has_thumbnail "
            f"FROM zim_articles za {where} "
            f"ORDER BY LENGTH(za.title), za.title "
            f"LIMIT ? OFFSET ?",
            (*base_params, limit, offset),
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
    """Search available local ZIM articles by title.

    Args:
        query: Search term (short queries return empty results).
        archive_id: Restrict to a single archive.
        offset: Pagination offset.
        limit: Maximum results per page.

    Returns:
        A ZimSearchResponse of matching local articles.
    """
    return await _search_local(query, archive_id, offset, limit)


async def _find_article(article_id: str, archive_id: str):
    query = ("SELECT article_id, archive_id, title, path FROM zim_articles "
             f"WHERE article_id = ? AND archive_id NOT IN {_DELETED_ARCHIVES}")
    params = [article_id]
    if archive_id:
        query += " AND archive_id = ?"
        params.append(archive_id)
    return await db_fetch_one(query, tuple(params))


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
    """Read available article HTML directly from the ZIM binary.

    Looks up the article path in the DB, opens the ZIM archive,
    reads the HTML content, and rewrites asset paths to root-relative
    /zim/asset URLs (the client's WebView resolves them against its
    baseUrl in loadHtmlString).

    Args:
        article_id: The article ID to retrieve.
        archive_id: Optional archive scoping. Article IDs are path hashes,
            so two archives indexing the same paths collide; pass
            archive_id for an exact match. Omitted lookups fall back to
            article_id-only for legacy clients.
    """
    article = await _find_article(article_id, archive_id)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found")

    archive_id = article["archive_id"] or ""
    title = article["title"] or ""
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
        """Read the article HTML from the ZIM binary in a worker thread, following redirects."""
        try:
            archive = _get_archive(archive_id, zim_path)
            if not archive.has_entry_by_path(article_path):
                return None
            entry = archive.get_entry_by_path(article_path)
            if entry.is_redirect:
                entry = entry.get_redirect_entry()
            item = entry.get_item()
            data = item.content if hasattr(item, 'content') else (item.data if hasattr(item, 'data') else b'')
            if isinstance(data, memoryview):
                data = bytes(data)
            return data.decode('utf-8', errors='replace')
        except Exception as e:
            logging.error(f"ZIM article read error: {e}")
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
        """Read the asset bytes from the ZIM binary in a worker thread."""
        try:
            archive = _get_archive(archive_id, zim_path)
            if not archive.has_entry_by_path(path):
                return None, None
            entry = archive.get_entry_by_path(path)
            if entry.is_redirect:
                entry = entry.get_redirect_entry()
            item = entry.get_item()
            data = item.content if hasattr(item, 'content') else (item.data if hasattr(item, 'data') else b'')
            if isinstance(data, memoryview):
                data = bytes(data)
            return data, _get_mime(path)
        except Exception as e:
            logging.error(f"ZIM asset fetch error: {e}")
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
    """Serve an available article's cached thumbnail image.

    Prefers the archive-scoped filename ({archive_id}_{article_id}.png)
    so thumbnails cannot cross-contaminate between archives sharing
    article IDs; falls back to the legacy {article_id}.png name.

    Args:
        article_id: The article ID.
        archive_id: Optional archive scoping for the filename.

    Raises:
        HTTPException: 404 if the thumbnail is not on disk.
    """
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
