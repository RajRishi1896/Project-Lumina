"""Authentication dependencies and password helpers for Lumina EduMesh Hub."""
from functools import lru_cache
import secrets
import threading
import bcrypt as bcrypt_lib
from fastapi import HTTPException, Request
from app.async_db import db_fetch_one, db_exec
from app.session_store import (
    _cache_get,
    _cache_put,
    _is_session_stale,
    generate_session_token as generate_session_token,
    invalidate_tokens_for_user as invalidate_tokens_for_user,
)

# bcrypt is deliberately slow, which is what makes a stolen hash expensive and
# also what makes a login flood cheap for the attacker: 253 hotspot clients at
# 10 attempts/min would ask a 2-core hub for more CPU than it has. Two slots
# keep auth throughput without letting parallel guesses own every core. Queue
# depth is bounded by the to_thread executor, so this degrades latency rather
# than memory. Raise only after measuring login latency on the target box.
_MAX_CONCURRENT_HASHES = 2
_hash_slots = threading.BoundedSemaphore(_MAX_CONCURRENT_HASHES)
# OWASP-recommended bcrypt work factor. Raise only after measuring login
# latency on the target hub; older lower-cost hashes upgrade on next login.
_BCRYPT_ROUNDS = 12


def hash_password(password: str) -> str:
    """Hash a plain-text password using bcrypt.

    Args:
        password: Plain-text password to hash.

    Returns:
        Bcrypt-hashed password as a string.
    """
    with _hash_slots:
        return bcrypt_lib.hashpw(
            password.encode(), bcrypt_lib.gensalt(rounds=_BCRYPT_ROUNDS)
        ).decode()


def verify_password(password: str, hashed: str) -> bool:
    """Verify a plain-text password against a bcrypt hash.

    Args:
        password: Plain-text password to verify.
        hashed: Bcrypt hash to compare against.

    Returns:
        True if the password matches the hash, False otherwise.
    """
    # bcrypt>=5 raises ValueError for candidates beyond the 72-byte bcrypt
    # limit instead of returning False; every stored hash was created by
    # hashpw(), which has always refused that length, so such a candidate
    # can never match: treat it as wrong-password, not a 500.
    try:
        with _hash_slots:
            return bcrypt_lib.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False


@lru_cache(maxsize=1)
def _dummy_password_hash() -> str:
    """Return a throwaway hash used to equalise unknown-account login timing."""
    return hash_password(secrets.token_urlsafe(16))


def _looks_like_bcrypt(value: object) -> bool:
    return isinstance(value, str) and value.startswith(("$2a$", "$2b$", "$2y$"))


def verify_password_or_dummy(password: str, hashed: str | None) -> bool:
    """Verify a password, spending bcrypt time even when no usable hash exists.

    Unknown usernames, disabled accounts, and accounts without a password must
    not be distinguishable from a wrong password by response timing.
    """
    if not _looks_like_bcrypt(hashed):
        verify_password(password, _dummy_password_hash())
        return False
    return verify_password(password, hashed)


def needs_rehash(hashed: str) -> bool:
    """Return True when a stored bcrypt hash is weaker than the current cost."""
    try:
        _, version, cost, _ = hashed.split("$", 3)
    except (AttributeError, ValueError):
        return True
    if version not in ("2a", "2b", "2y"):
        return True
    try:
        return int(cost) < _BCRYPT_ROUNDS
    except ValueError:
        return True


def validate_password_strength(password: str) -> tuple[bool, str]:
    """Check a password against minimum strength requirements.

    Requires at least 8 characters, one uppercase letter, one lowercase
    letter, and one digit.

    Args:
        password: Plain-text password to validate.

    Returns:
        Tuple of (is_valid, error_message). Error message is empty when valid.
    """
    if len(password) < 8:
        return False, "Password must be at least 8 characters"  # i18n: user-facing validation message
    if len(password.encode("utf-8")) > 72:
        return False, "Password must be 72 bytes or fewer"  # i18n: user-facing validation message
    if not any(c.isupper() for c in password):
        return False, "Password must contain an uppercase letter"  # i18n: user-facing validation message
    if not any(c.islower() for c in password):
        return False, "Password must contain a lowercase letter"  # i18n: user-facing validation message
    if not any(c.isdigit() for c in password):
        return False, "Password must contain a digit"  # i18n: user-facing validation message
    return True, ""


async def _extract_user(request: Request) -> dict:
    """Extract and validate the session token from the incoming request.

    Checks the ``lumina_session`` cookie first, then the ``Authorization``
    header. Returns a dict with ``username``, ``role``, and
    ``reset_required`` on success. Results are cached in-memory for 60 seconds.

    Raises:
        HTTPException: 401 if no valid session token is found.
    """
    if hasattr(request.state, "_user"):
        return request.state._user

    auth = request.headers.get("Authorization")
    cookie = request.cookies.get("lumina_session")
    if not cookie and (not auth or not auth.startswith("Bearer ")):
        _log_auth_failure("no_token", request)
        raise HTTPException(status_code=401, detail="Unauthorized: Session required.")  # i18n: user-facing auth error
    token = cookie or (auth.removeprefix("Bearer ") if auth else "")

    cached = _cache_get(token)
    if cached:
        request.state._user = cached
        return cached

    row = await db_fetch_one(
        "SELECT s.username, s.role, s.last_accessed, s.expiry, "
        "CASE WHEN s.role = 'student' THEN COALESCE(sc.reset_required, 0) "
        "ELSE COALESCE(u.reset_required, 0) END AS reset_required "
        "FROM sessions s "
        "LEFT JOIN scholars sc ON s.role = 'student' AND sc.id = s.username "
        "LEFT JOIN users u ON s.role != 'student' AND u.username = s.username "
        "WHERE s.token = ? AND s.role IN ('admin', 'teacher', 'student') "
        "AND s.used = 0 AND julianday(s.expiry) > julianday('now')",
        (token,)
    )
    if row:
        if _is_session_stale(row["last_accessed"]):
            try:
                await db_exec("UPDATE sessions SET last_accessed = datetime('now') WHERE token = ?", (token,))
            except Exception:
                import logging as _log
                _log.warning("Failed to update last_accessed for token")
        result = {
            "username": row["username"],
            "role": row["role"],
            "reset_required": bool(row["reset_required"]),
        }
        _cache_put(token, result, row["expiry"])
        request.state._user = result
        return result

    _log_auth_failure("invalid_token", request)
    raise HTTPException(status_code=401, detail="Unauthorized: Invalid session.")  # i18n: user-facing auth error


def _log_auth_failure(reason: str, request: Request):
    """Log authentication failure without blocking the request."""
    import logging as _log
    ip = ""
    if hasattr(request, "client") and request.client:
        ip = request.client.host
    _log.warning(f"AUTH_FAIL reason={reason} ip={ip} path={request.url.path}")


def _reject_reset_pending(user: dict) -> None:
    """Block normal API use until an administrator-issued reset is completed."""
    if user.get("reset_required"):
        raise HTTPException(status_code=403, detail="Password change required before continuing.")  # i18n: user-facing auth error


async def verify_teacher(request: Request) -> str:
    """Require teacher or admin role for the current session."""
    user = await _extract_user(request)
    if user["role"] not in ("teacher", "admin"):
        import logging as _log
        ip = ""
        if hasattr(request, "client") and request.client:
            ip = request.client.host
        _log.warning(f"PERM_DENIED user={user['username']} role={user['role']} need=teacher ip={ip} path={request.url.path}")
        raise HTTPException(status_code=403, detail="Teacher privilege required.")  # i18n: user-facing auth error
    _reject_reset_pending(user)
    return user["username"]


async def verify_teacher_allow_reset(request: Request) -> str:
    """Require teacher/admin access while the account must change its password."""
    user = await _extract_user(request)
    if user["role"] not in ("teacher", "admin"):
        raise HTTPException(status_code=403, detail="Teacher privilege required.")  # i18n: user-facing auth error
    return user["username"]


async def verify_admin(request: Request) -> str:
    """Require admin role for the current session."""
    user = await _extract_user(request)
    if user["role"] != "admin":
        import logging as _log
        ip = ""
        if hasattr(request, "client") and request.client:
            ip = request.client.host
        _log.warning(f"PERM_DENIED user={user['username']} role={user['role']} need=admin ip={ip} path={request.url.path}")
        raise HTTPException(status_code=403, detail="Admin privilege required.")  # i18n: user-facing auth error
    _reject_reset_pending(user)
    return user["username"]


async def verify_user(request: Request) -> str:
    """Require any authenticated role (admin, teacher, or student).

    Args:
        request: The incoming HTTP request.

    Returns:
        Username of the authenticated user.
    """
    user = await _extract_user(request)
    _reject_reset_pending(user)
    return user["username"]


async def can_manage_resource(actor_username: str, owner_username: str | None) -> bool:
    """Return True if the actor owns the resource or has admin role.

    Used by teacher-owned content routes (resources, quizzes) to enforce
    per-teacher ownership with an admin override.

    Args:
        actor_username: The authenticated user's username.
        owner_username: The ``uploaded_by`` value stored on the resource.

    Returns:
        True when the actor owns the resource or is an admin.
    """
    if owner_username and owner_username == actor_username:
        return True
    user = await db_fetch_one("SELECT role FROM users WHERE username = ?", (actor_username,))
    return bool(user and user["role"] == "admin")


async def _require_student(request: Request) -> dict:
    """Require a student session whose scholar row still exists."""
    user = await _extract_user(request)
    if user["role"] != "student":
        raise HTTPException(status_code=401, detail="Not authenticated")  # i18n: user-facing auth error

    if not hasattr(request.state, "_scholar_exists"):
        exists = await db_fetch_one("SELECT id FROM scholars WHERE id = ?", (user["username"],))
        if not exists:
            raise HTTPException(status_code=401, detail="Account no longer exists.")  # i18n: user-facing auth error
        request.state._scholar_exists = True
    return user


async def verify_student(request: Request) -> str:
    """Validate a student session and block it while a password reset is pending."""
    user = await _require_student(request)
    _reject_reset_pending(user)
    return user["username"]


async def verify_student_allow_reset(request: Request) -> str:
    """Validate a student session for the password-change endpoint itself."""
    user = await _require_student(request)
    return user["username"]
