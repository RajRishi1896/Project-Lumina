import 'package:flutter/foundation.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../../core/models/zim_article_model.dart';
import '../../core/network/api_client.dart';
import '../../core/storage/db_helper.dart';
import 'zim_download_helper.dart';

/// Paginated search/browse result from the server.
class ZimSearchResult {
  final List<ZimArticle> articles;

  final int total;

  final int offset;

  final bool hasMore;

  ZimSearchResult({
    required this.articles,
    required this.total,
    required this.offset,
    required this.hasMore,
  });
}

/// Server-side ZIM search and browse. No full-index sync.
///
/// Uses `/zim/search` for ranked search and `/zim/articles` for alphabetical
/// browsing. Local SQLite only tracks downloaded articles for offline access.
///
/// A [ChangeNotifier]: [markDownloaded], [unmarkDownloaded] and
/// [loadDownloadedIds] notify so download badges flip without an app
/// restart or a manual setState at the call site.
class ZimSyncService extends ChangeNotifier {
  static final ZimSyncService instance = ZimSyncService._();
  ZimSyncService._();

  final Map<String, Set<String>> _downloadedIdsByProfile = {};

  Set<String> get downloadedIds =>
      _downloadedIdsByProfile[DBHelper().activeProfileStorageKey] ?? const {};

  /// Search ZIM articles on the server with relevance ranking.
  ///
  /// Returns up to [limit] results starting at [offset]. The server handles
  /// FTS5 ranking, case-insensitive matching, and pagination.
  Future<ZimSearchResult> searchOnServer(String query, {
    int offset = 0,
    int limit = 50,
  }) {
    return _fetchArticles('/zim/search', {
      'query': query,
      'offset': offset.toString(),
      'limit': limit.toString(),
    });
  }

  /// Browse ZIM articles on the server in alphabetical order.
  ///
  /// Returns up to [limit] articles starting at [offset]. Used for
  /// the default Wiki tab view when no search query is entered.
  Future<ZimSearchResult> browseOnServer({
    int offset = 0,
    int limit = 50,
    String archiveId = '',
  }) {
    final params = <String, String>{
      'offset': offset.toString(),
      'limit': limit.toString(),
    };
    if (archiveId.isNotEmpty) params['archive_id'] = archiveId;
    return _fetchArticles('/zim/articles', params);
  }

  /// Fetches a paginated ZIM article list from [path] with [params].
  Future<ZimSearchResult> _fetchArticles(String path, Map<String, String> params) async {
    final resp = await ApiClient.get(path, queryParameters: params)
        .timeout(const Duration(seconds: 30));

    final data = resp.data;
    if (data is! Map) {
      throw Exception('Unexpected response ${resp.statusCode}: ${resp.data.runtimeType}');
    }

    final articlesList = data['articles'] as List? ?? [];
    final articles = articlesList.map((j) {
      final m = Map<String, dynamic>.from(j as Map);
      return ZimArticle(
        articleId: (m['article_id'] ?? '').toString(),
        title: (m['title'] ?? '').toString(),
        archiveId: (m['archive_id'] ?? '').toString(),
        hasThumbnail: m['has_thumbnail'] == true,
      );
    }).toList();

    return ZimSearchResult(
      articles: articles,
      total: data['total'] as int? ?? 0,
      offset: data['offset'] as int? ?? int.tryParse(params['offset'] ?? '') ?? 0,
      hasMore: data['has_more'] as bool? ?? false,
    );
  }

  /// Load downloaded article IDs from local DB. Call on startup.
  Future<void> loadDownloadedIds() async {
    final generation = ApiClient.sessionGeneration;
    final dbHelper = DBHelper();
    final profileKey = dbHelper.activeProfileStorageKey;
    try {
      final db = await dbHelper.database;
      if (generation != ApiClient.sessionGeneration ||
          profileKey != dbHelper.activeProfileStorageKey) {
        return;
      }
      final ids = await dbHelper.getDownloadedZimArticleIds(database: db);
      if (generation != ApiClient.sessionGeneration ||
          profileKey != dbHelper.activeProfileStorageKey) {
        return;
      }
      _downloadedIdsByProfile[profileKey] = ids;
      notifyListeners();
    } catch (e) {
      debugPrint('ZimSyncService: load downloaded IDs failed: $e');
    }
  }

  /// Marks an article as downloaded in the local DB and in-memory set.
  Future<void> markDownloaded(String articleId,
      {required String archiveId,
      String title = '',
      int? sessionGeneration}) async {
    if (articleId.isEmpty || archiveId.isEmpty) return;
    final generation = sessionGeneration ?? ApiClient.sessionGeneration;
    final dbHelper = DBHelper();
    final profileKey = dbHelper.activeProfileStorageKey;
    final db = await dbHelper.database;
    if (generation != ApiClient.sessionGeneration ||
        profileKey != dbHelper.activeProfileStorageKey) {
      return;
    }
    await dbHelper.markZimArticleDownloaded(articleId,
        title: title, archiveId: archiveId, database: db);
    if (generation != ApiClient.sessionGeneration ||
        profileKey != dbHelper.activeProfileStorageKey) {
      return;
    }
    final resourceId = ZimArticleKey(
      archiveId: archiveId,
      articleId: articleId,
    ).resourceId;
    final ids = _downloadedIdsByProfile.putIfAbsent(profileKey, () => <String>{});
    if (ids.add(resourceId)) notifyListeners();
  }

  /// Clears the profile's downloaded flag before removing its saved files.
  Future<void> removeDownloaded(
    String articleId, {
    required String archiveId,
    int? sessionGeneration,
  }) async {
    if (articleId.isEmpty || archiveId.isEmpty) return;
    final generation = sessionGeneration ?? ApiClient.sessionGeneration;
    final dbHelper = DBHelper();
    final profileKey = dbHelper.activeProfileStorageKey;
    final dbFuture = dbHelper.database;
    final db = await dbFuture;
    if (generation != ApiClient.sessionGeneration ||
        profileKey != dbHelper.activeProfileStorageKey) {
      return;
    }

    await db.update(
      'zim_articles_local',
      {'is_downloaded': 0},
      where: 'article_id = ? AND archive_id = ?',
      whereArgs: [articleId, archiveId],
    );
    await ZimDownloadHelper.deleteArticle(
      articleId: articleId,
      archiveId: archiveId,
      profileStorageKey: profileKey,
    );
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.remove(ZimArticleKey(
        archiveId: archiveId,
        articleId: articleId,
      ).cacheKey);
    } catch (_) {}
    unmarkDownloaded(
      articleId,
      archiveId: archiveId,
      profileStorageKey: profileKey,
    );
  }

  /// Removes an article from the in-memory downloaded set.
  ///
  /// Call after deleting a ZIM article's files/DB record so the browse
  /// UI stops showing it as downloaded.
  void unmarkDownloaded(String articleId,
      {required String archiveId, String? profileStorageKey}) {
    final resourceId = ZimArticleKey(
      archiveId: archiveId,
      articleId: articleId,
    ).resourceId;
    final profileKey = profileStorageKey ?? DBHelper().activeProfileStorageKey;
    if (_downloadedIdsByProfile[profileKey]?.remove(resourceId) == true) {
      notifyListeners();
    }
  }
}
