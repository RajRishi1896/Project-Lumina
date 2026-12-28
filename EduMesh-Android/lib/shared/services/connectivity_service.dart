import 'dart:async';
import 'package:flutter/foundation.dart';
import 'package:dio/dio.dart';
import 'package:connectivity_plus/connectivity_plus.dart';
import '../../core/network/api_client.dart';
import '../../core/storage/db_helper.dart';
import '../../core/services/mutation_queue.dart';
import '../../core/services/catalog_service.dart';
import 'download_queue.dart';

/// Singleton service that monitors network connectivity to the Lumina hub.
///
/// Uses [connectivity_plus] for platform-level connectivity events.
/// Extends [ChangeNotifier] so widgets can listen for online/offline transitions.
class ConnectivityService extends ChangeNotifier {
  static final ConnectivityService _instance = ConnectivityService._internal();
  factory ConnectivityService() => _instance;
  ConnectivityService._internal();

  // Fail-open: assume online until the first FAILED ping proves otherwise.
  // Starting at false left taps dead for the first seconds after launch even
  // though catalog loads via Dio succeeded.
  bool _online = true;
  int _checkSeq = 0;
  bool _startupFlushed = false;
  int _offlineFailures = 0;
  bool _started = false;
  StreamSubscription<List<ConnectivityResult>>? _platformSub;
  Timer? _heartbeat;
  static const String _pingPath = '/ping';
  static const Duration _onlineInterval = Duration(seconds: 30);
  static const Duration _initialOfflineInterval = Duration(seconds: 30);
  static const Duration _maxOfflineInterval = Duration(minutes: 5);

  /// Whether the server is currently reachable (both platform and HTTP).
  bool get isOnline => _online;

  /// Whether connectivity monitoring has been started by the app lifecycle.
  bool get isStarted => _heartbeat != null || _platformSub != null;

  /// Delay before the next heartbeat after [offlineFailures] failed checks.
  ///
  /// Online checks stay at 30 seconds. Offline checks back off from 30
  /// seconds to five minutes; a platform network event wakes the monitor
  /// immediately, so the longer tail does not delay real reconnects.
  static Duration heartbeatDelay({
    required bool online,
    required int offlineFailures,
  }) {
    if (online) return _onlineInterval;
    var delay = _initialOfflineInterval;
    for (var i = 1; i < offlineFailures && delay < _maxOfflineInterval; i++) {
      delay *= 2;
    }
    return delay > _maxOfflineInterval ? _maxOfflineInterval : delay;
  }

  /// Starts connectivity monitoring with platform listeners.
  void start() {
    _platformSub?.cancel();
    _heartbeat?.cancel();
    _started = true;
    _offlineFailures = 0;

    _platformSub = Connectivity().onConnectivityChanged.listen((results) {
      final hasConnection = results.any((r) => r != ConnectivityResult.none);
      if (hasConnection) {
        _offlineFailures = 0;
        ApiClient.forceReconnect();
        _checkNow();
      } else {
        _setOffline();
      }
    });

    _checkNow();
  }

  void _setOffline() {
    _checkSeq++;
    final wasOnline = _online;
    _online = false;
    if (_online != wasOnline) {
      notifyListeners();
    }
    _scheduleNext();
  }

  void _scheduleNext() {
    if (!_started) return;
    _heartbeat?.cancel();
    final delay = heartbeatDelay(
      online: _online,
      offlineFailures: _offlineFailures,
    );
    _heartbeat = Timer(delay, () {
      _heartbeat = null;
      _checkNow();
    });
  }

  Future<void> _checkNow() async {
    _heartbeat?.cancel();
    _heartbeat = null;
    final mySeq = ++_checkSeq;
    final wasOnline = _online;
    try {
      // Use the tiered client, not the pinned LAN Dio: a paired device must
      // look online when only the tunnel answers.
      await ApiClient.get(
        _pingPath,
        connectTimeout: const Duration(seconds: 4),
        receiveTimeout: const Duration(seconds: 4),
      );
      if (mySeq != _checkSeq) return;
      _online = true;
      _offlineFailures = 0;
      if (!_startupFlushed) {
        // Cold start while already online: no offline->online transition
        // will ever fire (because _online starts true), so flush the
        // queued mutations and pending downloads once, right after the
        // first confirmed ping.
        _startupFlushed = true;
        unawaited(_flushPending());
      }
    } catch (_) {
      if (mySeq != _checkSeq) return;
      _online = false;
      _offlineFailures++;
      // A cached hub address may have gone stale after the hub moved. Retry
      // one discovery pass and, if the address changed, ping the new hub now
      // instead of waiting another offline backoff interval.
      final previousBase = ApiClient.baseUrl;
      await ApiClient.maybeReResolve(force: true);
      if (mySeq != _checkSeq) return;
      if (ApiClient.baseUrl != previousBase) {
        _offlineFailures = 0;
        unawaited(_checkNow());
        return;
      }
    }
    if (_online != wasOnline) {
      notifyListeners();
      if (_online) {
        unawaited(_flushPending());
      }
    }
    if (mySeq == _checkSeq) _scheduleNext();
  }

  Future<void> _flushPending() async {
    final generation = ApiClient.sessionGeneration;
    final items = await DBHelper().getAllPendingDownloads();
    if (items.isNotEmpty) {
      for (final item in items) {
        if (ApiClient.sessionGeneration != generation) return;
        try {
          await DownloadQueue().enqueue(
            item['resource_id'] as String,
            item['url'] as String,
            item['file_name'] as String,
            title: item['title'] as String? ?? '',
            subject: item['subject'] as String? ?? '',
            grade: item['grade'] as String? ?? '',
            type: item['type'] as String? ?? '',
            mtime: (item['mtime'] as num?)?.toDouble() ?? 0,
            groupId: item['group_id'] as String? ?? '',
            groupTitle: item['group_title'] as String? ?? '',
          );
        } catch (_) {}
      }
    }
    if (ApiClient.sessionGeneration != generation) return;
    // A hub outage pauses the loop with the head task still in memory;
    // enqueue dedupes it, so restart explicitly to resume from .part.
    DownloadQueue().resumeIfPaused();
    try {
      await MutationQueue().flush();
    } catch (_) {}
    try {
      await CatalogService().syncCatalog();
    } catch (_) {}
    try {
      await CatalogService().syncSimilarCourses();
    } catch (_) {}
  }

  /// Reloads profile-owned pending work after an identity switch while the
  /// hub is already reachable. Connectivity callbacks may not fire because
  /// the network itself did not change.
  Future<void> refreshProfile() async {
    if (isStarted && _online) await _flushPending();
  }

  /// Rechecks the hub immediately and resets the offline backoff.
  ///
  /// Called when the login page opens or the app resumes, so a hub that came
  /// back on the same WiFi does not stay "Waiting for Hub..." for five minutes.
  Future<void> refreshNow() async {
    if (!_started) return;
    _offlineFailures = 0;
    ApiClient.forceReconnect();
    await _checkNow();
  }

  /// Pings the server's `/ping` endpoint and returns whether it responded with 2xx.
  Future<bool> ping({Duration timeout = const Duration(seconds: 10)}) async {
    final cancelToken = CancelToken();
    try {
      await ApiClient.ensureInitialized();
      final resp = await ApiClient.get(_pingPath, cancelToken: cancelToken)
          .timeout(timeout);
      return resp.statusCode != null &&
          resp.statusCode! >= 200 &&
          resp.statusCode! < 300;
    } on DioException catch (e) {
      if (e.type == DioExceptionType.cancel) return false;
      return false;
    } on TimeoutException catch (_) {
      cancelToken.cancel('Timeout');
      return false;
    } catch (_) {
      return false;
    }
  }
}
