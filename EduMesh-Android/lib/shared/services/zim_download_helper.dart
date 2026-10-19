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
    r"""(/zim/asset\?archive_id=[^"'&\s<>]+&path=([^"'&\s,()#<>]+)(?:&h=[^"'&\s,()#<>]+)?)""");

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
    if (!_isCurrentProfile(generation, profileStorageKey)) {
      throw StateError('Profile changed while saving ZIM article.');
    }

    final parent = Directory(p.dirname(adir));
    await parent.create(recursive: true);
    final stagingPath =
        '$adir.pending-$generation-${DateTime.now().microsecondsSinceEpoch}';
    final stagingDir = Directory(stagingPath);
    try {
      final assetsDir = Directory(p.join(stagingPath, 'assets'));
      await assetsDir.create(recursive: true);
      final matches = {
        for (final match in _assetPattern.allMatches(html)) match.group(1)!: match,
      }.values.toList();

      // Keep the established bounded parallelism, but do not publish an
      // article until every referenced ZIM asset has been saved successfully.
      const concurrency = 5;
      for (var i = 0; i < matches.length; i += concurrency) {
        final batch = matches.sublist(i, (i + concurrency).clamp(0, matches.length));
        final replacements = await Future.wait(batch.map((match) async {
          final fullUrl = match.group(1)!;
          final assetPath = Uri.decodeComponent(match.group(2)!);
          final response = await ApiClient.getBinary('/zim/asset',
                  queryParameters: {
                    'archive_id': archiveId,
                    'path': assetPath,
                  },
                  sessionGeneration: generation)
              .timeout(const Duration(seconds: 5));
          if (!_isCurrentProfile(generation, profileStorageKey)) {
            throw StateError('Profile changed while saving ZIM article.');
          }
          final bytes = response.data;
          if (bytes == null || bytes.isEmpty) {
            throw StateError('A required ZIM asset was empty.');
          }

          // Sanitize the full ZIM path into a flat filename.
          final extension = p.posix.extension(p.posix.basename(assetPath));
          final safeExtension = RegExp(r'^\.[A-Za-z0-9]{1,10}$')
                  .hasMatch(extension)
              ? extension.toLowerCase()
              : '';
          final safeName =
              '${sha256.convert(utf8.encode(assetPath))}$safeExtension';
          await File(p.join(assetsDir.path, safeName)).writeAsBytes(bytes);
          return MapEntry(fullUrl, 'assets/$safeName');
        }));
        for (final replacement in replacements) {
          html = html.replaceAll(replacement.key, replacement.value);
        }
      }

      if (!_isCurrentProfile(generation, profileStorageKey)) {
        throw StateError('Profile changed while saving ZIM article.');
      }
      final stagedIndex = File(p.join(stagingPath, 'index.html'));
      await stagedIndex.writeAsString(html);
      if (!_isCurrentProfile(generation, profileStorageKey)) {
        throw StateError('Profile changed while saving ZIM article.');
      }
      await _replaceArticleDirectory(
          stagingDir, Directory(adir), generation, profileStorageKey);
      final filePath = p.join(adir, 'index.html');
      debugPrint('ZimDownloadHelper: saved $articleId → $filePath '
          '(${matches.length} assets)');
      return filePath;
    } catch (_) {
      try {
        if (await stagingDir.exists()) await stagingDir.delete(recursive: true);
      } catch (_) {}
      rethrow;
    }
  }

  static bool _isCurrentProfile(int generation, String profileStorageKey) =>
      generation == ApiClient.sessionGeneration &&
      profileStorageKey == DBHelper().activeProfileStorageKey;

  /// Atomically swaps [stagingDir] into [articleDir] with a backup rollback so
  /// an interrupted re-download never destroys an existing offline article.
  static Future<void> _replaceArticleDirectory(
    Directory stagingDir,
    Directory articleDir,
    int generation,
    String profileStorageKey,
  ) async {
    final backupDir = Directory(
        '${articleDir.path}.previous-${DateTime.now().microsecondsSinceEpoch}');
    var movedOldArticle = false;
    var installedStaging = false;
    try {
      if (!_isCurrentProfile(generation, profileStorageKey)) {
        throw StateError('Profile changed while saving ZIM article.');
      }
      if (await articleDir.exists()) {
        await articleDir.rename(backupDir.path);
        movedOldArticle = true;
      }
      if (!_isCurrentProfile(generation, profileStorageKey)) {
        throw StateError('Profile changed while saving ZIM article.');
      }
      await stagingDir.rename(articleDir.path);
      installedStaging = true;
      if (!_isCurrentProfile(generation, profileStorageKey)) {
        throw StateError('Profile changed while saving ZIM article.');
      }
    } catch (_) {
      try {
        if (installedStaging && await articleDir.exists()) {
          await articleDir.delete(recursive: true);
        }
        if (movedOldArticle &&
            await backupDir.exists() &&
            !await articleDir.exists()) {
          await backupDir.rename(articleDir.path);
        }
      } catch (_) {}
      rethrow;
    }
    if (movedOldArticle) {
      try {
        if (await backupDir.exists()) await backupDir.delete(recursive: true);
      } catch (_) {}
    }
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
