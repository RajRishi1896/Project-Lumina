import 'package:flutter/foundation.dart';
import '../models/resource_model.dart';
import '../network/api_client.dart';
import '../storage/db_helper.dart';
import '../utils/file_utils.dart';
import '../../shared/services/notification_service.dart';

/// Singleton service that maintains a local cache of the server's resource
/// catalog so the user can browse and queue downloads even when offline.
///
/// The cache is stored in the local SQLite `catalog` table and refreshed
/// from the server every time connectivity is restored.
class CatalogService {
  static final CatalogService _instance = CatalogService._internal();
  factory CatalogService() => _instance;
  CatalogService._internal();

  static DateTime? _lastCatalogSync;
  static DateTime? _lastSimilarSync;
  static const _syncCooldown = Duration(minutes: 5);

  /// Resets the sync cooldown so the next profile's catalog is fetched
  /// immediately instead of being blocked by the previous profile's timestamp.
  static void resetSyncCooldown() {
    _lastCatalogSync = null;
    _lastSimilarSync = null;
  }

  /// True once 5 minutes have passed since the last sync, so dashboard loads
  /// and connectivity changes don't re-hit the hub on every event.
  bool get _catalogStale =>
      _lastCatalogSync == null || DateTime.now().difference(_lastCatalogSync!) > _syncCooldown;

  /// Whether the local catalog was synced within the cooldown window.
  /// Saved tombstones only render on a fresh sync: never on stale cache.
  bool get isFresh => !_catalogStale;
  bool get _similarStale =>
      _lastSimilarSync == null || DateTime.now().difference(_lastSimilarSync!) > _syncCooldown;

  /// Fetches the full catalog from the server and replaces the local cache.
  /// Skips if synced less than 5 minutes ago to avoid redundant syncs on
  /// every connectivity change.
  Future<void> syncCatalog({bool force = false}) async {
    if (!force && !_catalogStale) return;
    try {
      final resp = await ApiClient.get('/api/catalog')
          .timeout(const Duration(seconds: 15));
      final data = resp.data;
      if (data is! List) return;
      if (data.isEmpty) {
        // ponytail: an empty 200 is more likely a server glitch than a real
        // wipe; only honour it when the local cache is already empty.
        final db = await DBHelper().database;
        final existing = await db.query('catalog', columns: ['id'], limit: 1);
        if (existing.isNotEmpty) {
          debugPrint('CatalogService: server returned empty catalog; keeping local cache');
          return;
        }
      }

      final db = await DBHelper().database;
      final syncedAt = DateTime.now().millisecondsSinceEpoch;
      await db.transaction((txn) async {
        await txn.delete('catalog');
        final batch = txn.batch();
        for (final item in data) {
          if (item is! Map) continue;
          batch.insert('catalog', {
            'id': (item['id'] ?? '').toString(),
            'title': (item['title'] ?? '').toString(),
            'type': (item['type'] ?? '').toString(),
            'subject': (item['subject'] ?? '').toString(),
            'grade': (item['grade'] ?? '').toString(),
            'pdf_url': (item['pdfUrl'] ?? '').toString(),
            'mtime': (item['mtime'] as num?)?.toDouble() ?? 0,
            'file_size': (item['file_size'] as num?)?.toInt() ?? 0,
            'page_count': (item['page_count'] as num?)?.toInt() ?? 0,
            'duration_seconds': (item['duration_seconds'] as num?)?.toInt() ?? 0,
            'synced_at': syncedAt,
          });
        }
        await batch.commit(noResult: true);
      });
      await _detectServerRemovals(data);
      _lastCatalogSync = DateTime.now();
    } catch (e) {
      debugPrint('CatalogService: sync failed; $e');
    }
  }

  /// Resources that no longer exist in the fresh catalog are marked
  /// `server_removed` and the student is notified (capped to avoid spam on
  /// mass deletions). Never throws: failures are logged and skipped.
  Future<void> _detectServerRemovals(List<dynamic> catalogData) async {
    try {
      final db = await DBHelper().database;
      final freshIds = catalogData
          .whereType<Map>()
          .map((item) => (item['id'] ?? '').toString())
          .where((id) => id.isNotEmpty)
          .toSet();
      if (freshIds.isNotEmpty) {
        final prevRemoved = await db.query('downloads',
            columns: ['resource_id'], where: 'server_removed = 1');
        final restoredIds = prevRemoved
            .map((r) => (r['resource_id'] ?? '').toString())
            .where(freshIds.contains)
            .toList();
        if (restoredIds.isNotEmpty) {
          await db.update(
            'downloads',
            {'server_removed': 0},
            where:
                'resource_id IN (${List.filled(restoredIds.length, '?').join(',')})',
            whereArgs: restoredIds,
          );
        }
      }
      final courseRows = await db.query('course_resources', columns: ['id']);
      final courseIds = courseRows
          .map((r) => (r['id'] ?? '').toString())
          .where((id) => id.isNotEmpty)
          .toSet();
      final rows = await db.query('downloads',
          columns: ['resource_id', 'title'], where: 'server_removed = 0');
      final removedRows = rows.where((r) {
        final id = r['resource_id'] as String? ?? '';
        return id.isNotEmpty &&
            !id.startsWith('zim_') &&
            !courseIds.contains(id) &&
            !freshIds.contains(id);
      }).toList();
      if (removedRows.isEmpty) return;
      final removedIds = removedRows.map((r) => r['resource_id'] as String).toList();
      await db.update(
        'downloads',
        {'server_removed': 1},
        where: 'resource_id IN (${List.filled(removedIds.length, '?').join(',')})',
        whereArgs: removedIds,
      );
      // ponytail: cap per sync; mass deletions would otherwise spam 100+ alerts.
      const maxNotifications = 5;
      for (final row in removedRows.take(maxNotifications)) {
        await NotificationService().showRemovedFromServer(row['title'] as String? ?? '');
      }
    } catch (e) {
      debugPrint('CatalogService: removal detection failed; $e');
    }
  }

  /// Fetches similar-course pairings from the server and replaces local cache.
  /// Skips if synced less than 5 minutes ago.
  Future<void> syncSimilarCourses({bool force = false}) async {
    if (!force && !_similarStale) return;
    try {
      final resp = await ApiClient.get('/api/courses/similar-courses')
          .timeout(const Duration(seconds: 15));
      final data = resp.data;
      if (data is! List) return;
      final db = await DBHelper().database;
      await db.transaction((txn) async {
        await txn.delete('similar_courses');
        for (final item in data) {
          if (item is! Map) continue;
          await txn.insert('similar_courses', {
            'course_id': (item['course_id'] ?? '').toString(),
            'similar_course_id': (item['similar_course_id'] ?? '').toString(),
          });
        }
      });
      _lastSimilarSync = DateTime.now();
    } catch (e) {
      debugPrint('CatalogService: similar-courses sync failed; $e');
    }
  }

  /// Optionally filtered by [subject], [grade], and/or [type].
  Future<List<ResourceModel>> getCatalog({
    String? subject,
    String? grade,
    String? type,
  }) async {
    final db = await DBHelper().database;
    final where = <String>[];
    final args = <dynamic>[];
    if (subject != null && subject.isNotEmpty) {
      if (subject == 'General') {
        where.add('(subject = ? OR grade = ?)');
        args.addAll(['General', 'General']);
      } else {
        where.add('subject = ?');
        args.add(subject);
      }
    }
    if (grade != null && grade.isNotEmpty) {
      where.add('grade = ?');
      args.add(grade);
    }
    if (type != null && type.isNotEmpty) {
      where.add('type = ?');
      args.add(type);
    }
    final rows = await db.query(
      'catalog',
      where: where.isEmpty ? null : where.join(' AND '),
      whereArgs: args.isEmpty ? null : args,
    );
    return rows.map(_rowToModel).toList();
  }

  ResourceModel _rowToModel(Map<String, dynamic> row) {
    return ResourceModel(
      id: (row['id'] ?? '').toString(),
      title: (row['title'] ?? '').toString(),
      subject: (row['subject'] ?? '').toString(),
      grade: (row['grade'] ?? '').toString(),
      type: parseResourceType((row['type'] ?? '').toString()),
      pdfUrl: (row['pdf_url'] as String?)?.isNotEmpty == true
          ? row['pdf_url'] as String
          : null,
      mtime: (row['mtime'] as num?)?.toDouble() ?? 0,
      fileSize: (row['file_size'] as num?)?.toInt() ?? 0,
      pageCount: (row['page_count'] as num?)?.toInt() ?? 0,
      durationSeconds: (row['duration_seconds'] as num?)?.toInt() ?? 0,
    );
  }


}
