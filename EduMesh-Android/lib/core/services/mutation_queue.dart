import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:dio/dio.dart';
import 'package:sqflite/sqflite.dart';
import '../network/api_client.dart';
import '../storage/db_helper.dart';
import '../../shared/services/connectivity_service.dart';

/// A singleton queue that persists server mutations for offline resilience.
///
/// When online, mutations are executed immediately via [ApiClient]. When
/// offline, they are persisted to the `pending_mutations` SQLite table and
/// flushed automatically once connectivity is restored via [flush].
class MutationQueue {
  static final MutationQueue _instance = MutationQueue._internal();
  factory MutationQueue() => _instance;
  MutationQueue._internal();

  /// Retry cap that lets queued quiz results survive extended hub outages.
  static const int _maxRetries = 10;

  /// Enqueues a mutation to be sent to the server.
  ///
  /// If online, executes immediately via [ApiClient] and returns the
  /// response data (or null when the method produces no body). On network
  /// or HTTP failure, or offline, persists to `pending_mutations` for
  /// later retry or rejection handling and returns null.
  Future<dynamic> enqueue(String endpoint,
      {required String method,
      required Map<String, dynamic> body,
      int? sessionGeneration}) async {
    final generation = sessionGeneration ?? ApiClient.sessionGeneration;
    if (generation != ApiClient.sessionGeneration) return null;
    if (ConnectivityService().isOnline) {
      try {
        final result =
            await _executeMutation(endpoint, method, body, generation);
        if (generation != ApiClient.sessionGeneration) return null;
        return result;
      } on DioException {
        // Transport or HTTP failure: persist for bounded replay.
      }
    }
    // The request started under a different identity. Do not enqueue its
    // failed result into the newly active profile's database.
    if (generation != ApiClient.sessionGeneration) return null;
    final db = await DBHelper().database;
    if (generation != ApiClient.sessionGeneration) return null;
    await db.insert('pending_mutations', {
      'endpoint': endpoint,
      'method': method,
      'body': jsonEncode(body),
      'created_at': DateTime.now().millisecondsSinceEpoch,
      'retries': 0,
    });
    return null;
  }

  /// Persists a mutation and related local state before sending.
  ///
  /// [prepareBody] runs in the captured profile's transaction; null skips enqueueing.
  /// [flush] sends the exact stored body. The endpoint must support safe replay.
  Future<void> enqueuePersistFirst(
    String endpoint, {
    required String method,
    required Database database,
    required int sessionGeneration,
    required Future<Map<String, dynamic>?> Function(DatabaseExecutor txn)
        prepareBody,
  }) async {
    final body = await database.transaction((txn) async {
      final prepared = await prepareBody(txn);
      if (prepared == null) return null;
      final encodedBody = jsonEncode(prepared);
      final existing = await txn.query(
        'pending_mutations',
        columns: ['id'],
        where: 'endpoint = ? AND method = ? AND body = ?',
        whereArgs: [endpoint, method, encodedBody],
        limit: 1,
      );
      if (existing.isEmpty) {
        await txn.insert('pending_mutations', {
          'endpoint': endpoint,
          'method': method,
          'body': encodedBody,
          'created_at': DateTime.now().millisecondsSinceEpoch,
          'retries': 0,
        });
      }
      return prepared;
    });

    if (body == null ||
        sessionGeneration != ApiClient.sessionGeneration ||
        !ConnectivityService().isOnline) {
      return;
    }
    await flush();
  }

  int? _flushingGeneration;
  Future<void>? _flushFuture;

  /// Flushes all pending mutations from the database.
  ///
  /// Reads mutations ordered by [id] ASC and executes them sequentially to
  /// avoid overwhelming the server. Successful mutations are removed from the
  /// DB. Mutations that have exceeded [_maxRetries] are dropped and logged.
  Future<void> flush() async {
    final generation = ApiClient.sessionGeneration;
    final activeFlush = _flushFuture;
    if (activeFlush != null) {
      if (_flushingGeneration == generation) return activeFlush;
      await activeFlush.catchError((_) {});
      if (generation != ApiClient.sessionGeneration) return;
      return flush();
    }
    _flushingGeneration = generation;
    late final Future<void> flushFuture;
    flushFuture = _flushOnce(generation).whenComplete(() {
      if (!identical(_flushFuture, flushFuture)) return;
      _flushingGeneration = null;
      _flushFuture = null;
    });
    _flushFuture = flushFuture;
    return flushFuture;
  }

  Future<void> _flushOnce(int gen) async {
    // Use one database handle and session generation for this pass.
    final db = await DBHelper().database;
    if (ApiClient.sessionGeneration != gen) return;
    final rows = await db.query('pending_mutations', orderBy: 'id ASC');
    if (ApiClient.sessionGeneration != gen) return;
    for (final row in rows) {
      // Profile switched mid-flush: the remaining rows belong to the new
      // profile's account and must not execute under this flush. Stop; the
      // next flush (under the right token) picks them up.
      if (ApiClient.sessionGeneration != gen) return;
      final id = row['id'] as int;
      final endpoint = row['endpoint'] as String;
      final method = row['method'] as String;
      try {
        final body = jsonDecode(row['body'] as String) as Map<String, dynamic>;
        await _executeMutation(endpoint, method, body, gen);
        if (ApiClient.sessionGeneration != gen) return;
        await db.delete('pending_mutations', where: 'id = ?', whereArgs: [id]);
      } on DioException catch (e) {
        if (ApiClient.sessionGeneration != gen) return;
        // Hub unreachable: leave this row and the tail for the next flush
        // instead of burning a timeout per remaining row out of order.
        if (e.type == DioExceptionType.connectionTimeout ||
            e.type == DioExceptionType.connectionError) {
          return;
        }
        // Permanent rejection (4xx bad response): retrying can never
        // succeed. Drop immediately.
        final status = e.response?.statusCode ?? 0;
        if (e.type == DioExceptionType.badResponse &&
            status >= 400 &&
            status < 500) {
          debugPrint(
              'MutationQueue: dropping mutation $id ($endpoint): HTTP $status rejected permanently');
          await db
              .delete('pending_mutations', where: 'id = ?', whereArgs: [id]);
          continue;
        }
        final retries = (row['retries'] as int) + 1;
        if (retries >= _maxRetries) {
          debugPrint(
              'MutationQueue: dropping mutation $id ($endpoint) after $_maxRetries retries');
          await db
              .delete('pending_mutations', where: 'id = ?', whereArgs: [id]);
        } else {
          await db.update('pending_mutations', {'retries': retries},
              where: 'id = ?', whereArgs: [id]);
        }
      } catch (e) {
        if (ApiClient.sessionGeneration != gen) return;
        debugPrint(
            'MutationQueue: unexpected error flushing mutation $id ($endpoint): $e');
        // Non-Dio errors are permanent (e.g. bad JSON, missing field). Remove
        // to prevent infinite retry loop.
        await db.delete('pending_mutations', where: 'id = ?', whereArgs: [id]);
      }
    }
  }

  /// Executes one mutation and returns the response data for body-bearing
  /// methods, or null when the method has no response body to consume.
  Future<dynamic> _executeMutation(String endpoint, String method,
      Map<String, dynamic> body, int sessionGeneration) async {
    switch (method.toUpperCase()) {
      case 'POST':
        final response = await ApiClient.post(endpoint,
            data: body, sessionGeneration: sessionGeneration);
        return response.data;
      case 'PUT':
        final response = await ApiClient.put(endpoint,
            data: body, sessionGeneration: sessionGeneration);
        return response.data;
      default:
        throw ArgumentError('Unsupported HTTP method: $method');
    }
  }
}
