import 'dart:async';
import 'dart:io';
import 'dart:convert';
import 'package:dio/dio.dart';
import 'package:crypto/crypto.dart';
import 'package:path/path.dart' as p;
import 'package:path_provider/path_provider.dart';
import 'package:flutter/foundation.dart';
import 'package:sqflite/sqflite.dart';
import '../../core/network/api_client.dart';
import '../../core/storage/db_helper.dart';
import 'share_server.dart';

/// Failure categories a download can produce. [network] and [unknown] are
/// retryable; every other code is permanent and skips the retry loop.
enum DownloadErrorCode {
  notFound,
  forbidden,
  rangeNotSupported,
  storageFull,
  emptyResponse,
  cancelled,
  staleSession,
  network,
  unknown,
}

/// A download failure carrying its classification as data, so the queue can
/// match on [code] instead of string-sniffing exception messages.
class DownloadError implements Exception {
  final DownloadErrorCode code;
  final String? detail;

  DownloadError(this.code, [this.detail]);

  @override
  String toString() => detail == null
      ? 'DownloadError.${code.name}'
      : 'DownloadError.${code.name}: $detail';
}

/// Downloads resource files to local storage with resumable `.part` staging.
class DownloadService {
  static final Map<CancelToken, Completer<void>> _trackedDownloads = {};

  /// Cancels and waits for direct tracked downloads before a profile change.
  static Future<void> cancelTrackedDownloads() async {
    final active = Map<CancelToken, Completer<void>>.of(_trackedDownloads);
    for (final token in active.keys) {
      token.cancel('Profile changed');
    }
    await Future.wait(active.values.map((done) => done.future));
  }

  Future<String> _profileDirectory(String profileStorageKey) async {
    final directory = await getApplicationDocumentsDirectory();
    final profileToken =
        sha256.convert(utf8.encode(profileStorageKey)).toString();
    final path = p.join(directory.path, 'LuminaResources', profileToken);
    final dir = Directory(path);
    if (!await dir.exists()) {
      await dir.create(recursive: true);
    }
    return path;
  }

  String _resourceFileName(
      String resourceId, String suggestedName, String url) {
    String? extensionFrom(String value) {
      final parsed = Uri.tryParse(value);
      final candidate = parsed != null && parsed.pathSegments.isNotEmpty
          ? parsed.pathSegments.last
          : value;
      final basename = p.basename(candidate.replaceAll('\\', '/'));
      final match = RegExp(r'\.([A-Za-z0-9]{1,8})$').firstMatch(basename);
      return match?.group(1)?.toLowerCase();
    }

    final extension = extensionFrom(suggestedName) ?? extensionFrom(url);
    final resourceToken = sha256.convert(utf8.encode(resourceId)).toString();
    return '$resourceToken${extension == null ? '' : '.$extension'}';
  }

  Future<String> _resourcePath({
    required String resourceId,
    required String suggestedName,
    required String url,
    required String profileStorageKey,
  }) async {
    if (resourceId.trim().isEmpty) {
      throw ArgumentError.value(resourceId, 'resourceId', 'Must not be empty');
    }
    final directory = await _profileDirectory(profileStorageKey);
    return p.join(directory, _resourceFileName(resourceId, suggestedName, url));
  }

  /// The downloaded [File] for [resourceId], isolated by profile and identity.
  ///
  /// Uses [fileName] only for its extension and resumes partial `.part` files
  /// when the server supports ranges.
  Future<File?> downloadFile(
    String url,
    String fileName, {
    required String resourceId,
    String? profileStorageKey,
    Function(int, int)? onProgress,
    CancelToken? cancelToken,
    int? sessionGeneration,
  }) async {
    final generation = sessionGeneration ?? ApiClient.sessionGeneration;
    String? savePath;
    String? partPath;
    void checkSession() {
      if (generation != ApiClient.sessionGeneration) {
        throw DownloadError(DownloadErrorCode.staleSession);
      }
      if (cancelToken?.isCancelled == true) {
        throw DownloadError(DownloadErrorCode.cancelled);
      }
    }

    try {
      checkSession();
      await ApiClient.ensureInitialized();
      checkSession();

      final path = await _resourcePath(
        resourceId: resourceId,
        suggestedName: fileName,
        url: url,
        profileStorageKey:
            profileStorageKey ?? DBHelper().activeProfileStorageKey,
      );
      checkSession();
      savePath = path;
      partPath = '$savePath.part';

      int startByte = 0;
      final partFile = File(partPath);
      if (await partFile.exists()) {
        checkSession();
        final len = await partFile.length();
        checkSession();
        if (len > 0) {
          final modified = (await partFile.stat()).modified;
          checkSession();
          // Skip resuming a .part file touched <5s ago in case another in-flight
          // task is still flushing its final chunk.
          if (DateTime.now().difference(modified) >=
              const Duration(seconds: 5)) {
            startByte = len;
          }
        }
        if (startByte == 0) {
          await partFile.delete();
        }
      }

      // Stream the response to disk chunk-by-chunk: buffering the whole file
      // in RAM (ResponseType.bytes) OOM-crashes low-end devices on videos.
      // Range header + FileMode.append keeps .part resume working.
      checkSession();
      final response = await ApiClient.dio.get<ResponseBody>(
        url,
        cancelToken: cancelToken,
        onReceiveProgress: onProgress,
        options: Options(
          responseType: ResponseType.stream,
          receiveTimeout: const Duration(minutes: 5),
          headers: startByte > 0 ? {'Range': 'bytes=$startByte-'} : null,
          extra: {'lumina_gen': generation},
        ),
      );
      checkSession();

      // Server ignored Range header, .part file is corrupt, restart
      if (startByte > 0 && response.statusCode == 200) {
        await partFile.delete();
        throw DownloadError(DownloadErrorCode.rangeNotSupported);
      }

      final body = response.data;
      if (body == null) {
        throw DownloadError(DownloadErrorCode.emptyResponse);
      }
      final sink = partFile.openWrite(mode: FileMode.append);
      try {
        // IOSink IS a StreamConsumer<List<int>>, which accepts Stream<Uint8List>.
        // A cast to StreamConsumer<Uint8List> throws (reified generics), which
        // killed every download before it started.
        await sink.addStream(body.stream);
        checkSession();
      } finally {
        await sink.close();
      }

      checkSession();
      if (await partFile.length() == 0) {
        await partFile.delete();
        throw DownloadError(DownloadErrorCode.emptyResponse);
      }

      if (await partFile.exists()) {
        checkSession();
        await partFile.rename(savePath);
      }

      checkSession();
      return File(savePath);
    } on DioException catch (e) {
      if (generation != ApiClient.sessionGeneration) {
        throw DownloadError(DownloadErrorCode.staleSession);
      }
      if (cancelToken?.isCancelled == true) {
        throw DownloadError(DownloadErrorCode.cancelled);
      }
      // .part file remains for resume on next attempt
      final code = e.response?.statusCode;
      if (code == 404) throw DownloadError(DownloadErrorCode.notFound);
      if (code == 403) throw DownloadError(DownloadErrorCode.forbidden);
      final errText = e.error?.toString() ?? '';
      if (errText.contains('No space left on device') ||
          e.message?.contains('No space left on device') == true) {
        throw DownloadError(DownloadErrorCode.storageFull);
      }
      debugPrint('Download network error: $e');
      throw DownloadError(DownloadErrorCode.network, e.type.name);
    } on DownloadError {
      rethrow;
    } catch (e) {
      if (generation != ApiClient.sessionGeneration) {
        throw DownloadError(DownloadErrorCode.staleSession);
      }
      if (cancelToken?.isCancelled == true) {
        throw DownloadError(DownloadErrorCode.cancelled);
      }
      // .part file remains for resume on next attempt
      debugPrint('Unexpected download error: $e');
      throw DownloadError(DownloadErrorCode.unknown, e.toString());
    }
  }

  /// Download a file and record it in the local DB.
  /// Returns the local file path on success, null on failure.
  Future<String?> downloadAndTrack(
    String resourceId,
    String url,
    String fileName, {
    String title = '',
    String subject = '',
    String grade = '',
    String type = '',
    double mtime = 0,
    Function(int, int)? onProgress,
    CancelToken? cancelToken,
    int? sessionGeneration,
  }) async {
    final generation = sessionGeneration ?? ApiClient.sessionGeneration;
    if (generation != ApiClient.sessionGeneration) return null;
    final dbHelper = DBHelper();
    final profileStorageKey = dbHelper.activeProfileStorageKey;
    final dbFuture = dbHelper.database;
    final token = cancelToken ?? CancelToken();
    final completed = Completer<void>();
    _trackedDownloads[token] = completed;
    try {
      final db = await dbFuture;
      if (generation != ApiClient.sessionGeneration) return null;
      final file = await downloadFile(url, fileName,
          resourceId: resourceId,
          profileStorageKey: profileStorageKey,
          onProgress: onProgress,
          cancelToken: token,
          sessionGeneration: generation);
      if (file != null && generation == ApiClient.sessionGeneration) {
        await db.insert(
            'downloads',
            {
              'resource_id': resourceId,
              'local_path': file.path,
              'title': title,
              'subject': subject,
              'grade': grade,
              'type': type,
              'mtime': mtime,
              'downloaded_at': DateTime.now().millisecondsSinceEpoch,
            },
            conflictAlgorithm: ConflictAlgorithm.replace);
        if (generation != ApiClient.sessionGeneration) return null;
        // A new shareable file exists, the ShareServer index must reflect it.
        ShareServer().markIndexDirty();
        return file.path;
      }
      return null;
    } catch (e) {
      debugPrint('DownloadService: downloadAndTrack failed: $e');
      if (e is DownloadError && e.code == DownloadErrorCode.storageFull) {
        rethrow;
      }
      return null;
    } finally {
      _trackedDownloads.remove(token);
      if (!completed.isCompleted) completed.complete();
    }
  }

  /// Promotes an already cached file into this profile's stable resource path.
  Future<String?> promoteCachedFile(
    String resourceId,
    String sourcePath,
    String fileName, {
    String title = '',
    String subject = '',
    String grade = '',
    String type = '',
    double mtime = 0,
    int? sessionGeneration,
  }) async {
    final generation = sessionGeneration ?? ApiClient.sessionGeneration;
    if (generation != ApiClient.sessionGeneration) return null;
    final dbHelper = DBHelper();
    final profileStorageKey = dbHelper.activeProfileStorageKey;
    final dbFuture = dbHelper.database;
    final db = await dbFuture;
    if (generation != ApiClient.sessionGeneration) return null;

    final source = File(sourcePath);
    if (!await source.exists()) return null;
    final destinationPath = await _resourcePath(
      resourceId: resourceId,
      suggestedName: fileName,
      url: fileName,
      profileStorageKey: profileStorageKey,
    );
    final part = File('$destinationPath.part');
    try {
      await source.copy(part.path);
      if (generation != ApiClient.sessionGeneration) {
        if (await part.exists()) await part.delete();
        return null;
      }
      if (await File(destinationPath).exists()) {
        await File(destinationPath).delete();
      }
      await part.rename(destinationPath);
      if (generation != ApiClient.sessionGeneration) return null;
      await db.insert(
        'downloads',
        {
          'resource_id': resourceId,
          'local_path': destinationPath,
          'title': title,
          'subject': subject,
          'grade': grade,
          'type': type,
          'mtime': mtime,
          'downloaded_at': DateTime.now().millisecondsSinceEpoch,
        },
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
      if (generation != ApiClient.sessionGeneration) return null;
      ShareServer().markIndexDirty();
      return destinationPath;
    } catch (error) {
      try {
        if (await part.exists()) await part.delete();
      } catch (_) {}
      debugPrint('DownloadService: cached file promotion failed: $error');
      return null;
    }
  }

  /// Returns the local file path for a downloaded resource if it exists on disk.
  Future<String?> getLocalPath(String resourceId) async {
    try {
      final db = await DBHelper().database;
      final rows = await db.query('downloads',
          columns: ['local_path'],
          where: 'resource_id = ?',
          whereArgs: [resourceId],
          limit: 1);
      final localPath =
          rows.isEmpty ? null : rows.first['local_path'] as String?;
      if (localPath == null || localPath.isEmpty || localPath == 'quiz_cache') {
        return null;
      }
      return await File(localPath).exists() ? localPath : null;
    } catch (_) {
      return null;
    }
  }

  /// Delete a downloaded file and its DB record.
  Future<void> deleteDownload(String resourceId) async {
    try {
      final dbHelper = DBHelper();
      final profileStorageKey = dbHelper.activeProfileStorageKey;
      final dbFuture = dbHelper.database;
      final db = await dbFuture;
      // ponytail: indexed point lookup instead of loading the full downloads table
      final records = await db.query('downloads',
          where: 'resource_id = ?', whereArgs: [resourceId], limit: 1);
      final record = records.isEmpty ? null : records.first;
      final localPath = record?['local_path'] as String?;
      if (localPath != null) {
        final file = File(localPath);
        final expectedDirectory = await _profileDirectory(profileStorageKey);
        final resourceToken =
            sha256.convert(utf8.encode(resourceId)).toString();
        final basename = p.basename(file.absolute.path);
        // Verify the path resides inside the active profile's download directory
        // and matches the resource's SHA-256 token before unlinking from disk.
        final isOwnedPath = p.normalize(p.dirname(file.absolute.path)) ==
                p.normalize(p.absolute(expectedDirectory)) &&
            (basename == resourceToken ||
                basename.startsWith('$resourceToken.'));
        if (isOwnedPath && await file.exists()) {
          await file.delete();
        }
      }
      if (record?['type'] == 'quiz') {
        await dbHelper.removeDownloadedQuiz(resourceId, database: db);
      } else {
        await db.delete('downloads',
            where: 'resource_id = ?', whereArgs: [resourceId]);
      }
      ShareServer().markIndexDirty();
    } catch (e) {
      debugPrint('DownloadService: deleteDownload failed: $e');
    }
  }

  static Future<void> cleanStaleParts(Duration maxAge) async {
    try {
      final baseDir = await getApplicationDocumentsDirectory();
      final dir = Directory('${baseDir.path}/LuminaResources');
      if (!await dir.exists()) return;
      await for (final entity in dir.list(recursive: true)) {
        if (entity.path.endsWith('.part')) {
          final stat = await entity.stat();
          if (DateTime.now().difference(stat.modified) > maxAge) {
            await entity.delete();
          }
        }
      }
    } catch (_) {}
  }
}
