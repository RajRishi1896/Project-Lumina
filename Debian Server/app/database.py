"""Database initialization and constants for Lumina EduMesh Hub."""

import logging
import os
import secrets
import sqlite3
import uuid

UPLOAD_DIR = "uploads"
DB_PATH = "data/hub.db"
PROFILE_ICONS_DIR = "profile_icons"
THUMBNAILS_DIR = "thumbnails"
BOOTSTRAP_PASSWORD_FILE = os.path.join("data", "admin_bootstrap_password.txt")

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(PROFILE_ICONS_DIR, exist_ok=True)
os.makedirs(THUMBNAILS_DIR, exist_ok=True)


def gen_uid(prefix: str) -> str:
    """Generate a UID like GRD-a1b2c3d4 or SUBJ-e5f6g7h8."""
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def resolve_subject_id(conn: sqlite3.Connection, subject: str, grade: str | int) -> str:
    """Resolve class-specific names without guessing between duplicate subjects."""
    rows = conn.execute("SELECT id, class_name FROM subjects WHERE name = ?", (subject,)).fetchall()
    if len(rows) <= 1:
        return rows[0][0] if rows else ""
    matches = [row for row in rows if row[1] == str(grade)]
    if not matches:
        grade_name = str(grade)
        if grade_name.isdigit():
            grade_name = f"Grade {grade_name}" if int(grade_name) else "General"
        elif grade_name.startswith("Grade ") and grade_name[6:].isdigit():
            grade_name = grade_name[6:]
        matches = [row for row in rows if row[1] == grade_name]
    if not matches:
        matches = [row for row in rows if row[1] in (None, "", "All Classes")]
    if len(matches) != 1:
        raise ValueError("Subject is ambiguous for the selected grade.")
    return matches[0][0]


def gen_composite_uid(conn, grade: int, subject: str, prefix: str) -> str:
    """Generate a composite UID like CRS-GRD-xxxx-SUBJ-xxxx-8hex.

    Args:
        conn: SQLite connection.
        grade: Numeric grade (0=General, 9-12).
        subject: Subject name string.
        prefix: Item prefix (CRS or RES).
    """
    grade_uid = "GRD-00000000"
    grade_name = str(grade)
    if grade_name.isdigit():
        grade_name = f"Grade {grade_name}" if int(grade_name) else "General"
    row = conn.execute("SELECT id FROM grades WHERE name = ?", (grade_name,)).fetchone()
    if not row and str(grade).isdigit():
        row = conn.execute("SELECT id FROM grades WHERE name = ?", (str(grade),)).fetchone()
    if row:
        grade_uid = row[0]
    subject_uid = "SUBJ-00000000"
    subject_uid = resolve_subject_id(conn, subject or "General", grade) or subject_uid
    return f"{prefix}-{grade_uid}-{subject_uid}-{uuid.uuid4().hex[:8]}"


def _generate_bootstrap_password() -> str:
    """Return a random first-login password that satisfies the strength policy."""
    return "Aa1" + secrets.token_urlsafe(21)


def _first_admin_password() -> str:
    """Choose the first admin password: env override, saved value, or random.

    Tests and automated installs set ``LUMINA_ADMIN_PASSWORD``. Otherwise a
    random password is generated and written to
    ``data/admin_bootstrap_password.txt`` with mode 0600 so setup can print it.
    """
    override = os.environ.get("LUMINA_ADMIN_PASSWORD")
    if override:
        return override
    try:
        with open(BOOTSTRAP_PASSWORD_FILE, encoding="utf-8") as handle:
            saved = handle.read().strip()
        if saved:
            return saved
    except OSError:
        pass

    password = _generate_bootstrap_password()
    os.makedirs(os.path.dirname(BOOTSTRAP_PASSWORD_FILE), exist_ok=True)
    try:
        descriptor = os.open(
            BOOTSTRAP_PASSWORD_FILE,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
    except FileExistsError:
        with open(BOOTSTRAP_PASSWORD_FILE, encoding="utf-8") as handle:
            return handle.read().strip()
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(password + "\n")
    return password


def init_db() -> None:
    """Initialise the SQLite database schema and seed default data.

    Creates current tables idempotently, applies additive migrations needed by
    preserved hub data, runs hot-path indexes, and seeds default grades,
    subjects, and the first-run admin account. The first admin password comes
    from the environment, the saved bootstrap file, or a random value stored
    root-only by :func:`_first_admin_password`.
    """
    from app.dependencies import hash_password
    from app.schema import apply_schema

    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA cache_size=-8000")
        conn.execute("PRAGMA synchronous=NORMAL")
        apply_schema(conn)
        admin_exists = conn.execute(
            "SELECT 1 FROM users WHERE username = 'admin'"
        ).fetchone()
        if admin_exists is None:
            password = _first_admin_password()
            admin_id = f"LUMINA_01-T{uuid.uuid4().hex}"
            conn.execute(
                "INSERT INTO users (username, hashed_password, name, department, "
                "scholar_id, role) VALUES (?, ?, ?, ?, ?, 'admin')",
                ("admin", hash_password(password), "Administrator", "System", admin_id),
            )
            logging.getLogger("lumina.database").info(
                "First admin account created; password stored at %s",
                BOOTSTRAP_PASSWORD_FILE,
            )
        conn.commit()
    finally:
        conn.close()
