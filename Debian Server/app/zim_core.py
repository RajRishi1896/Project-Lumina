"""Pure ZIM content, MIME, URL rewriting, and search query helpers."""

import mimetypes
import os
import re
from html import unescape
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit
from app.async_db import db_fetch, db_fetch_one
from app.models import ZimArticleResponse, ZimSearchResponse

# Retained archive/index rows must not bypass the resource recycle bin.
_DELETED_ARCHIVES = (
    "(SELECT z.id FROM zim_archives z JOIN resources r ON r.filename = z.filename "
    "WHERE r.resource_type = 'kiwix' AND r.status = 'deleted')"
)

_MIME_OVERRIDES = {
    ".js": "application/javascript",
    ".xml": "application/xml",
    ".ogg": "video/ogg",
    ".wav": "audio/wav",
    ".ico": "image/x-icon",
    ".csv": "text/csv",
}

# ponytail: FTS5 trigram tokenizer requires queries >= 3 chars.
# Shorter queries return empty results (no useful trigrams).
_MIN_SEARCH_LEN = 3

# First-character deny-list for /zim/articles: a title starting with one of
# these ASCII punctuation chars (or a space) is junk ('! (CONFIG.SYS…').
# The inverted allow-list ([0-9A-Za-z] OR unicode>127) was needed because an
# ASCII-only allow-list hides every non-Latin script (Devanagari, Tamil,
# Kannada, Telugu, CJK, accented Latin); the deny-list needs no script
# knowledge and additionally hides whitespace-only titles. GLOB bracket
# order matters: ']' first and '-' last are literals, no backslash escapes.
# The apostrophe is SQL-doubled (''): this pattern is embedded verbatim in
# the query text, never passed as a bind parameter.
_JUNK_FIRST_CHAR_GLOB = '[]!"#$%&\'\'()*+,./:;<=>?@\\[^_`{|}~ -]*'


def _get_mime(path: str) -> str:
    """Return the MIME type for a file extension, defaulting to octet-stream."""
    ext = os.path.splitext(path)[1].lower()
    return _MIME_OVERRIDES.get(ext) or mimetypes.guess_type("x" + ext)[0] or "application/octet-stream"


def _fts_quote(query: str) -> str:
    """Wrap query in double quotes for FTS5 trigram literal matching.

    The trigram tokenizer interprets certain characters (+, *, -, etc.) as
    FTS5 query operators. Wrapping in double quotes forces literal matching.
    """
    return '"' + query.replace('"', '""') + '"'


def _rewrite_html_asset_paths(html: str, archive_id: str, article_path: str = "") -> str:
    """Resolve article-relative assets without corrupting HTML or CSS syntax."""
    def _make_zim_url(asset_path: str) -> str:
        """Convert an article-relative path to a /zim/asset query URL."""
        parts = urlsplit(unescape(asset_path.strip()))
        if parts.scheme or parts.netloc or not parts.path:
            return asset_path
        path = unquote(urljoin("/" + article_path, parts.path)).lstrip("/")
        query = urlencode({"archive_id": archive_id, "path": path}, quote_via=quote)
        fragment = "#" + parts.fragment if parts.fragment else ""
        return f"/zim/asset?{query}{fragment}"

    def _replace_attr(match):
        """Rewrite src/href/poster/data-src attribute values."""
        attr = match.group(1)
        q = match.group(2)
        url = match.group(3)
        return f"{attr}{q}{_make_zim_url(url)}{q}"

    html = re.sub(
        r'((?:src|href|poster|data-src)\s*=\s*)(["\'])(.*?)\2',
        _replace_attr,
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )

    def _replace_srcset(match):
        """Rewrite non-data URLs inside a srcset attribute."""
        attr = match.group(1)
        q = match.group(2)
        value = match.group(3)
        if "data:" in value:
            return match.group(0)
        rewritten = re.sub(
            r"(^|,\s*)([^,\s]+)",
            lambda m: m.group(1) + _make_zim_url(m.group(2)),
            value,
        )
        return f"{attr}{q}{rewritten}{q}"

    html = re.sub(
        r'(srcset\s*=\s*)(["\'])(.*?)\2',
        _replace_srcset,
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )

    def _replace_css_url(match):
        """Rewrite url(...) references inside inline CSS."""
        prefix = match.group(1)
        q = match.group(2)
        url = match.group(3).strip()
        return f"{prefix}{q}{_make_zim_url(url)}{q}{match.group(4)}"

    html = re.sub(
        r"""(url\(\s*)(["']?)([^"')]+)\2(\s*\))""",
        _replace_css_url,
        html,
        flags=re.IGNORECASE,
    )
    return html


def read_zim_entry(archive, path: str) -> tuple[bytes | None, str | None]:
    """Read an entry from a libzim Archive, following redirects and returning (bytes, mime)."""
    if not archive.has_entry_by_path(path):
        return None, None
    entry = archive.get_entry_by_path(path)
    if entry.is_redirect:
        entry = entry.get_redirect_entry()
    item = entry.get_item()
    # python-libzim exposes payload bytes via .content in >=1.0 and .data in older releases.
    data = item.content if hasattr(item, "content") else (item.data if hasattr(item, "data") else b"")
    if isinstance(data, memoryview):
        data = bytes(data)
    return data, _get_mime(path)


async def find_zim_article(article_id: str, archive_id: str):
    """Look up a non-recycled article row by article_id and optional archive_id."""
    query = (
        "SELECT article_id, archive_id, title, path FROM zim_articles "
        f"WHERE article_id = ? AND archive_id NOT IN {_DELETED_ARCHIVES}"
    )
    params = [article_id]
    if archive_id:
        query += " AND archive_id = ?"
        params.append(archive_id)
    return await db_fetch_one(query, tuple(params))


async def query_zim_search(
    query: str, archive_id: str, offset: int, limit: int, *, has_fts: bool
) -> ZimSearchResponse:
    """Execute a ranked title search against FTS5 trigram index or LIKE fallback."""
    if has_fts:
        where_fts = f"zim_articles_fts MATCH ? AND za.archive_id NOT IN {_DELETED_ARCHIVES}"
        base_params: list = [_fts_quote(query)]
        if archive_id:
            where_fts += " AND za.archive_id = ?"
            base_params.append(archive_id)
        count_row = await db_fetch_one(
            f"SELECT COUNT(*) as cnt FROM zim_articles za "
            f"JOIN zim_articles_fts fts ON za.id = fts.rowid WHERE {where_fts}",
            tuple(base_params),
        )
        total = count_row["cnt"] if count_row else 0
        rows = await db_fetch(
            f"SELECT za.article_id, za.title, za.archive_id, za.has_thumbnail "
            f"FROM zim_articles za JOIN zim_articles_fts fts ON za.id = fts.rowid "
            f"WHERE {where_fts} "
            f"ORDER BY (TRIM(za.title) = TRIM(?)) DESC, fts.rank, LENGTH(za.title), za.title "
            f"LIMIT ? OFFSET ?",
            (*base_params, query, limit, offset),
        )
    else:
        where = f"WHERE za.title LIKE ? AND za.archive_id NOT IN {_DELETED_ARCHIVES}"
        base_params = [f"%{query}%"]
        if archive_id:
            where += " AND archive_id = ?"
            base_params.append(archive_id)
        count_row = await db_fetch_one(
            f"SELECT COUNT(*) as cnt FROM zim_articles za {where}", tuple(base_params)
        )
        total = count_row["cnt"] if count_row else 0
        rows = await db_fetch(
            f"SELECT za.article_id, za.title, za.archive_id, za.has_thumbnail "
            f"FROM zim_articles za {where} "
            f"ORDER BY LENGTH(za.title), za.title LIMIT ? OFFSET ?",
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
        articles=articles, total=total, offset=offset, has_more=(offset + len(articles)) < total
    )
