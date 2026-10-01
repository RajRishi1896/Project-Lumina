import 'dart:io';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:crypto/crypto.dart';
import 'package:path/path.dart' as p;
import 'package:path_provider/path_provider.dart';
import '../../core/models/zim_article_model.dart';
import '../../core/network/api_client.dart';
import '../../core/storage/db_helper.dart';

/// Saves a ZIM article's HTML and assets to disk as separate files.
///
/// Instead of base64-inlining every asset into one bloated HTML file,
/// this writes each asset as a standalone file. The HTML is rewritten
/// with relative paths so `WebView.loadFile()` resolves them from the
/// article's directory — zero base64 overhead.
class ZimDownloadHelper {
  ZimDownloadHelper._();

  static final _assetPattern = RegExp(
    r"""(/zim/asset\?archive_id=[^"'&]+&path=([^"'&]+)(?:&h=[^"'&]+)?)""");

  /// Directory name prefix for saved articles.
  static const _dirPrefix = 'zim_';

  /// Returns the archive-scoped article directory path.
  static Future<String> _articleDir(String articleId, String archiveId,
      String profile) async {
    final profileToken = sha256.convert(utf8.encode(profile)).toString();
    final dir = await getApplicationDocumentsDirectory();
    final key = ZimArticleKey(archiveId: archiveId, articleId: articleId);
    final articleToken = sha256.convert(utf8.encode(key.encoded)).toString();
    return p.join(dir.path, 'LuminaZim', profileToken, '$_dirPrefix$articleToken');
  }

  /// Returns the `index.html` path for a saved article, or null.
  static Future<String?> findSavedArticle({
    required String articleId,
    required String archiveId,
  }) async {
    if (articleId.isEmpty || archiveId.isEmpty) return null;
    try {
      final profile = DBHelper().activeProfileStorageKey;
      final adir = await _articleDir(articleId, archiveId, profile);
      final file = File('$adir/index.html');
      if (await file.exists()) return file.path;
    } catch (_) {}
    return null;
  }

  /// Downloads article HTML + all referenced assets to disk.
  ///
  /// Returns the file path to `index.html`. Assets are saved as
  /// separate files under `assets/` alongside the HTML.
  static Future<String> saveArticle({
    required String articleId,
    required String archiveId,
    int? sessionGeneration,
  }) async {
    if (articleId.isEmpty || archiveId.isEmpty) {
      throw ArgumentError('A ZIM article requires archive and article IDs.');
    }
    final generation = sessionGeneration ?? ApiClient.sessionGeneration;
    final profileStorageKey = DBHelper().activeProfileStorageKey;
    if (generation != ApiClient.sessionGeneration) {
      throw StateError('Profile changed before saving ZIM article.');
    }
    final res = await ApiClient.get('/zim/page', queryParameters: {
      'article_id': articleId,
      'archive_id': archiveId,
    }, sessionGeneration: generation).timeout(const Duration(seconds: 10));
    if (generation != ApiClient.sessionGeneration ||
        profileStorageKey != DBHelper().activeProfileStorageKey) {
      throw StateError('Profile changed while saving ZIM article.');
    }
    var html = res.data['html'] as String? ?? '';
    if (html.isEmpty) throw Exception('Empty article HTML');

    final adir = await _articleDir(articleId, archiveId, profileStorageKey);
    if (generation != ApiClient.sessionGeneration ||
        profileStorageKey != DBHelper().activeProfileStorageKey) {
      throw StateError('Profile changed while saving ZIM article.');
    }
    final assetsDir = Directory('$adir/assets');
    await assetsDir.create(recursive: true);

    final matches = _assetPattern.allMatches(html).toList();

    // ponytail: 5 concurrent fetches, same as old code. Bump if bandwidth allows.
    const concurrency = 5;
    for (var i = 0; i < matches.length; i += concurrency) {
      final batch = matches.sublist(i, (i + concurrency).clamp(0, matches.length));
      await Future.wait(batch.map((m) async {
        final fullUrl = m.group(1)!;
        final assetPath = Uri.decodeComponent(m.group(2)!);
        try {
          final assetResp = await ApiClient.getBinary('/zim/asset', queryParameters: {
            'archive_id': archiveId,
            'path': assetPath,
          }, sessionGeneration: generation).timeout(const Duration(seconds: 5));
          if (generation != ApiClient.sessionGeneration ||
              profileStorageKey != DBHelper().activeProfileStorageKey) {
            return;
          }
          if (assetResp.data == null || assetResp.data!.isEmpty) return;
          // Sanitize the full ZIM path into a flat filename.
          final extension = p.posix.extension(p.posix.basename(assetPath));
          final safeExtension = RegExp(r'^\.[A-Za-z0-9]{1,10}$')
                  .hasMatch(extension)
              ? extension.toLowerCase()
              : '';
          final safeName =
              '${sha256.convert(utf8.encode(assetPath))}$safeExtension';
          final assetFile = File('${assetsDir.path}/$safeName');
          await assetFile.writeAsBytes(assetResp.data!);
          html = html.replaceAll(fullUrl, 'assets/$safeName');
        } catch (_) {
          // Asset fetch failed: leave URL as-is (dead link in offline HTML).
        }
      }));
    }

    if (generation != ApiClient.sessionGeneration ||
        profileStorageKey != DBHelper().activeProfileStorageKey) {
      throw StateError('Profile changed while saving ZIM article.');
    }
    final file = File('$adir/index.html');
    await file.writeAsString(html);
    debugPrint('ZimDownloadHelper: saved $articleId → ${file.path} '
        '(${matches.length} assets)');
    return file.path;
  }

  /// Deletes a saved article and its assets directory.
  static Future<void> deleteArticle({
    required String articleId,
    required String archiveId,
    String? profileStorageKey,
  }) async {
    if (articleId.isEmpty || archiveId.isEmpty) return;
    try {
      final profile = profileStorageKey ?? DBHelper().activeProfileStorageKey;
      final adir = Directory(await _articleDir(articleId, archiveId, profile));
      if (await adir.exists()) await adir.delete(recursive: true);
    } catch (_) {}
  }
}
