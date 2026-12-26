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
/// route in the background so signaling never delays a request. Concurrent
/// callers share one attempt, and an offline result is cached briefly so a
/// burst of requests cannot fan out into probe storms.
class ConnectionManager {
  ConnectionManager({
    required this.localProbe,
    P2PTransport Function(String httpBase, RemoteCredentials credentials)?
        p2pFactory,
    Future<RemoteCredentials?> Function()? credentialsLoader,
    Future<RemoteEndpoints?> Function(RemoteCredentials credentials)?
        endpointResolver,
    DateTime Function()? now,
  })  : _p2pFactory = p2pFactory ?? _defaultP2PFactory,
        _credentialsLoader = credentialsLoader ?? RemoteCredentials.load,
        _endpointResolver = endpointResolver ?? _defaultEndpointResolver,
        _now = now ?? DateTime.now;

  final Future<bool> Function() localProbe;
  final P2PTransport Function(String httpBase, RemoteCredentials credentials)
      _p2pFactory;
  final Future<RemoteCredentials?> Function() _credentialsLoader;
  final Future<RemoteEndpoints?> Function(RemoteCredentials) _endpointResolver;
  final DateTime Function() _now;

  static const _retryWindow = Duration(seconds: 30);
  static const _offlineRetryWindow = Duration(seconds: 5);
  static const _probeTimeout = Duration(seconds: 4);
  static const _endpointCacheTtl = Duration(seconds: 120);
  static final RegExp _trailingSlashRe = RegExp(r'/+$');
  static final DateTime _epoch = DateTime.fromMillisecondsSinceEpoch(0);

  ConnectionTier _tier = ConnectionTier.offline;
  String? _httpBaseUrl;
  RemoteCredentials? _credentials;
  bool _credentialsChecked = false;
  int _credentialsEpoch = 0;
  P2PTransport? _p2p;
  P2PTransport? _p2pPending;
  DateTime _lastAttempt = _epoch;
  Future<ConnectionTier>? _connecting;
  int _generation = 0;
  RemoteEndpoints? _cachedEndpoints;
  String? _cachedEndpointsKey;
  DateTime _cachedEndpointsAt = _epoch;

  ConnectionTier get tier => _tier;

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
  /// Concurrent callers await the same in-flight attempt. A failed attempt
  /// is remembered briefly instead of re-probing for every waiting request.
  Future<ConnectionTier> ensureConnected({bool force = false}) async {
    if (force) invalidate(force: true);
    final active = _connecting;
    if (active != null) return active;
    final now = _now();
    final window =
        _tier == ConnectionTier.offline ? _offlineRetryWindow : _retryWindow;
    if (_lastAttempt != _epoch && now.difference(_lastAttempt) < window) {
      return _tier;
    }
    final generation = _generation;
    final future = _connect(generation);
    _connecting = future;
    try {
      return await future;
    } finally {
      if (identical(_connecting, future)) _connecting = null;
    }
  }

  Future<ConnectionTier> _connect(int generation) async {
    try {
      return await _attemptConnect(generation);
    } finally {
      // Measure the retry window from completion so a long failed probe does
      // not make the offline cache expire before the attempt even returns.
      if (!_stale(generation)) _lastAttempt = _now();
    }
  }

  Future<ConnectionTier> _attemptConnect(int generation) async {
    if (await _safeLocalProbe()) {
      if (_stale(generation)) return _tier;
      _teardownP2P();
      _tier = ConnectionTier.local;
      _httpBaseUrl = null;
      return _tier;
    }
    if (_stale(generation)) return _tier;

    // Keep a live peer channel; a channel that has closed falls through to a
    // fresh remote evaluation instead of pinning dead requests to P2P.
    if (_tier == ConnectionTier.p2p && _p2p != null && _p2p!.isAlive) {
      return _tier;
    }
    _teardownP2P();

    final credentials = await _ensureCredentialsLoaded();
    if (_stale(generation)) return _tier;
    if (credentials == null) return _setOffline();

    final cacheKey = '${credentials.rendezvousUrl}|${credentials.schoolId}';
    var endpoints = _cachedEndpointsFor(cacheKey);
    final fromCache = endpoints != null;
    if (endpoints == null) {
      endpoints = await _endpointResolver(credentials);
      if (_stale(generation)) return _tier;
      if (endpoints == null) return _setOffline();
      _storeEndpoints(cacheKey, endpoints);
    }

    var tier = await _probeFirst(endpoints);
    if (_stale(generation)) return _tier;
    if (tier == null && fromCache) {
      // A cached endpoint can go stale when the hub restarts its tunnel.
      final fresh = await _endpointResolver(credentials);
      if (_stale(generation)) return _tier;
      if (fresh != null) {
        _storeEndpoints(cacheKey, fresh);
        endpoints = fresh;
        tier = await _probeFirst(fresh);
        if (_stale(generation)) return _tier;
      }
    }
    if (tier == null) return _setOffline();

    // A background upgrade may have completed while this refresh was probing;
    // keep the live peer tier instead of downgrading it and spawning another.
    if (_tier == ConnectionTier.p2p && _p2p != null) return _tier;

    _httpBaseUrl =
        tier == ConnectionTier.wan ? endpoints.wanUrl : endpoints.tunnelUrl;
    _tier = tier;
    _startP2PUpgrade(_httpBaseUrl!, credentials, generation);
    return _tier;
  }

  Future<bool> _safeLocalProbe() async {
    try {
      return await localProbe();
    } catch (_) {
      return false;
    }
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

  void _startP2PUpgrade(
    String httpBase,
    RemoteCredentials credentials,
    int generation,
  ) {
    if (_p2p != null || _p2pPending != null) return;
    final P2PTransport transport;
    try {
      transport = _p2pFactory(httpBase, credentials);
    } catch (_) {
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
      return;
    }
    await transport.close();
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

  static Future<bool> _probe(String base) async {
    final client = HttpClient()..connectionTimeout = _probeTimeout;
    try {
      return await _probeOnce(client, base).timeout(_probeTimeout);
    } catch (_) {
      return false;
    } finally {
      client.close(force: true);
    }
  }

  static Future<bool> _probeOnce(HttpClient client, String base) async {
    final origin = base.replaceFirst(_trailingSlashRe, '');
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
