import 'dart:async';
import 'dart:io';

import 'connection_tier.dart';
import 'p2p_transport.dart';
import 'remote_credentials.dart';
import 'rendezvous_client.dart';
import 'webrtc_transport.dart';

/// Chooses the cheapest transport that currently answers.
///
/// Order: classroom gateway first; remote HTTP endpoints are raced and the
/// first to answer carries requests; the WebRTC data channel upgrades the
/// route in the background so signaling never delays a request. A live route
/// stays usable while it refreshes: once the retry window expires the next
/// request returns immediately and re-evaluation runs in the background.
class ConnectionManager {
  ConnectionManager({
    required this.localProbe,
    P2PTransport Function(String httpBase, RemoteCredentials credentials)?
        p2pFactory,
    Future<RemoteCredentials?> Function()? credentialsLoader,
    Future<RemoteEndpoints?> Function(RemoteCredentials credentials)?
        endpointResolver,
    DateTime Function()? now,
    Duration connectDeadline = const Duration(seconds: 5),
    Duration localHeadStart = const Duration(milliseconds: 100),
    Duration probeTimeout = const Duration(seconds: 4),
  })  : _p2pFactory = p2pFactory ?? _defaultP2PFactory,
        _credentialsLoader = credentialsLoader ?? RemoteCredentials.load,
        _endpointResolver = endpointResolver ?? _defaultEndpointResolver,
        _now = now ?? DateTime.now,
        _connectDeadline = connectDeadline,
        _localHeadStart = localHeadStart,
        _probeTimeout = probeTimeout;

  final Future<bool> Function() localProbe;
  final P2PTransport Function(String httpBase, RemoteCredentials credentials)
      _p2pFactory;
  final Future<RemoteCredentials?> Function() _credentialsLoader;
  final Future<RemoteEndpoints?> Function(RemoteCredentials) _endpointResolver;
  final DateTime Function() _now;
  final Duration _connectDeadline;
  final Duration _localHeadStart;
  final Duration _probeTimeout;

  static const _retryWindow = Duration(seconds: 30);
  static const _offlineRetryWindow = Duration(seconds: 5);
  static const _localProbeTimeout = Duration(seconds: 3);
  static const _endpointCacheTtl = Duration(seconds: 120);
  static const _p2pRetryDelays = [
    Duration(seconds: 60),
    Duration(seconds: 120),
    Duration(seconds: 300),
  ];
  static final RegExp _trailingSlashRe = RegExp(r'/+$');
  static final DateTime _epoch = DateTime.fromMillisecondsSinceEpoch(0);

  ConnectionTier _tier = ConnectionTier.offline;
  String? _httpBaseUrl;
  RemoteCredentials? _credentials;
  bool _credentialsChecked = false;
  int _credentialsEpoch = 0;
  P2PTransport? _p2p;
  P2PTransport? _p2pPending;
  int _p2pFailures = 0;
  DateTime _p2pRetryAt = _epoch;
  String? _p2pLastBase;
  DateTime _lastAttempt = _epoch;
  Future<ConnectionTier>? _connecting;
  int _generation = 0;
  int _attemptId = 0;
  RemoteEndpoints? _cachedEndpoints;
  String? _cachedEndpointsKey;
  DateTime _cachedEndpointsAt = _epoch;
  final Map<String, HttpClient> _probeClients = {};

  /// Releases pooled probe connections and any live peer transport.
  void dispose() {
    for (final client in _probeClients.values) {
      client.close(force: true);
    }
    _probeClients.clear();
    _teardownP2P();
  }

  ConnectionTier get tier => _tier;

  /// Exposed for tests to await a background refresh deterministically.
  Future<ConnectionTier>? get debugPendingAttempt => _connecting;

  /// The HTTP endpoint that carries downloads even while P2P is active.
  ///
  /// Returns null whenever the current tier is not remote, so callers never
  /// build URLs or sign headers for a route that was just invalidated.
  String? get httpBaseUrl => _tier.isRemote ? _httpBaseUrl : null;

  RemoteCredentials? get credentials => _credentials;

  /// Whether a pairing exists, so any remote tier is possible at all.
  ///
  /// Unpaired phones can only use the LAN. Callers check this before running
  /// the tier probe, so an ordinary offline request fails fast instead of
  /// waiting on a rendezvous that cannot help.
  Future<bool> get hasRemoteCredentials async =>
      await _ensureCredentialsLoaded() != null;

  P2PTransport? get p2p =>
      _tier == ConnectionTier.p2p && _p2p?.isAlive == true ? _p2p : null;

  Future<RemoteCredentials?> _ensureCredentialsLoaded() async {
    if (_credentialsChecked) return _credentials;
    final epoch = _credentialsEpoch;
    final loaded = await _credentialsLoader();
    // A reload while the loader was in flight wins: storing the stale result
    // would pin an unpaired state after auto-pairing just saved one.
    if (epoch == _credentialsEpoch) {
      _credentials = loaded;
      _credentialsChecked = true;
    }
    return _credentials;
  }

  /// Re-reads storage after pairing saves a new device key.
  void reloadCredentials() {
    _credentialsEpoch++;
    _credentials = null;
    _credentialsChecked = false;
    _cachedEndpoints = null;
    _cachedEndpointsKey = null;
    invalidate(force: true);
  }

  /// Evaluates the tiers, at most once per retry window unless forced.
  ///
  /// Concurrent callers share one attempt, and an offline result is cached
  /// briefly so a burst of requests cannot fan out into probe storms. When a
  /// route already works, an expired retry window refreshes it in the
  /// background and returns that route immediately.
  Future<ConnectionTier> ensureConnected({bool force = false}) async {
    if (force) invalidate(force: true);
    if (_tier == ConnectionTier.p2p && _p2p?.isAlive != true) {
      invalidate();
    }
    final active = _connecting;
    if (active != null) {
      if (_tier == ConnectionTier.offline) return active;
      return _tier;
    }
    final now = _now();
    final window =
        _tier == ConnectionTier.offline ? _offlineRetryWindow : _retryWindow;
    if (_lastAttempt != _epoch && now.difference(_lastAttempt) < window) {
      return _tier;
    }
    final generation = _generation;
    final future = _connect(generation);
    _connecting = future;
    if (_tier != ConnectionTier.offline) {
      unawaited(future.whenComplete(() {
        if (identical(_connecting, future)) _connecting = null;
      }));
      return _tier;
    }
    try {
      return await future;
    } finally {
      if (identical(_connecting, future)) _connecting = null;
    }
  }

  Future<ConnectionTier> _connect(int generation) async {
    final attempt = ++_attemptId;
    bool live() => attempt == _attemptId && generation == _generation;
    var result = ConnectionTier.offline;
    try {
      result = await _attemptConnect(generation, live).timeout(
        _connectDeadline,
        onTimeout: () {
          if (live()) _setOffline();
          return _tier;
        },
      );
    } catch (_) {
      if (live()) _setOffline();
      result = _tier;
    } finally {
      if (generation == _generation) {
        // Measure the retry window from completion so a long failed probe does
        // not make the offline cache expire before the attempt even returns.
        _lastAttempt = _now();
        // Late results from a probe that lost the race or timed out must not
        // mutate the route chosen by this attempt.
        if (attempt == _attemptId) _attemptId++;
      }
    }
    return result;
  }

  Future<ConnectionTier> _attemptConnect(
    int generation,
    bool Function() live,
  ) async {
    final preserveP2P = _tier == ConnectionTier.p2p && _p2p?.isAlive == true;
    final local = _safeLocalProbe();
    if (preserveP2P) {
      final localOk = await local;
      if (!live() || !localOk) return _tier;
      return _applyLocal();
    }
    _teardownP2P();

    bool? fastLocal;
    try {
      fastLocal = await local.timeout(_localHeadStart);
    } on TimeoutException {
      fastLocal = null;
    }
    if (!live()) return _tier;
    if (fastLocal == true) return _applyLocal();
    if (fastLocal == false) {
      final route = await _remoteRoute(generation, live);
      if (!live()) return _tier;
      return route == null ? _setOffline() : _applyRemote(route, generation);
    }

    // The hub is not on this LAN (or is slow to answer). Start resolving the
    // remote route without waiting out the full local-probe timeout and let
    // the first tier that answers win.
    final remote = _remoteRoute(generation, live);
    final localRoute = local.then<_Route?>(
      (ok) => ok ? const _Route.local() : null,
    );
    final route = await _firstSuccess([localRoute, remote]);
    if (!live()) return _tier;
    if (route == null) return _setOffline();
    return route.isLocal
        ? _applyLocal()
        : _applyRemote(route, generation);
  }

  Future<_Route?> _remoteRoute(int generation, bool Function() live) async {
    try {
      final credentials = await _ensureCredentialsLoaded();
      if (!live() || credentials == null) return null;
      final cacheKey = '${credentials.rendezvousUrl}|${credentials.schoolId}';
      final cached = _cachedEndpointsFor(cacheKey);
      if (cached != null) {
        final tier = await _probeFirst(cached);
        if (!live()) return null;
        if (tier != null) {
          return _Route.remote(
            tier: tier,
            httpBase: _routeUrl(cached, tier),
            credentials: credentials,
          );
        }
      }
      // A cached endpoint can go stale when the hub restarts its tunnel.
      final fresh = await _endpointResolver(credentials);
      if (!live() || fresh == null) return null;
      _storeEndpoints(cacheKey, fresh);
      final tier = await _probeFirst(fresh);
      if (!live() || tier == null) return null;
      return _Route.remote(
        tier: tier,
        httpBase: _routeUrl(fresh, tier),
        credentials: credentials,
      );
    } catch (_) {
      return null;
    }
  }

  ConnectionTier _applyLocal() {
    _teardownP2P();
    _tier = ConnectionTier.local;
    _httpBaseUrl = null;
    _resetP2PBackoff();
    return _tier;
  }

  ConnectionTier _applyRemote(_Route route, int generation) {
    final httpBase = route.httpBase;
    final credentials = route.credentials;
    if (httpBase == null || credentials == null) return _setOffline();
    _httpBaseUrl = httpBase;
    // A background upgrade may have completed while this refresh was probing;
    // keep the live peer tier instead of downgrading it and spawning another.
    if (_tier == ConnectionTier.p2p && _p2p?.isAlive == true) return _tier;
    _tier = route.tier;
    _startP2PUpgrade(httpBase, credentials, generation);
    return _tier;
  }

  Future<bool> _safeLocalProbe() async {
    try {
      return await localProbe().timeout(_localProbeTimeout);
    } catch (_) {
      return false;
    }
  }

  static Future<_Route?> _firstSuccess(List<Future<_Route?>> futures) {
    final result = Completer<_Route?>();
    var pending = futures.length;
    if (pending == 0) return Future<_Route?>.value();
    for (final future in futures) {
      future.then((route) {
        if (route != null) {
          if (!result.isCompleted) result.complete(route);
          return;
        }
        pending--;
        if (pending == 0 && !result.isCompleted) result.complete(null);
      }, onError: (Object _) {
        pending--;
        if (pending == 0 && !result.isCompleted) result.complete(null);
      });
    }
    return result.future;
  }

  ConnectionTier _setOffline() {
    _tier = ConnectionTier.offline;
    _httpBaseUrl = null;
    return _tier;
  }

  /// Marks the current route unusable so the next request re-evaluates.
  ///
  /// Failures that arrive while already offline are ignored so a burst of
  /// in-flight requests cannot erase the short offline retry window. Pass
  /// [force] for explicit resets such as network changes or new credentials.
  void invalidate({bool force = false}) {
    if (!force && _tier == ConnectionTier.offline) return;
    _generation++;
    _tier = ConnectionTier.offline;
    _httpBaseUrl = null;
    _lastAttempt = _epoch;
    _connecting = null;
    if (force) {
      _p2pLastBase = null;
      _resetP2PBackoff();
    }
    _teardownP2P();
  }

  void _teardownP2P() {
    final existing = _p2p;
    _p2p = null;
    if (existing != null) unawaited(existing.close());
    final pending = _p2pPending;
    _p2pPending = null;
    if (pending != null) unawaited(pending.close());
  }

  bool _stale(int generation) => generation != _generation;

  void _resetP2PBackoff() {
    _p2pFailures = 0;
    _p2pRetryAt = _epoch;
  }

  void _startP2PUpgrade(
    String httpBase,
    RemoteCredentials credentials,
    int generation,
  ) {
    if (_p2p != null || _p2pPending != null) return;
    if (_p2pLastBase != httpBase) {
      _p2pLastBase = httpBase;
      _resetP2PBackoff();
    }
    if (_now().isBefore(_p2pRetryAt)) return;
    final P2PTransport transport;
    try {
      transport = _p2pFactory(httpBase, credentials);
    } catch (_) {
      _recordP2PFailure();
      return;
    }
    _p2pPending = transport;
    unawaited(_upgradeToP2P(transport, generation));
  }

  Future<void> _upgradeToP2P(P2PTransport transport, int generation) async {
    var connected = false;
    try {
      connected = await transport.connect();
    } catch (_) {
      connected = false;
    }
    final stillOwned = identical(_p2pPending, transport);
    if (stillOwned) _p2pPending = null;
    if (stillOwned && connected && !_stale(generation) && _tier.isRemote) {
      final previous = _p2p;
      _p2p = null;
      if (previous != null) unawaited(previous.close());
      _p2p = transport;
      _tier = ConnectionTier.p2p;
      _resetP2PBackoff();
      return;
    }
    if (stillOwned && !connected && !_stale(generation)) {
      _recordP2PFailure();
    }
    await transport.close();
  }

  void _recordP2PFailure() {
    _p2pFailures++;
    final index = _p2pFailures > _p2pRetryDelays.length
        ? _p2pRetryDelays.length - 1
        : _p2pFailures - 1;
    _p2pRetryAt = _now().add(_p2pRetryDelays[index]);
  }

  /// Races every advertised remote endpoint and resolves to the first answer.
  Future<ConnectionTier?> _probeFirst(RemoteEndpoints endpoints) async {
    final candidates = <(String, ConnectionTier)>[
      if (endpoints.wanUsable && endpoints.wanUrl != null)
        (endpoints.wanUrl!, ConnectionTier.wan),
      if (endpoints.tunnelUrl != null)
        (endpoints.tunnelUrl!, ConnectionTier.tunnel),
    ];
    if (candidates.isEmpty) return null;
    final winner = Completer<ConnectionTier?>();
    var pending = candidates.length;
    for (final (url, tier) in candidates) {
      unawaited(_probe(url).then((ok) {
        if (winner.isCompleted) return;
        if (ok) {
          winner.complete(tier);
          return;
        }
        pending--;
        if (pending == 0) winner.complete(null);
      }));
    }
    return winner.future;
  }

  static String _routeUrl(RemoteEndpoints endpoints, ConnectionTier tier) =>
      tier == ConnectionTier.wan
          ? endpoints.wanUrl!
          : endpoints.tunnelUrl!;

  RemoteEndpoints? _cachedEndpointsFor(String key) {
    final cached = _cachedEndpoints;
    if (cached == null || _cachedEndpointsKey != key) return null;
    if (_now().difference(_cachedEndpointsAt) > _endpointCacheTtl) {
      _cachedEndpoints = null;
      _cachedEndpointsKey = null;
      return null;
    }
    return cached;
  }

  void _storeEndpoints(String key, RemoteEndpoints endpoints) {
    _cachedEndpoints = endpoints;
    _cachedEndpointsKey = key;
    _cachedEndpointsAt = _now();
  }

  /// Reuses pooled keep-alive connections across probes to one origin.
  ///
  /// A timeout force-closes that origin's client and drops it from the map,
  /// so a stalled response cannot hold a socket or block later probes; the
  /// next probe gets a fresh client.
  Future<bool> _probe(String base) async {
    final origin = base.replaceFirst(_trailingSlashRe, '');
    final client = _probeClients.putIfAbsent(
      origin,
      () => HttpClient()
        ..connectionTimeout = _probeTimeout
        ..idleTimeout = const Duration(seconds: 30),
    );
    try {
      return await _probeOnce(client, origin).timeout(_probeTimeout);
    } catch (_) {
      if (identical(_probeClients[origin], client)) {
        _probeClients.remove(origin);
      }
      client.close(force: true);
      return false;
    }
  }

  Future<bool> _probeOnce(HttpClient client, String origin) async {
    final request = await client.getUrl(Uri.parse('$origin/ping'));
    final response = await request.close();
    await response.drain<void>();
    return response.statusCode == 200;
  }

  static Future<RemoteEndpoints?> _defaultEndpointResolver(
    RemoteCredentials credentials,
  ) =>
      RendezvousClient(credentials.rendezvousUrl).resolve(credentials.schoolId);

  static P2PTransport _defaultP2PFactory(
    String httpBase,
    RemoteCredentials credentials,
  ) =>
      WebRtcTransport(httpBase: httpBase, credentials: credentials);
}

class _Route {
  const _Route.local()
      : tier = ConnectionTier.local,
        httpBase = null,
        credentials = null;

  const _Route.remote({
    required this.tier,
    required String this.httpBase,
    required RemoteCredentials this.credentials,
  });

  final ConnectionTier tier;
  final String? httpBase;
  final RemoteCredentials? credentials;

  bool get isLocal => tier == ConnectionTier.local;
}
