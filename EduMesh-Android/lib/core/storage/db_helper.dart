import 'dart:convert';
import 'package:path/path.dart' show join;
import 'package:sqflite/sqflite.dart';
import '../models/zim_article_model.dart';

/// Local SQLite storage isolated by active profile.
///
/// Each authenticated profile gets its own database file. This prevents
/// bookmarks, downloads, queues, analytics, quiz caches, and flashcard state
/// from crossing users on shared devices without requiring every query to
/// carry a profile_id predicate.
class DBHelper {
  static final DBHelper instance = DBHelper._init();
  static Map<String, Database> _databases = {};
  static String _activeProfileId = 'anonymous';
  // Standalone quiz downloads store local_path='quiz_cache' and require a
  // matching quiz_cache row; file-backed course quizzes store a real path and
  // remain visible without a standalone cache entry.
  static const _downloadedQuizHasPayload =
      '''(COALESCE(downloads.type, '') != 'quiz' OR COALESCE(downloads.local_path, '') != 'quiz_cache' OR EXISTS (
      SELECT 1 FROM quiz_cache WHERE quiz_cache.cache_key =
      downloads.resource_id || '_' || downloads.resource_id))''';

  DBHelper._init();
  factory DBHelper() => instance;

  /// Stable non-path traversal profile component used for profile-owned files.
  String get activeProfileStorageKey => _safeName(_activeProfileId);

  /// Switch the active local database. A stable sanitized profile identifier
  /// is used as part of the filename so multiple users can coexist safely.
  Future<void> switchProfile(String? profileId) async {
    final normalized = (profileId ?? '').trim();
    final next = normalized.isEmpty ? 'anonymous' : normalized;
    if (_activeProfileId == next) return;
    // Close old database handle so the new profile opens a fresh DB file.
    final oldDb = _databases[_activeProfileId];
    if (oldDb != null) {
      await oldDb.close();
      _databases.remove(_activeProfileId);
    }
    _activeProfileId = next;
    try {
      await database;
    } catch (_) {
      // In tests without sqflite_ffi initialized, DB open fails —
      // the profile ID is still set correctly for secure-storage scoping.
    }
  }

  /// Closes all cached database handles. Intended for app teardown/tests.
  Future<void> closeAll() async {
    final values = _databases.values.toList();
    _databases = {};
    for (final db in values) {
      try {
        await db.close();
      } catch (_) {}
    }
  }

  Future<Database> get database async {
    final profileId = _activeProfileId;
    final existing = _databases[profileId];
    if (existing != null && existing.isOpen) return existing;
    final db = await _initDB('lumina_${_safeName(profileId)}.db');
    // Opening is asynchronous; the handle stays owned by the profile that
    // requested it even if another profile becomes active while it opens.
    _databases[profileId] = db;
    return db;
  }

  static String _safeName(String raw) {
    final value = raw.replaceAll(RegExp(r'[^A-Za-z0-9_-]'), '_');
    return value.isEmpty
        ? 'anonymous'
        : value.substring(0, value.length.clamp(1, 80));
  }

  Future<Database> _initDB(String filePath) async {
    final dbPath = await getDatabasesPath();
    final path = join(dbPath, filePath);
    final db = await openDatabase(path,
        version: 20, onCreate: _createDB, onUpgrade: _upgradeDB);
    try {
      await db.execute(
          'CREATE INDEX IF NOT EXISTS idx_activity_subject ON activity(subject)');
    } catch (_) {}
    try {
      final cutoff = DateTime.now()
          .subtract(const Duration(days: 90))
          .toIso8601String()
          .substring(0, 10);
      await db.delete('activity', where: 'date < ?', whereArgs: [cutoff]);
    } catch (_) {}
    return db;
  }

  Future<void> _upgradeDB(Database db, int oldVersion, int newVersion) async {
    if (oldVersion < 20 && newVersion >= 20) await _upgradeToVersion20(db);
  }

  Future<void> _upgradeToVersion20(Database db) async {
    final zimColumns =
        await db.rawQuery('PRAGMA table_info(zim_articles_local)');
    if (zimColumns.isEmpty) {
      throw StateError('The local ZIM article table is missing.');
    }
    final columnsByName = {
      for (final column in zimColumns) column['name'] as String: column,
    };
    final primaryKey = zimColumns
        .where((column) => (column['pk'] as int) > 0)
        .toList()
      ..sort((a, b) => (a['pk'] as int).compareTo(b['pk'] as int));
    final hasCurrentIdentity = primaryKey.length == 2 &&
        primaryKey[0]['name'] == 'archive_id' &&
        primaryKey[1]['name'] == 'article_id' &&
        columnsByName['archive_id']?['notnull'] == 1 &&
        columnsByName['article_id']?['notnull'] == 1;
    if (!hasCurrentIdentity) {
      await db.execute('''
        CREATE TABLE zim_articles_local_v20 (
          article_id TEXT NOT NULL,
          title TEXT NOT NULL,
          archive_id TEXT NOT NULL,
          path TEXT DEFAULT '',
          namespace TEXT DEFAULT 'A',
          has_thumbnail INTEGER DEFAULT 0,
          is_downloaded INTEGER DEFAULT 0,
          PRIMARY KEY (archive_id, article_id)
        )
      ''');
      await db.execute('''
        INSERT INTO zim_articles_local_v20
          (article_id, title, archive_id, path, namespace,
           has_thumbnail, is_downloaded)
        SELECT article_id, title, COALESCE(archive_id, ''), path, namespace,
               has_thumbnail, is_downloaded
        FROM zim_articles_local
      ''');
      await db.execute('DROP TABLE zim_articles_local');
      await db.execute(
          'ALTER TABLE zim_articles_local_v20 RENAME TO zim_articles_local');
    }

    final submissionColumns =
        await db.rawQuery('PRAGMA table_info(flashcard_submissions_local)');
    if (submissionColumns.isEmpty) {
      throw StateError('The local flashcard submission table is missing.');
    }
    final submissionColumnNames =
        submissionColumns.map((column) => column['name']).toSet();
    if (!submissionColumnNames.contains('payload_json')) {
      await db.execute('''
        ALTER TABLE flashcard_submissions_local
        ADD COLUMN payload_json TEXT NOT NULL DEFAULT ''
      ''');
    }
    if (!submissionColumnNames.contains('server_id')) {
      await db.execute('''
        ALTER TABLE flashcard_submissions_local
        ADD COLUMN server_id TEXT DEFAULT ''
      ''');
    }

    final articleRows = await db.query(
      'zim_articles_local',
      columns: ['article_id', 'archive_id'],
      where: "archive_id != ''",
    );
    final resourceIds = <String, String>{};
    final ambiguousLegacyIds = <String>{};
    for (final row in articleRows) {
      final articleId = row['article_id']?.toString() ?? '';
      final archiveId = row['archive_id']?.toString() ?? '';
      if (articleId.isEmpty || archiveId.isEmpty) continue;
      final legacyId = 'zim_${archiveId}_$articleId';
      final currentId = ZimArticleKey(
        archiveId: archiveId,
        articleId: articleId,
      ).resourceId;
      final existing = resourceIds[legacyId];
      if (existing != null && existing != currentId) {
        ambiguousLegacyIds.add(legacyId);
      } else if (legacyId != currentId) {
        resourceIds[legacyId] = currentId;
      }
    }
    for (final legacyId in ambiguousLegacyIds) {
      resourceIds.remove(legacyId);
    }
    if (resourceIds.isEmpty) return;

    await db.execute('DROP TABLE IF EXISTS temp.zim_resource_id_upgrade');
    await db.execute('''
      CREATE TEMP TABLE zim_resource_id_upgrade (
        legacy_id TEXT PRIMARY KEY,
        current_id TEXT NOT NULL
      )
    ''');
    final mappings = resourceIds.entries.toList(growable: false);
    for (var start = 0; start < mappings.length; start += 400) {
      final end = (start + 400).clamp(0, mappings.length);
      final batch = mappings.sublist(start, end);
      final values = List.filled(batch.length, '(?, ?)').join(', ');
      final arguments = <Object?>[
        for (final mapping in batch) ...[mapping.key, mapping.value],
      ];
      await db.rawInsert(
        'INSERT INTO temp.zim_resource_id_upgrade (legacy_id, current_id) '
        'VALUES $values',
        arguments,
      );
    }

    for (final table in const [
      'bookmarks',
      'downloads',
      'pending_downloads',
      'activity',
    ]) {
      final tableColumns = await db.rawQuery('PRAGMA table_info($table)');
      if (!tableColumns.any((column) => column['name'] == 'resource_id')) {
        continue;
      }
      final collisionGuard = table == 'activity'
          ? ''
          : '''
            AND NOT EXISTS (
              SELECT 1 FROM $table AS existing
              WHERE existing.resource_id = (
                SELECT current_id FROM temp.zim_resource_id_upgrade
                WHERE legacy_id = $table.resource_id
              )
            )
          ''';
      await db.execute('''
        UPDATE $table
        SET resource_id = (
          SELECT current_id FROM temp.zim_resource_id_upgrade
          WHERE legacy_id = $table.resource_id
        )
        WHERE resource_id IN (
          SELECT legacy_id FROM temp.zim_resource_id_upgrade
        )
        $collisionGuard
      ''');
    }
    await db.execute('DROP TABLE temp.zim_resource_id_upgrade');
  }

  Future _createDB(Database db, int version) async {
    await db.execute('''CREATE TABLE activity (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      resource_id TEXT,
      date TEXT,
      subject TEXT,
      seconds INTEGER
    );''');
    await db.execute('''CREATE TABLE IF NOT EXISTS bookmarks (
      resource_id TEXT PRIMARY KEY,
      title TEXT,
      subject TEXT,
      grade TEXT,
      type TEXT,
      pdf_url TEXT,
      bookmarked_at INTEGER
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS downloads (
      resource_id TEXT PRIMARY KEY,
      local_path TEXT,
      title TEXT,
      subject TEXT,
      grade TEXT,
      type TEXT,
      mtime REAL DEFAULT 0,
      downloaded_at INTEGER,
      server_removed INTEGER DEFAULT 0
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS pending_downloads (
      resource_id TEXT PRIMARY KEY,
      url TEXT,
      file_name TEXT,
      title TEXT,
      subject TEXT,
      grade TEXT,
      type TEXT,
      mtime REAL DEFAULT 0,
      added_at INTEGER,
      group_id TEXT DEFAULT '',
      group_title TEXT DEFAULT ''
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS pending_mutations (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      endpoint TEXT NOT NULL,
      method TEXT NOT NULL DEFAULT 'POST',
      body TEXT NOT NULL,
      created_at INTEGER NOT NULL,
      retries INTEGER NOT NULL DEFAULT 0,
      priority TEXT NOT NULL DEFAULT 'normal'
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS catalog (
      id TEXT PRIMARY KEY,
      title TEXT NOT NULL,
      type TEXT NOT NULL,
      subject TEXT,
      grade TEXT,
      pdf_url TEXT,
      mtime REAL DEFAULT 0,
      file_size INTEGER DEFAULT 0,
      page_count INTEGER DEFAULT 0,
      duration_seconds INTEGER DEFAULT 0,
      synced_at INTEGER NOT NULL
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS courses (
      id TEXT PRIMARY KEY,
      title TEXT NOT NULL,
      description TEXT DEFAULT '',
      subject TEXT DEFAULT '',
      grade TEXT DEFAULT 'General',
      language TEXT DEFAULT 'en',
      cover_image TEXT DEFAULT '',
      published INTEGER DEFAULT 0,
      teacher_username TEXT DEFAULT '',
      enrollment_count INTEGER DEFAULT 0,
      created_at TEXT DEFAULT '',
      updated_at TEXT DEFAULT '',
      version INTEGER NOT NULL DEFAULT 1,
      synced_at INTEGER NOT NULL DEFAULT 0
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS course_topics (
      course_id TEXT NOT NULL,
      id TEXT NOT NULL,
      title TEXT DEFAULT '',
      position INTEGER NOT NULL DEFAULT 0,
      unlock_mode TEXT NOT NULL DEFAULT 'all',
      PRIMARY KEY (course_id, id)
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS course_resources (
      id TEXT PRIMARY KEY,
      course_id TEXT NOT NULL,
      resource_type TEXT NOT NULL DEFAULT 'textbook',
      title TEXT DEFAULT '',
      original_name TEXT DEFAULT '',
      filename TEXT DEFAULT '',
      file_size INTEGER DEFAULT 0,
      page_count INTEGER DEFAULT 0,
      duration_seconds INTEGER DEFAULT 0,
      position INTEGER NOT NULL DEFAULT 0,
      topic_id TEXT NOT NULL DEFAULT '',
      updated_at TEXT DEFAULT '',
      quiz_version INTEGER NOT NULL DEFAULT 1
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS course_progress (
      student_id TEXT NOT NULL,
      course_id TEXT NOT NULL,
      current_position INTEGER DEFAULT 0,
      completed_count INTEGER DEFAULT 0,
      total_resources INTEGER DEFAULT 0,
      completed INTEGER DEFAULT 0,
      last_synced TEXT DEFAULT '',
      enrolled_at TEXT DEFAULT '',
      PRIMARY KEY (student_id, course_id)
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS quiz_attempts (
      id TEXT PRIMARY KEY,
      student_id TEXT NOT NULL,
      course_id TEXT NOT NULL,
      resource_id TEXT NOT NULL,
      attempt_number INTEGER NOT NULL DEFAULT 1,
      score REAL DEFAULT 0.0,
      passed INTEGER DEFAULT 0,
      answers_json TEXT DEFAULT '',
      started_at TEXT DEFAULT '',
      submitted_at TEXT DEFAULT '',
      time_taken_seconds INTEGER DEFAULT 0,
      quiz_version INTEGER DEFAULT 1,
      threshold_at_submission REAL DEFAULT 0.0,
      sync_status INTEGER DEFAULT 0
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS similar_courses (
      course_id TEXT NOT NULL,
      similar_course_id TEXT NOT NULL,
      PRIMARY KEY (course_id, similar_course_id)
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS zim_articles_local (
      article_id TEXT NOT NULL,
      title TEXT NOT NULL,
      archive_id TEXT NOT NULL,
      path TEXT DEFAULT '',
      namespace TEXT DEFAULT 'A',
      has_thumbnail INTEGER DEFAULT 0,
      is_downloaded INTEGER DEFAULT 0,
      PRIMARY KEY (archive_id, article_id)
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS quiz_cache (
      cache_key TEXT PRIMARY KEY,
      quiz_json TEXT NOT NULL,
      cached_at INTEGER NOT NULL
    )''');
    await db.execute(
        'CREATE INDEX IF NOT EXISTS idx_activity_subject ON activity(subject)');
    await db.execute(
        'CREATE INDEX IF NOT EXISTS idx_cr_course_id ON course_resources(course_id)');
    await db.execute(
        'CREATE INDEX IF NOT EXISTS idx_ct_course_id ON course_topics(course_id)');
    await db.execute(
        'CREATE INDEX IF NOT EXISTS idx_cp_student ON course_progress(student_id)');
    await db.execute(
        'CREATE INDEX IF NOT EXISTS idx_qa_student ON quiz_attempts(student_id)');
    await db.execute('''CREATE TABLE IF NOT EXISTS flashcard_decks_local (
      id TEXT PRIMARY KEY,
      title TEXT NOT NULL,
      subject TEXT NOT NULL DEFAULT '',
      source TEXT NOT NULL DEFAULT 'local',
      created_at INTEGER NOT NULL DEFAULT 0,
      updated_at INTEGER NOT NULL DEFAULT 0
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS flashcard_cards_local (
      id TEXT PRIMARY KEY,
      deck_id TEXT NOT NULL,
      front TEXT NOT NULL,
      back TEXT NOT NULL,
      position INTEGER NOT NULL DEFAULT 0
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS flashcard_reviews_local (
      card_id TEXT PRIMARY KEY,
      ease REAL NOT NULL DEFAULT 2.5,
      interval_days INTEGER NOT NULL DEFAULT 0,
      due_at INTEGER NOT NULL DEFAULT 0,
      reviews_count INTEGER NOT NULL DEFAULT 0,
      last_reviewed_at INTEGER NOT NULL DEFAULT 0
    )''');
    await db.execute('''CREATE TABLE IF NOT EXISTS flashcard_submissions_local (
      id TEXT PRIMARY KEY,
      deck_id TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'pending',
      reason TEXT DEFAULT '',
      submitted_at INTEGER NOT NULL DEFAULT 0,
      payload_json TEXT NOT NULL,
      server_id TEXT DEFAULT ''
    )''');
    await db.execute(
        'CREATE INDEX IF NOT EXISTS idx_flash_cards_deck ON flashcard_cards_local(deck_id)');
    await db.execute(
        'CREATE INDEX IF NOT EXISTS idx_flash_reviews_due ON flashcard_reviews_local(due_at)');
  }

  Future<void> upsertBookmark(String resourceId, String title, String subject,
      String grade, String type,
      {String? pdfUrl}) async {
    final db = await database;
    await db.insert(
        'bookmarks',
        {
          'resource_id': resourceId,
          'title': title,
          'subject': subject,
          'grade': grade,
          'type': type,
          'pdf_url': pdfUrl,
          'bookmarked_at': DateTime.now().millisecondsSinceEpoch,
        },
        conflictAlgorithm: ConflictAlgorithm.replace);
  }

  Future<Set<String>> _resourceIdSet(String table,
      {Database? database, String? where, List<Object?>? whereArgs}) async {
    final db = database ?? await this.database;
    final rows = await db.query(table,
        columns: ['resource_id'], where: where, whereArgs: whereArgs);
    return rows.map((r) => r['resource_id'] as String).toSet();
  }

  Future<void> _deleteResourceRow(String table, String resourceId) async {
    final db = await database;
    await db.delete(table, where: 'resource_id = ?', whereArgs: [resourceId]);
  }

  Future<void> removeBookmark(String resourceId) =>
      _deleteResourceRow('bookmarks', resourceId);
  Future<Set<String>> getBookmarkedIds() => _resourceIdSet('bookmarks');

  Future<List<Map<String, dynamic>>> getBookmarkedResources() async {
    final db = await database;
    return await db.query('bookmarks', orderBy: 'bookmarked_at DESC');
  }

  Future<Map<String, Map<String, dynamic>>> getCatalogEntries(
      Set<String> ids) async {
    if (ids.isEmpty) return {};
    final db = await database;
    final placeholders = List.filled(ids.length, '?').join(',');
    final rows = await db.query('catalog',
        where: 'id IN ($placeholders)', whereArgs: ids.toList());
    return {for (final r in rows) r['id'] as String: r};
  }

  Future<void> insertDownload(String resourceId, String localPath, String title,
      String subject, String grade, String type,
      {double mtime = 0}) async {
    final db = await database;
    await db.insert(
        'downloads',
        {
          'resource_id': resourceId,
          'local_path': localPath,
          'title': title,
          'subject': subject,
          'grade': grade,
          'type': type,
          'mtime': mtime,
          'downloaded_at': DateTime.now().millisecondsSinceEpoch,
        },
        conflictAlgorithm: ConflictAlgorithm.replace);
  }

  Future<void> removeDownload(String resourceId) =>
      _deleteResourceRow('downloads', resourceId);
  Future<Set<String>> getDownloadedIds({Database? database}) => _resourceIdSet(
        'downloads',
        database: database,
        where: _downloadedQuizHasPayload,
      );

  Future<Set<String>> getCourseResourceIds() async {
    final db = await database;
    final rows = await db.query('course_resources', columns: ['id']);
    return rows
        .map((r) => r['id']?.toString() ?? '')
        .where((id) => id.isNotEmpty)
        .toSet();
  }

  Future<List<Map<String, dynamic>>> getDownloadedResources() async {
    final db = await database;
    return await db.query(
      'downloads',
      where: _downloadedQuizHasPayload,
      orderBy: 'downloaded_at DESC',
    );
  }

  Future<Map<String, dynamic>?> getDownloadedResource(String resourceId) async {
    final db = await database;
    final rows = await db.query(
      'downloads',
      where: 'resource_id = ? AND $_downloadedQuizHasPayload',
      whereArgs: [resourceId],
      limit: 1,
    );
    return rows.isEmpty ? null : rows.first;
  }

  Future<Set<String>> getRemovedDownloadIds() =>
      _resourceIdSet('downloads', where: 'server_removed = 1');

  Future<void> addPendingDownload(
      String resourceId, String url, String fileName,
      {String title = '',
      String subject = '',
      String grade = '',
      String type = '',
      double mtime = 0,
      String groupId = '',
      String groupTitle = ''}) async {
    final db = await database;
    await db.insert(
        'pending_downloads',
        {
          'resource_id': resourceId,
          'url': url,
          'file_name': fileName,
          'title': title,
          'subject': subject,
          'grade': grade,
          'type': type,
          'mtime': mtime,
          'added_at': DateTime.now().millisecondsSinceEpoch,
          'group_id': groupId,
          'group_title': groupTitle,
        },
        conflictAlgorithm: ConflictAlgorithm.replace);
  }

  Future<void> removePendingDownload(String resourceId) =>
      _deleteResourceRow('pending_downloads', resourceId);
  Future<Set<String>> getPendingIds() => _resourceIdSet('pending_downloads');

  Future<List<Map<String, dynamic>>> getAllPendingDownloads() async {
    final db = await database;
    return await db.query('pending_downloads', orderBy: 'added_at ASC');
  }

  Future<void> markZimArticleDownloaded(String articleId,
      {String title = '',
      required String archiveId,
      Database? database}) async {
    if (articleId.isEmpty || archiveId.isEmpty) return;
    final db = database ?? await this.database;
    final updated = await db.update(
        'zim_articles_local',
        {
          'is_downloaded': 1,
          if (title.isNotEmpty) 'title': title,
        },
        where: 'article_id = ? AND archive_id = ?',
        whereArgs: [articleId, archiveId]);
    if (updated == 0) {
      await db.insert(
          'zim_articles_local',
          {
            'article_id': articleId,
            'title': title,
            'archive_id': archiveId,
            'is_downloaded': 1,
          },
          conflictAlgorithm: ConflictAlgorithm.replace);
    }
  }

  /// Records an article's archive/title mapping without marking it downloaded.
  ///
  /// Browse flows know the [archiveId] for every article they display, but
  /// bookmarks and [markDownloaded] callers often don't. Persisting the
  /// mapping on view/bookmark means the Saved tab can later resolve the
  /// archive for an offline download. Never clears an existing
  /// `is_downloaded = 1` flag.
  Future<void> upsertZimArticleMeta(
      String articleId, String archiveId, String title) async {
    if (articleId.isEmpty || archiveId.isEmpty) return;
    final db = await database;
    final existing = await db.query('zim_articles_local',
        columns: ['is_downloaded'],
        where: 'article_id = ? AND archive_id = ?',
        whereArgs: [articleId, archiveId],
        limit: 1);
    if (existing.isEmpty) {
      await db.insert('zim_articles_local', {
        'article_id': articleId,
        'title': title,
        'archive_id': archiveId,
        'is_downloaded': 0,
      });
    } else {
      await db.update(
          'zim_articles_local',
          {
            if (title.isNotEmpty) 'title': title,
          },
          where: 'article_id = ? AND archive_id = ?',
          whereArgs: [articleId, archiveId]);
    }
  }

  /// Saves a downloaded quiz payload and its offline-library row atomically.
  Future<void> cacheDownloadedQuiz(
    String resourceId,
    Map<String, dynamic> quizJson, {
    required String title,
    required String subject,
    required String grade,
  }) async {
    final db = await database;
    final now = DateTime.now().millisecondsSinceEpoch;
    final cacheKey = '${resourceId}_$resourceId';
    final encodedQuiz = jsonEncode(quizJson);
    await db.transaction((txn) async {
      await txn.insert(
        'quiz_cache',
        {'cache_key': cacheKey, 'quiz_json': encodedQuiz, 'cached_at': now},
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
      await txn.insert(
        'downloads',
        {
          'resource_id': resourceId,
          'local_path': 'quiz_cache',
          'title': title,
          'subject': subject,
          'grade': grade,
          'type': 'quiz',
          'downloaded_at': now,
        },
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
      await _trimUnpinnedQuizCache(txn);
    });
  }

  /// Removes a downloaded quiz row and payload without touching its attempts.
  Future<void> removeDownloadedQuiz(String resourceId, {Database? database}) async {
    final db = database ?? await this.database;
    await db.transaction((txn) async {
      await txn.delete(
        'downloads',
        where: "resource_id = ? AND type = 'quiz'",
        whereArgs: [resourceId],
      );
      await txn.delete(
        'quiz_cache',
        where: 'cache_key = ?',
        whereArgs: ['${resourceId}_$resourceId'],
      );
      await _trimUnpinnedQuizCache(txn);
    });
  }

  Future<Set<String>> getDownloadedZimArticleIds({Database? database}) async {
    final db = database ?? await this.database;
    final rows = await db.query('zim_articles_local',
        columns: ['article_id', 'archive_id'], where: 'is_downloaded = 1');
    return rows
        .map((row) => ZimArticleKey(
              archiveId: (row['archive_id'] ?? '').toString(),
              articleId: (row['article_id'] ?? '').toString(),
            ).resourceId)
        .where((id) => id != 'zim_')
        .toSet();
  }

  Future<List<Map<String, dynamic>>> getDownloadedZimArticles() async {
    final db = await database;
    final rows =
        await db.query('zim_articles_local', where: 'is_downloaded = 1');
    return rows
        .map((r) => {
              'resource_id': ZimArticleKey(
                archiveId: (r['archive_id'] ?? '').toString(),
                articleId: (r['article_id'] ?? '').toString(),
              ).resourceId,
              'title': r['title'] as String? ?? '',
              'subject': 'Wikipedia',
              'type': 'kiwix',
              'local_path': '',
              'is_zim': true,
              'article_id': r['article_id'] as String? ?? '',
              'archive_id': r['archive_id'] as String? ?? '',
            })
        .toList();
  }

  Future<void> cacheQuiz(String cacheKey, Map<String, dynamic> quizJson) async {
    final db = await database;
    await db.transaction((txn) async {
      await txn.insert(
        'quiz_cache',
        {
          'cache_key': cacheKey,
          'quiz_json': jsonEncode(quizJson),
          'cached_at': DateTime.now().millisecondsSinceEpoch,
        },
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
      await _trimUnpinnedQuizCache(txn);
    });
  }

  /// Retains the 30 most recent unpinned quiz_cache entries while preserving
  /// entries pinned by an explicit standalone quiz download.
  Future<void> _trimUnpinnedQuizCache(DatabaseExecutor executor) async {
    await executor.rawDelete('''
      DELETE FROM quiz_cache
      WHERE cache_key IN (
        SELECT cached.cache_key
        FROM quiz_cache AS cached
        WHERE NOT EXISTS (
          SELECT 1 FROM downloads AS pinned
          WHERE pinned.type = 'quiz'
            AND cached.cache_key = pinned.resource_id || '_' || pinned.resource_id
        )
        ORDER BY cached.cached_at DESC
        LIMIT -1 OFFSET 30
      )
    ''');
  }

  Future<Map<String, dynamic>?> getCachedQuiz(String cacheKey) async {
    final db = await database;
    final rows = await db
        .query('quiz_cache', where: 'cache_key = ?', whereArgs: [cacheKey]);
    if (rows.isEmpty) return null;
    try {
      return jsonDecode(rows.first['quiz_json'] as String)
          as Map<String, dynamic>;
    } catch (_) {
      return null;
    }
  }

  Future<void> removeCachedQuiz(String cacheKey) async {
    final db = await database;
    await db
        .delete('quiz_cache', where: 'cache_key = ?', whereArgs: [cacheKey]);
  }

  Future<Set<String>> getCachedQuizKeys() async {
    final db = await database;
    final rows = await db.query('quiz_cache', columns: ['cache_key']);
    return rows.map((r) => r['cache_key'] as String).toSet();
  }
}
