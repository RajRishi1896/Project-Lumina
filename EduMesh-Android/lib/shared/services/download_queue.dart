import 'dart:async';
import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_background_service/flutter_background_service.dart';
import 'package:sqflite/sqflite.dart';
import 'package:wakelock_plus/wakelock_plus.dart';
import '../../core/services/activity_tracker.dart';
import '../../core/network/api_client.dart';
import '../../core/storage/db_helper.dart';
import 'download_service.dart';
import 'notification_service.dart';
import 'connectivity_service.dart';
import 'share_server.dart';

/// An item waiting to be downloaded by [DownloadQueue].
class _QueuedDownload {
  final String resourceId;
  final String url;
  final String fileName;
  final String title;
  final String subject;
  final String grade;
  final String type;
  final double mtime;

  /// Course-batch grouping: '' means ungrouped (legacy per-drain summary).
  final String groupId;
  final String groupTitle;
  final String profileStorageKey;
  final int sessionGeneration;

  /// Remaining retry attempts before the download is abandoned (max 5).
  int retries = 5;
  final Completer<void> cancelSignal = Completer<void>();

  _QueuedDownload(
    this.resourceId,
    this.url,
    this.fileName, {
    this.title = '',
    this.subject = '',
    this.grade = '',
    this.type = '',
    this.mtime = 0,
    this.groupId = '',
    this.groupTitle = '',
    required this.profileStorageKey,
    required this.sessionGeneration,
  });
}

/// Verdict for a finished download group: [complete] when every task
/// succeeded, [failed] when at least one task failed.
enum GroupVerdict { complete, failed }

/// Pure per-group progress tracker behind [DownloadQueue]'s course-batch
/// notifications: one verdict per group when its last task settles.
///
/// Totals grow via [add] while the group drains, so tasks enqueued mid-drain
/// delay the verdict instead of being orphaned. No I/O, no notifications:
/// the queue maps a returned verdict to [NotificationService].
class DownloadGroupTracker {
  final Map<String, _GroupProgress> _groups = {};

  /// Number of groups with outstanding tasks.
  int get pendingGroupCount => _groups.length;

  /// Registers one more task in [groupId]. First non-empty title wins.
  void add(String groupId, String title) {
    final g = _groups.putIfAbsent(groupId, () => _GroupProgress(title));
    g.total++;
    if (g.title.isEmpty && title.isNotEmpty) g.title = title;
  }

  /// Records one settled task. Returns `(verdict, title)` exactly once, when
  /// the group's last outstanding task settles; otherwise null.
  (GroupVerdict, String)? settle(String groupId, {required bool success}) {
    final g = _groups[groupId];
    if (g == null) return null;
    if (success) {
      g.done++;
    } else {
      g.failed++;
    }
    if (g.done + g.failed >= g.total) {
      _groups.remove(groupId);
      return (
        g.failed > 0 ? GroupVerdict.failed : GroupVerdict.complete,
        g.title
      );
    }
    return null;
  }

  /// Drops one unsettled task (user cancel). Returns a verdict when the
  /// remaining tasks have all settled, else null. A group left empty before
  /// anything settled is removed silently: nothing to report.
  (GroupVerdict, String)? discard(String groupId) {
    final g = _groups[groupId];
    if (g == null) return null;
    g.total--;
    if (g.total <= 0) {
      _groups.remove(groupId);
      return null;
    }
    if (g.done + g.failed >= g.total && g.done + g.failed > 0) {
      _groups.remove(groupId);
      return (
        g.failed > 0 ? GroupVerdict.failed : GroupVerdict.complete,
        g.title
      );
    }
    return null;
  }

  /// Drops all groups without verdicts (logout/profile switch).
  void clear() => _groups.clear();
}

class _GroupProgress {
  String title;
  int total = 0;
  int done = 0;
  int failed = 0;
  _GroupProgress(this.title);
}

/// Singleton queue that manages sequential file downloads with offline support.
///
/// When online, downloads are processed one at a time. When offline, items are
/// persisted to a pending-download table via [DownloadService] and flushed
/// automatically once connectivity is restored. Extends [ChangeNotifier] so
/// the UI can observe queue state changes.
class DownloadQueue extends ChangeNotifier {
  static final DownloadQueue _instance = DownloadQueue._internal();
  factory DownloadQueue() => _instance;
  DownloadQueue._internal();

  final List<_QueuedDownload> _queue = [];
  List<Map<String, dynamic>> _persistedSnapshot = [];
  final Map<String, Map<String, dynamic>> _pendingOverlay = {};
  String? _snapshotProfileStorageKey;
  int? _snapshotSessionGeneration;
  bool _snapshotLoaded = false;
  bool _processing = false;
  int _queueGeneration = 0;
  CancelToken? _activeCancelToken;
  _QueuedDownload? _activeTask;
  final Set<_QueuedDownload> _cancelledTasks = <_QueuedDownload>{};
  final Set<(int, String)> _enqueueReservations = <(int, String)>{};
  Completer<void>? _cancelCompleter;
  Future<void> _idleFuture = Future<void>.value();

  /// In-memory progress of grouped (course-batch) downloads.
  final DownloadGroupTracker _groups = DownloadGroupTracker();

  /// True when the queue halted because the hub went unreachable
  /// mid-download. Retries are preserved; the loop restarts on reconnect.
  bool _paused = false;

  /// Whether the queue is paused waiting for the hub to come back.
  bool get isPaused => _paused;

  bool _isCurrentProfile(int generation, String profileStorageKey) =>
      generation == ApiClient.sessionGeneration &&
      profileStorageKey == DBHelper().activeProfileStorageKey;

  bool _isSnapshotFor(int generation, String profileStorageKey) =>
      _snapshotSessionGeneration == generation &&
      _snapshotProfileStorageKey == profileStorageKey;

  void _prepareSnapshotFor(int generation, String profileStorageKey) {
    if (_isSnapshotFor(generation, profileStorageKey)) return;
    _persistedSnapshot = [];
    _pendingOverlay.clear();
    _snapshotLoaded = false;
    _snapshotProfileStorageKey = profileStorageKey;
    _snapshotSessionGeneration = generation;
  }

  List<Map<String, dynamic>> get _visiblePersistedRows {
    final generation = ApiClient.sessionGeneration;
    final profileStorageKey = DBHelper().activeProfileStorageKey;
    if (_snapshotSessionGeneration != generation ||
        _snapshotProfileStorageKey != profileStorageKey) {
      return const [];
    }
    final rows = <String, Map<String, dynamic>>{
      if (_snapshotLoaded)
        for (final row in _persistedSnapshot)
          if ((row['resource_id'] as String? ?? '').isNotEmpty)
            (row['resource_id'] as String): row,
      ..._pendingOverlay,
    };
    return rows.values.toList(growable: false);
  }

  /// Loads persisted queue labels for the active profile without starting work.
  /// The captured database and identity prevent a slow read from exposing a
  /// previous profile's queue after an account switch.
  Future<void> refreshPersistedQueue() async {
    final generation = ApiClient.sessionGeneration;
    final dbHelper = DBHelper();
    final profileStorageKey = dbHelper.activeProfileStorageKey;
    final dbFuture = dbHelper.database;
    final db = await dbFuture;
    if (!_isCurrentProfile(generation, profileStorageKey)) return;
    final rows = await db.query('pending_downloads', orderBy: 'added_at ASC');
    if (!_isCurrentProfile(generation, profileStorageKey)) return;
    _prepareSnapshotFor(generation, profileStorageKey);
    _persistedSnapshot = rows.toList();
    _snapshotLoaded = true;
    notifyListeners();
  }

  Future<void> _removePending(Database db, String resourceId,
      {required int generation, required String profileStorageKey}) async {
    await db.delete('pending_downloads',
        where: 'resource_id = ?', whereArgs: [resourceId]);
    if (!_isCurrentProfile(generation, profileStorageKey)) return;
    final currentSnapshot = _isSnapshotFor(generation, profileStorageKey);
    final snapshotLength = _persistedSnapshot.length;
    if (currentSnapshot) {
      _persistedSnapshot.removeWhere((row) => row['resource_id'] == resourceId);
    }
    final removedOverlay = currentSnapshot &&
        _pendingOverlay.remove(resourceId) != null;
    if (_persistedSnapshot.length != snapshotLength || removedOverlay) {
      notifyListeners();
    }
  }

  Future<void> _recordDownloaded(
      Database db, _QueuedDownload task, String path) async {
    await db.insert(
        'downloads',
        {
          'resource_id': task.resourceId,
          'local_path': path,
          'title': task.title,
          'subject': task.subject,
          'grade': task.grade,
          'type': task.type,
          'mtime': task.mtime,
          'downloaded_at': DateTime.now().millisecondsSinceEpoch,
        },
        conflictAlgorithm: ConflictAlgorithm.replace);
  }

  Future<bool> _settleCancelledTask(Database db, _QueuedDownload task) async {
    if (!_cancelledTasks.contains(task)) return false;
    await _removePending(db, task.resourceId,
        generation: task.sessionGeneration,
        profileStorageKey: task.profileStorageKey);
    _cancelledTasks.remove(task);
    _queue.removeWhere((candidate) => identical(candidate, task));
    if (task.groupId.isNotEmpty) _groups.discard(task.groupId);
    return true;
  }

  Set<String> get queuedIds => {
        ..._queue.map((d) => d.resourceId),
        ..._visiblePersistedRows
            .map((row) => row['resource_id'] as String? ?? '')
            .where((id) => id.isNotEmpty),
      };

  /// Titles of active and persisted queued items, keyed by resource ID.
  /// Empty when the caller enqueued without a title.
  Map<String, String> get queuedTitles => {
        for (final row in _visiblePersistedRows)
          if ((row['resource_id'] as String? ?? '').isNotEmpty)
            (row['resource_id'] as String): row['title'] as String? ?? '',
        for (final d in _queue) d.resourceId: d.title,
      };

  /// Drops in-memory work while retaining persisted pending downloads.
  ///
  /// Called on logout/profile switch so one student's pending downloads never
  /// run under another student's session.
  void clear() {
    _queueGeneration++;
    _persistedSnapshot = [];
    _pendingOverlay.clear();
    _snapshotProfileStorageKey = null;
    _snapshotSessionGeneration = null;
    _snapshotLoaded = false;
    _activeCancelToken?.cancel('Profile changed');
    final cancelSignal = _cancelCompleter;
    if (cancelSignal != null && !cancelSignal.isCompleted) {
      cancelSignal.complete();
    }
    _queue.clear();
    _cancelledTasks.clear();
    _groups.clear();
    _paused = false;
    // Best-effort cleanup: logout/profile switch must not leak the CPU
    // wakelock or leave the foreground service running between profiles.
    WakelockPlus.disable().ignore();
    unawaited(_stopBackgroundServiceIfIdle());
    notifyListeners();
  }

  /// Cancels queued work and waits until an in-flight request has settled.
  /// The outgoing profile's pending DB row is deliberately preserved.
  Future<void> clearAndWait() async {
    clear();
    await _idleFuture;
  }

  /// Cancels current work and removes the active profile's persisted queue.
  /// Profile changes during the wait leave the new profile's queue untouched.
  Future<void> cancelAll() async {
    final generation = ApiClient.sessionGeneration;
    final dbHelper = DBHelper();
    final profileStorageKey = dbHelper.activeProfileStorageKey;
    final dbFuture = dbHelper.database;
    final idle = _idleFuture;
    clear();
    await idle;
    if (generation != ApiClient.sessionGeneration ||
        profileStorageKey != dbHelper.activeProfileStorageKey) {
      return;
    }
    final db = await dbFuture;
    if (generation != ApiClient.sessionGeneration ||
        profileStorageKey != dbHelper.activeProfileStorageKey) {
      return;
    }
    await db.delete('pending_downloads');
    if (generation != ApiClient.sessionGeneration ||
        profileStorageKey != dbHelper.activeProfileStorageKey) {
      return;
    }
    _persistedSnapshot = [];
    _pendingOverlay.clear();
    _snapshotProfileStorageKey = profileStorageKey;
    _snapshotSessionGeneration = generation;
    _snapshotLoaded = true;
    notifyListeners();
  }

  /// Cancels a single queued download by resource ID.
  ///
  /// Cancels an active transfer or retry wait and removes its pending row.
  /// Other queued downloads continue.
  Future<void> cancel(String resourceId) async {
    final generation = ApiClient.sessionGeneration;
    final dbHelper = DBHelper();
    final profileStorageKey = dbHelper.activeProfileStorageKey;
    final activeTask = _activeTask;
    if (activeTask != null &&
        activeTask.resourceId == resourceId &&
        activeTask.sessionGeneration == generation) {
      _cancelledTasks.add(activeTask);
      if (!activeTask.cancelSignal.isCompleted) {
        activeTask.cancelSignal.complete();
      }
      _activeCancelToken?.cancel('Download cancelled');
      notifyListeners();
      return;
    }
    final db = await dbHelper.database;
    if (!_isCurrentProfile(generation, profileStorageKey)) return;
    _QueuedDownload? queuedTask;
    for (final task in _queue) {
      if (task.resourceId == resourceId &&
          task.sessionGeneration == generation) {
        queuedTask = task;
        break;
      }
    }
    await _removePending(db, resourceId,
        generation: generation, profileStorageKey: profileStorageKey);
    if (!_isCurrentProfile(generation, profileStorageKey)) return;
    if (queuedTask != null) {
      _queue.removeWhere((candidate) => identical(candidate, queuedTask));
    }
    final groupId = queuedTask?.groupId ?? '';
    if (groupId.isNotEmpty) {
      final verdict = _groups.discard(groupId);
      if (verdict != null) _notifyGroupVerdict(verdict);
    }
    notifyListeners();
    if (_queue.isEmpty && !_processing) {
      try {
        await WakelockPlus.disable();
      } catch (_) {}
      unawaited(_stopBackgroundServiceIfIdle());
    }
  }

  /// Restarts the loop after a pause (reconnect). No-op unless paused
  /// with work remaining. Needed because [enqueue] dedupes tasks already
  /// in memory, so a paused head would otherwise never resume.
  void resumeIfPaused() {
    if (!_paused || _processing || _queue.isEmpty) return;
    unawaited(_processNext());
  }

  /// The resource ID currently being downloaded, or `null` if idle.
  String? get active =>
      _processing && _queue.isNotEmpty ? _queue.first.resourceId : null;

  bool contains(String id) => _queue.any((d) => d.resourceId == id);

  /// Adds a download to the queue.
  ///
  /// The item is always persisted to the pending-download table so an in-flight
  /// queue survives an app restart. When online it is also processed
  /// immediately; when offline it is left for [ConnectivityService] to re-queue
  /// on reconnect. Rows whose resource is already recorded as downloaded are
  /// dropped instead of being re-downloaded. Duplicate [resourceId] values are
  /// ignored.
  ///
  /// A non-empty [groupId] batches the task into a course download: grouped
  /// tasks post no individual notification and instead contribute to one
  /// group verdict ([NotificationService.showDownloadComplete] with
  /// [groupTitle] when all succeed, `showDownloadFailed` otherwise) once the
  /// group's last task settles. '' keeps the legacy ungrouped behavior.
  Future<void> enqueue(
    String resourceId,
    String url,
    String fileName, {
    String title = '',
    String subject = '',
    String grade = '',
    String type = '',
    double mtime = 0,
    String groupId = '',
    String groupTitle = '',
  }) async {
    final generation = ApiClient.sessionGeneration;
    final dbHelper = DBHelper();
    final profileStorageKey = dbHelper.activeProfileStorageKey;
    final dbFuture = dbHelper.database;
    final reservation = (generation, resourceId);
    if (_queue.any((d) =>
            d.resourceId == resourceId && d.sessionGeneration == generation) ||
        !_enqueueReservations.add(reservation)) {
      return;
    }
    try {
      final db = await dbFuture;
      if (generation != ApiClient.sessionGeneration) return;
      final downloaded = (await db.query('downloads',
              columns: ['resource_id'],
              where: 'resource_id = ?',
              whereArgs: [resourceId],
              limit: 1))
          .isNotEmpty;
      if (generation != ApiClient.sessionGeneration) return;
      if (downloaded) {
        await _removePending(db, resourceId,
            generation: generation, profileStorageKey: profileStorageKey);
        return;
      }
      if (generation != ApiClient.sessionGeneration) return;
      final pendingRow = <String, dynamic>{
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
          };
      await db.insert('pending_downloads', pendingRow,
          conflictAlgorithm: ConflictAlgorithm.replace);
      if (!_isCurrentProfile(generation, profileStorageKey)) return;
      _prepareSnapshotFor(generation, profileStorageKey);
      _pendingOverlay[resourceId] = pendingRow;
      if (ConnectivityService().isOnline) {
        if (groupId.isNotEmpty) _groups.add(groupId, groupTitle);
        _queue.add(_QueuedDownload(resourceId, url, fileName,
            title: title,
            subject: subject,
            grade: grade,
            type: type,
            mtime: mtime,
            groupId: groupId,
            groupTitle: groupTitle,
            profileStorageKey: profileStorageKey,
            sessionGeneration: generation));
        notifyListeners();
        if (!_processing) unawaited(_processNext());
      } else {
        notifyListeners();
      }
    } finally {
      _enqueueReservations.remove(reservation);
    }
  }

  /// Drains the queue sequentially.
  ///
  /// [_processing] is set synchronously before any await so two rapid
  /// enqueues can never both pass the `!_processing` check and spawn
  /// duplicate loops.
  Future<void> _processNext() async {
    if (_processing) return;
    _processing = true;
    final idleCompleter = Completer<void>();
    _idleFuture = idleCompleter.future;
    final runCancelSignal = Completer<void>();
    _cancelCompleter = runCancelSignal;
    final runQueueGeneration = _queueGeneration;
    final runSessionGeneration = ApiClient.sessionGeneration;
    _paused = false;
    final service = FlutterBackgroundService();
    try {
      try {
        await WakelockPlus.enable();
      } catch (_) {}
      try {
        final isRunning = await service.isRunning();
        if (!isRunning) await service.startService();
      } catch (_) {
        // ponytail: background service is best-effort; download still works in foreground
      }

      int completedCount = 0;
      int failedCount = 0;
      int groupedCompleted = 0;
      String lastCompletedTitle = '';

      while (_queue.isNotEmpty &&
          runQueueGeneration == _queueGeneration &&
          runSessionGeneration == ApiClient.sessionGeneration) {
        final task = _queue.first;
        if (task.sessionGeneration != runSessionGeneration) break;
        _activeTask = task;
        String? path;
        final cancelToken = CancelToken();
        _activeCancelToken = cancelToken;
        final taskDb = await DBHelper().database;
        if (runQueueGeneration != _queueGeneration ||
            runSessionGeneration != ApiClient.sessionGeneration) {
          break;
        }
        if (await _settleCancelledTask(taskDb, task)) {
          _activeCancelToken = null;
          _activeTask = null;
          notifyListeners();
          continue;
        }
        try {
          // Reset the isolate-side percent: a finished download leaves 100%
          // displayed while this one sits at 0.
          try {
            service.invoke('progress', {'percent': 0});
          } catch (_) {}
          // downloadFile (not downloadAndTrack) so the error type survives for
          // permanent-failure classification; tracking is replicated below.
          final file = await DownloadService().downloadFile(
            task.url,
            task.fileName,
            resourceId: task.resourceId,
            profileStorageKey: task.profileStorageKey,
            cancelToken: cancelToken,
            sessionGeneration: runSessionGeneration,
            onProgress: (received, total) {
              // The foreground-service notification is the single progress
              // indicator: forward the percent to the background isolate instead
              // of posting a second per-download notification.
              if (total > 0 &&
                  _progressThrottle.elapsed >=
                      const Duration(milliseconds: 500)) {
                _progressThrottle.reset();
                try {
                  service
                      .invoke('progress', {'percent': received * 100 ~/ total});
                } catch (_) {}
              }
            },
          );
          final downloadedPath = file?.path;
          if (downloadedPath != null &&
              runQueueGeneration == _queueGeneration &&
              runSessionGeneration == ApiClient.sessionGeneration &&
              !_cancelledTasks.contains(task)) {
            await _recordDownloaded(taskDb, task, downloadedPath);
            ShareServer().markIndexDirty();
            path = downloadedPath;
          }
          _lastErrorIsPermanent = false;
        } catch (e) {
          if (runQueueGeneration != _queueGeneration ||
              runSessionGeneration != ApiClient.sessionGeneration) {
            break;
          }
          _lastErrorIsPermanent = _isPermanentFailure(e);
          path = null;
          // Hub went away mid-download: pause instead of burning retries.
          // The task stays queued (and persisted) and resumes from its
          // .part offset on reconnect via Range. Permanent failures and
          // reachable-hub errors keep the existing retry/drop path below.
          if (!_lastErrorIsPermanent && !_cancelledTasks.contains(task)) {
            final unreachable = await _hubUnreachable();
            if (unreachable &&
                runQueueGeneration == _queueGeneration &&
                runSessionGeneration == ApiClient.sessionGeneration &&
                !_cancelledTasks.contains(task)) {
              _paused = true;
              notifyListeners();
              break;
            }
          }
        }
        if (runQueueGeneration != _queueGeneration ||
            runSessionGeneration != ApiClient.sessionGeneration) {
          break;
        }
        if (await _settleCancelledTask(taskDb, task)) {
          _activeCancelToken = null;
          _activeTask = null;
          notifyListeners();
          continue;
        }
        _activeCancelToken = null;
        if (path != null) {
          try {
            await _removePending(taskDb, task.resourceId,
                generation: runSessionGeneration,
                profileStorageKey: task.profileStorageKey);
          } catch (_) {}
          _queue.removeWhere((candidate) => identical(candidate, task));
          if (task.groupId.isEmpty) {
            completedCount++;
            lastCompletedTitle = task.title;
          } else {
            groupedCompleted++;
            final verdict = _groups.settle(task.groupId, success: true);
            if (verdict != null) _notifyGroupVerdict(verdict);
          }
        } else if (task.retries > 0 && !_lastErrorIsPermanent) {
          task.retries--;
          debugPrint(
              'DownloadQueue: retrying ${task.resourceId} (${task.retries} attempts left)');
          final retryCount = 5 - task.retries;
          final delay =
              Future<void>.delayed(Duration(seconds: 3 * (1 << retryCount)));
          await Future.any<void>([
            delay,
            task.cancelSignal.future,
            runCancelSignal.future,
          ]);
          continue; // same task stays at the head
        } else {
          try {
            await _removePending(taskDb, task.resourceId,
                generation: runSessionGeneration,
                profileStorageKey: task.profileStorageKey);
          } catch (_) {}
          _queue.removeWhere((candidate) => identical(candidate, task));
          if (task.groupId.isEmpty) {
            failedCount++;
          } else {
            final verdict = _groups.settle(task.groupId, success: false);
            if (verdict != null) _notifyGroupVerdict(verdict);
          }
        }
        notifyListeners();
        _activeTask = null;
      }

      _activeCancelToken = null;
      final ownsRun = runQueueGeneration == _queueGeneration &&
          runSessionGeneration == ApiClient.sessionGeneration;
      // Single summary notification instead of per-item (ungrouped tasks only;
      // grouped tasks already produced exactly one verdict notification each).
      if (ownsRun && (completedCount > 0 || failedCount > 0)) {
        final msg = completedCount == 1
            ? lastCompletedTitle
            : completedCount > 1
                ? '$completedCount downloads complete'
                : '';
        if (msg.isNotEmpty) {
          unawaited(NotificationService()
              .showDownloadComplete(msg)
              .catchError((_) {}));
        }
        if (completedCount + groupedCompleted > 0) {
          final totalCompleted = completedCount + groupedCompleted;
          final activityMeta = completedCount == 1 && groupedCompleted == 0
              ? lastCompletedTitle
              : '$totalCompleted resources downloaded';
          unawaited(ActivityTracker()
              .logAction('download',
                  metadata: activityMeta,
                  sessionGeneration: runSessionGeneration)
              .catchError((_) {}));
        }
        if (failedCount > 0) {
          unawaited(NotificationService()
              .showDownloadFailed(
                  '$failedCount download${failedCount > 1 ? 's' : ''} failed')
              .catchError((_) {}));
        }
      } else if (ownsRun && groupedCompleted > 0) {
        unawaited(ActivityTracker()
            .logAction('download',
                metadata: '$groupedCompleted resources downloaded',
                sessionGeneration: runSessionGeneration)
            .catchError((_) {}));
      }
    } finally {
      _activeCancelToken = null;
      _activeTask = null;
      _cancelledTasks.clear();
      try {
        await WakelockPlus.disable();
      } catch (_) {}
      _processing = false;
      _cancelCompleter = null;
      if (!idleCompleter.isCompleted) idleCompleter.complete();
      try {
        notifyListeners();
      } finally {
        unawaited(_stopBackgroundServiceIfIdle());
      }
    }
  }

  bool _lastErrorIsPermanent = false;

  /// Posts the single notification for a finished download group: complete
  /// when every task succeeded, failed otherwise. Reuses the existing
  /// per-download notification strings with the group (course) title.
  void _notifyGroupVerdict((GroupVerdict, String) fired) {
    final (verdict, title) = fired;
    if (verdict == GroupVerdict.complete) {
      unawaited(
          NotificationService().showDownloadComplete(title).catchError((_) {}));
    } else {
      unawaited(
          NotificationService().showDownloadFailed(title).catchError((_) {}));
    }
  }

  /// Whether the hub is currently unreachable (short ping, not the
  /// possibly-stale cached connectivity flag, which can lag ~30s).
  Future<bool> _hubUnreachable() async {
    try {
      return !await ConnectivityService()
          .ping(timeout: const Duration(seconds: 3));
    } catch (_) {
      return true;
    }
  }

  final Stopwatch _progressThrottle = Stopwatch()..start();

  /// Whether [error] can never succeed on retry: missing/forbidden resource,
  /// a range-resume the server rejected, empty response body, or full storage.
  /// Only network and unknown errors go through the retry loop.
  bool _isPermanentFailure(Object error) {
    return error is DownloadError &&
        switch (error.code) {
          DownloadErrorCode.notFound ||
          DownloadErrorCode.forbidden ||
          DownloadErrorCode.rangeNotSupported ||
          DownloadErrorCode.storageFull ||
          DownloadErrorCode.emptyResponse ||
          DownloadErrorCode.cancelled ||
          DownloadErrorCode.staleSession =>
            true,
          _ => false,
        };
  }

  Future<void> _stopBackgroundServiceIfIdle() async {
    if (_queue.isNotEmpty || _processing) return;
    try {
      final service = FlutterBackgroundService();
      // Retry: invoke('stop') can reach the isolate before its on('stop')
      // listener registers when a download fails right after start.
      for (var attempt = 0; attempt < 3; attempt++) {
        if (!await service.isRunning()) return;
        service.invoke('stop');
        await Future.delayed(const Duration(seconds: 3));
      }
    } catch (_) {
      // ponytail: best-effort stop; service may not have started
    }
  }
}
