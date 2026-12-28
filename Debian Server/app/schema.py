"""SQLite schema DDL, additive migrations, indexes, and default seeds."""

import logging
import sqlite3
import uuid
from app.database import gen_uid


def apply_schema(conn: sqlite3.Connection,
                 default_admin_hash: str | None = None) -> None:
    """Create tables, apply additive migrations, build indexes, and seed defaults.

    ``default_admin_hash`` is optional because the caller decides the first
    admin password after checking whether an admin already exists.
    """
    c = conn.cursor()
    c.execute(
        'CREATE TABLE IF NOT EXISTS scholars (id TEXT PRIMARY KEY, name TEXT, '
        'hashed_password TEXT, reset_required INTEGER DEFAULT 0, grade TEXT DEFAULT "", username TEXT UNIQUE)'
    )
    c.execute(
        'CREATE TABLE IF NOT EXISTS remote_devices (id TEXT PRIMARY KEY, '
        'name TEXT NOT NULL DEFAULT "", device_key TEXT NOT NULL, '
        'created_at DATETIME DEFAULT CURRENT_TIMESTAMP, '
        'revoked INTEGER NOT NULL DEFAULT 0)'
    )
    c.execute('''CREATE TABLE IF NOT EXISTS resources (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        subject TEXT NOT NULL DEFAULT 'General',
        grade TEXT DEFAULT 'General',
        language TEXT NOT NULL DEFAULT 'en',
        resource_type TEXT NOT NULL DEFAULT 'textbook',
        filename TEXT,
        original_name TEXT,
        source TEXT DEFAULT 'Unknown',
        license TEXT DEFAULT 'Internal Only',
        uploaded_by INTEGER,
        uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        status TEXT NOT NULL DEFAULT 'approved',
        description TEXT,
        chapter TEXT,
        year INTEGER,
        superseded_by TEXT REFERENCES resources(id),
        topic_id TEXT DEFAULT '',
        file_path TEXT,
        type TEXT,
        page_count INTEGER DEFAULT 0,
        duration_seconds INTEGER DEFAULT 0,
        file_size INTEGER DEFAULT 0,
        subject_id TEXT DEFAULT '',
        video_compression_done INTEGER DEFAULT 0,
        deleted_at TEXT
    )''')
    for table_sql in (
        'CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, hashed_password TEXT, name TEXT, department TEXT, scholar_id TEXT, reset_required INTEGER DEFAULT 0, role TEXT NOT NULL DEFAULT "teacher")',
        'CREATE TABLE IF NOT EXISTS weekly_study (scholar_id TEXT PRIMARY KEY, total_seconds INTEGER DEFAULT 0, streak_days INTEGER DEFAULT 0, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)',
        'CREATE TABLE IF NOT EXISTS scholar_downloads (scholar_id TEXT, resource_id TEXT, PRIMARY KEY(scholar_id, resource_id))',
        'CREATE TABLE IF NOT EXISTS activity_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, scholar_id TEXT NOT NULL, action TEXT NOT NULL, timestamp TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, FOREIGN KEY (scholar_id) REFERENCES scholars(id))',
        'CREATE TABLE IF NOT EXISTS study_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, scholar_id TEXT, start_time DATETIME, end_time DATETIME, duration_seconds INTEGER)',
        'CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, username TEXT, role TEXT, used INTEGER DEFAULT 0, expiry TEXT, last_accessed DATETIME, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)',
        'CREATE TABLE IF NOT EXISTS subject_minutes (scholar_id TEXT NOT NULL, subject_name TEXT NOT NULL, minutes INTEGER DEFAULT 0, seconds INTEGER DEFAULT 0, PRIMARY KEY (scholar_id, subject_name))',
        'CREATE TABLE IF NOT EXISTS refresh_tokens (token TEXT PRIMARY KEY, username TEXT, role TEXT, used INTEGER DEFAULT 0, expires_at TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)',
        'CREATE TABLE IF NOT EXISTS persistent_keys (token TEXT PRIMARY KEY, username TEXT, role TEXT, used INTEGER DEFAULT 0, expires_at TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)',
    ):
        c.execute(table_sql)
    c.execute('''CREATE TABLE IF NOT EXISTS courses (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        description TEXT DEFAULT '',
        subject TEXT DEFAULT '',
        grade TEXT DEFAULT 'General',
        language TEXT DEFAULT 'en',
        cover_image TEXT DEFAULT '',
        created_at TEXT DEFAULT (datetime('now')),
        updated_at TEXT DEFAULT (datetime('now')),
        published INTEGER DEFAULT 0,
        version INTEGER DEFAULT 1,
        teacher_username TEXT DEFAULT '',
        enrollment_count INTEGER DEFAULT 0,
        subject_id TEXT DEFAULT ''
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS course_resources (
        id TEXT PRIMARY KEY,
        course_id TEXT NOT NULL,
        topic_id TEXT DEFAULT '',
        resource_type TEXT NOT NULL DEFAULT 'textbook',
        title TEXT DEFAULT '',
        original_name TEXT DEFAULT '',
        filename TEXT DEFAULT '',
        file_size INTEGER DEFAULT 0,
        page_count INTEGER DEFAULT 0,
        duration_seconds INTEGER DEFAULT 0,
        position INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT DEFAULT '',
        video_compression_done INTEGER DEFAULT 0,
        FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS course_progress (
        student_id TEXT NOT NULL,
        course_id TEXT NOT NULL,
        current_position INTEGER DEFAULT 0,
        completed_count INTEGER DEFAULT 0,
        total_resources INTEGER DEFAULT 0,
        completed INTEGER DEFAULT 0,
        last_synced TEXT,
        enrolled_at TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (student_id, course_id),
        FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS quiz_attempts (
        id TEXT PRIMARY KEY,
        student_id TEXT NOT NULL,
        course_id TEXT,
        resource_id TEXT NOT NULL,
        attempt_number INTEGER NOT NULL DEFAULT 1,
        score REAL DEFAULT 0,
        passed INTEGER DEFAULT 0,
        answers_json TEXT DEFAULT '',
        started_at TEXT,
        submitted_at TEXT DEFAULT (datetime('now')),
        time_taken_seconds INTEGER DEFAULT 0,
        quiz_version INTEGER DEFAULT 1,
        threshold_at_submission REAL DEFAULT 0.0
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS similar_courses (
        course_id TEXT NOT NULL,
        similar_course_id TEXT NOT NULL,
        created_by TEXT DEFAULT '',
        created_at TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (course_id, similar_course_id),
        FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE,
        FOREIGN KEY (similar_course_id) REFERENCES courses(id) ON DELETE CASCADE
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS topics (
        id TEXT PRIMARY KEY,
        course_id TEXT NOT NULL,
        title TEXT NOT NULL,
        description TEXT DEFAULT '',
        position INTEGER NOT NULL DEFAULT 0,
        unlock_mode TEXT DEFAULT 'all',
        created_at TEXT DEFAULT (datetime('now')),
        FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS resource_topics (
        id TEXT PRIMARY KEY,
        subject TEXT NOT NULL,
        name TEXT NOT NULL,
        position INTEGER NOT NULL DEFAULT 0,
        UNIQUE(subject, name)
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS student_bookmarks (
        scholar_id TEXT NOT NULL,
        resource_id TEXT NOT NULL,
        title TEXT DEFAULT '',
        subject TEXT DEFAULT '',
        grade TEXT DEFAULT '',
        resource_type TEXT DEFAULT '',
        saved_at TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (scholar_id, resource_id)
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS quiz_best_scores (
        scholar_id TEXT NOT NULL,
        course_id TEXT NOT NULL,
        resource_id TEXT NOT NULL,
        best_score REAL DEFAULT 0,
        best_attempt_id TEXT DEFAULT '',
        updated_at TEXT DEFAULT (datetime('now')),
        PRIMARY KEY (scholar_id, course_id, resource_id)
    )''')
    c.execute(
        'CREATE TABLE IF NOT EXISTS subjects (id TEXT PRIMARY KEY, name TEXT, symbol TEXT, class_name TEXT, UNIQUE(name, class_name))'
    )
    c.execute('CREATE TABLE IF NOT EXISTS grades (id TEXT PRIMARY KEY, name TEXT UNIQUE)')
    c.execute('''CREATE TABLE IF NOT EXISTS zim_archives (
        id TEXT PRIMARY KEY,
        filename TEXT NOT NULL,
        title TEXT NOT NULL,
        article_count INTEGER DEFAULT 0,
        language TEXT DEFAULT 'en',
        uploaded_by INTEGER,
        uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        file_size INTEGER DEFAULT 0,
        zim_path TEXT DEFAULT ''
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS zim_articles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        archive_id TEXT REFERENCES zim_archives(id) ON DELETE CASCADE,
        article_id TEXT NOT NULL,
        title TEXT NOT NULL,
        path TEXT NOT NULL,
        namespace TEXT DEFAULT 'A',
        has_thumbnail INTEGER DEFAULT 0
    )''')
    c.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)')
    c.execute('''CREATE TABLE IF NOT EXISTS quiz_versions (
        course_id TEXT NOT NULL,
        resource_id TEXT NOT NULL,
        quiz_version INTEGER NOT NULL,
        definition_json TEXT NOT NULL,
        PRIMARY KEY (course_id, resource_id, quiz_version)
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS flashcard_decks (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        topic_id TEXT,
        created_by TEXT NOT NULL,
        published INTEGER DEFAULT 1,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS flashcards (
        id TEXT PRIMARY KEY,
        deck_id TEXT NOT NULL,
        front TEXT NOT NULL,
        back TEXT NOT NULL,
        position INTEGER DEFAULT 0
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS flashcard_submissions (
        id TEXT PRIMARY KEY,
        student_id TEXT NOT NULL,
        deck_id TEXT,
        client_submission_id TEXT,
        request_fingerprint TEXT,
        title TEXT NOT NULL,
        cards_json TEXT NOT NULL,
        status TEXT DEFAULT 'pending',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        reviewed_by TEXT,
        reviewed_at TEXT,
        reason TEXT
    )''')

    # Additive migrations for preserved hub DBs predating newer columns.
    for _ddl in (
        "ALTER TABLE subject_minutes ADD COLUMN seconds INTEGER DEFAULT 0",
        "ALTER TABLE courses ADD COLUMN version INTEGER DEFAULT 1",
        "ALTER TABLE topics ADD COLUMN unlock_mode TEXT DEFAULT 'all'",
        "ALTER TABLE course_resources ADD COLUMN updated_at TEXT DEFAULT ''",
        "ALTER TABLE resources ADD COLUMN video_compression_done INTEGER DEFAULT 0",
        "ALTER TABLE course_resources ADD COLUMN video_compression_done INTEGER DEFAULT 0",
    ):
        try:
            c.execute(_ddl)
        except Exception:
            pass
    submission_columns = {
        row[1] for row in c.execute("PRAGMA table_info(flashcard_submissions)")
    }
    for column in ("client_submission_id", "request_fingerprint"):
        if column not in submission_columns:
            c.execute(f"ALTER TABLE flashcard_submissions ADD COLUMN {column} TEXT")

    # Indexes run after all CREATE TABLE statements so fresh DBs never miss indexes.
    # ponytail: each index in its own try; single try skips all on first failure.
    for idx_sql in [
        "DROP INDEX IF EXISTS idx_scholars_name",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_scholars_username ON scholars(username)",
        "CREATE INDEX IF NOT EXISTS idx_scholars_name ON scholars(name)",
        "CREATE INDEX IF NOT EXISTS idx_sessions_token ON sessions(token)",
        "CREATE INDEX IF NOT EXISTS idx_resources_status ON resources(status)",
        "CREATE INDEX IF NOT EXISTS idx_resources_subject ON resources(subject)",
        "CREATE INDEX IF NOT EXISTS idx_resources_grade ON resources(grade)",
        "CREATE INDEX IF NOT EXISTS idx_resources_type ON resources(resource_type)",
        "CREATE INDEX IF NOT EXISTS idx_downloads_scholar ON scholar_downloads(scholar_id)",
        "CREATE INDEX IF NOT EXISTS idx_subject_minutes_scholar ON subject_minutes(scholar_id)",
        "CREATE INDEX IF NOT EXISTS idx_study_sessions_scholar ON study_sessions(scholar_id)",
        "CREATE INDEX IF NOT EXISTS idx_weekly_study_scholar ON weekly_study(scholar_id)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_subjects_id ON subjects(id)",
    ]:
        try:
            c.execute(idx_sql)
        except Exception:
            pass

    for idx_sql in (
        "CREATE INDEX IF NOT EXISTS idx_course_resources_course_id ON course_resources(course_id)",
        "CREATE INDEX IF NOT EXISTS idx_course_resources_type ON course_resources(resource_type)",
        "CREATE INDEX IF NOT EXISTS idx_course_progress_student ON course_progress(student_id)",
        "CREATE INDEX IF NOT EXISTS idx_quiz_attempts_student ON quiz_attempts(student_id)",
        "CREATE INDEX IF NOT EXISTS idx_similar_courses_similar ON similar_courses(similar_course_id)",
        "CREATE INDEX IF NOT EXISTS idx_resources_catalog ON resources(status, subject, grade, language, resource_type)",
        "CREATE INDEX IF NOT EXISTS idx_resources_subject_id ON resources(subject_id)",
        "CREATE INDEX IF NOT EXISTS idx_courses_subject_id ON courses(subject_id)",
        "CREATE INDEX IF NOT EXISTS idx_study_sessions_scholar_start ON study_sessions(scholar_id, start_time)",
        "CREATE INDEX IF NOT EXISTS idx_refresh_tokens_token_used ON refresh_tokens(token, used, expires_at)",
        "CREATE INDEX IF NOT EXISTS idx_persistent_keys_token_used ON persistent_keys(token, used, expires_at)",
        "CREATE INDEX IF NOT EXISTS idx_scholar_downloads_resource ON scholar_downloads(resource_id)",
        "CREATE INDEX IF NOT EXISTS idx_zim_articles_archive ON zim_articles(archive_id)",
        "CREATE INDEX IF NOT EXISTS idx_zim_articles_title ON zim_articles(title)",
        "CREATE INDEX IF NOT EXISTS idx_topics_course_id ON topics(course_id)",
        "CREATE INDEX IF NOT EXISTS idx_course_resources_topic ON course_resources(topic_id)",
        "CREATE INDEX IF NOT EXISTS idx_flashcards_deck ON flashcards(deck_id)",
        "CREATE INDEX IF NOT EXISTS idx_flashcard_submissions_status ON flashcard_submissions(status)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_flashcard_submissions_client_id ON flashcard_submissions(client_submission_id)",
    ):
        c.execute(idx_sql)

    c.execute(
        "INSERT OR IGNORE INTO subjects (id, name, symbol, class_name) VALUES (?, ?, ?, ?)",
        (gen_uid("SUBJ"), "General", "G", "All Classes"),
    )
    c.execute(
        "INSERT OR IGNORE INTO grades (id, name) VALUES (?, ?)",
        (gen_uid("GRD"), "General"),
    )
    c.execute('INSERT OR IGNORE INTO settings (key, value) VALUES ("log_retention", "30d")')
    c.execute('INSERT OR IGNORE INTO settings (key, value) VALUES ("video_compression", "0")')

    # Rebuild FTS5 trigram index if the table is missing or empty.
    def _rebuild_fts() -> None:
        c.execute("DROP TABLE IF EXISTS zim_articles_fts")
        c.execute(
            "CREATE VIRTUAL TABLE zim_articles_fts USING fts5("
            "title, content='zim_articles', content_rowid='id', tokenize='trigram')"
        )
        c.execute("INSERT INTO zim_articles_fts(rowid, title) SELECT id, title FROM zim_articles")
        c.execute("ANALYZE zim_articles_fts")

    try:
        fts_count = c.execute("SELECT COUNT(*) FROM zim_articles_fts").fetchone()[0]
        if fts_count == 0:
            _rebuild_fts()
            logging.info(f"FTS5 rebuilt on startup: {fts_count} → indexed")
    except sqlite3.OperationalError:
        try:
            article_count = c.execute("SELECT COUNT(*) FROM zim_articles").fetchone()[0]
            if article_count > 0:
                _rebuild_fts()
                logging.info(f"FTS5 created on startup: {article_count} articles indexed")
        except Exception as e:
            logging.warning(f"FTS5 startup rebuild failed: {e}")

    if default_admin_hash:
        try:
            admin_id = f"LUMINA_01-T{uuid.uuid4().hex}"
            c.execute(
                "INSERT INTO users (username, hashed_password, name, department, scholar_id, role) "
                "VALUES (?, ?, ?, ?, ?, 'admin')",
                ("admin", default_admin_hash, "Administrator", "System", admin_id),
            )
            logging.info("DEFAULT ADMIN ACCOUNT CREATED (Username: admin)")
        except sqlite3.IntegrityError:
            pass

    try:
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.OperationalError:
        pass
