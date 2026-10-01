/// Models for ZIM archive and article data synced from the hub server.
library;

import 'dart:convert';

/// Stable identity for an article in a particular ZIM archive.
///
/// Article IDs are only unique inside an archive. The encoded resource ID is
/// the canonical identity used by local bookmarks, downloads, and recents.
class ZimArticleKey {
  final String archiveId;
  final String articleId;

  const ZimArticleKey({required this.archiveId, required this.articleId});

  String get encoded => encodeParts(archiveId, articleId);

  String get resourceId => 'zim_$encoded';

  String get cacheKey => 'zim_page_$encoded';

  static String encodeParts(String archiveId, String articleId) =>
      base64Url.encode(utf8.encode(jsonEncode([archiveId, articleId])))
          .replaceAll('=', '');

  static ZimArticleKey? tryFromResourceId(String resourceId) {
    if (!resourceId.startsWith('zim_')) return null;
    final encoded = resourceId.substring(4);
    try {
      final padded = encoded.padRight((encoded.length + 3) ~/ 4 * 4, '=');
      final values = jsonDecode(utf8.decode(base64Url.decode(padded)));
      if (values is! List || values.length != 2) return null;
      final archiveId = values[0];
      final articleId = values[1];
      if (archiveId is! String ||
          archiveId.isEmpty ||
          articleId is! String ||
          articleId.isEmpty) {
        return null;
      }
      return ZimArticleKey(
        archiveId: archiveId,
        articleId: articleId,
      );
    } on FormatException {
      return null;
    }
  }

  @override
  bool operator ==(Object other) =>
      other is ZimArticleKey &&
      other.archiveId == archiveId &&
      other.articleId == articleId;

  @override
  int get hashCode => Object.hash(archiveId, articleId);
}

/// A single article within a ZIM archive.
class ZimArticle {
  final String articleId;
  /// Human-readable article title.
  final String title;
  /// Identifier of the parent ZIM archive.
  final String archiveId;
  /// Whether `zim_pages/thumbs/{article}.png` exists on the server.
  final bool hasThumbnail;

  ZimArticleKey get key =>
      ZimArticleKey(archiveId: archiveId, articleId: articleId);

  ZimArticle({
    required this.articleId,
    required this.title,
    required this.archiveId,
    this.hasThumbnail = false,
  });
}
