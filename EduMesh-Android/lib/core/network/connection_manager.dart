import 'dart:async';
import 'dart:io';

import 'connection_tier.dart';
import 'p2p_transport.dart';
import 'remote_credentials.dart';
import 'rendezvous_client.dart';
import 'webrtc_transport.dart';

/// Chooses the cheapest transport that currently answers.
///
/// Order: classroom gateway, WebRTC data channel, direct WAN, Cloudflare
/// tunnel. Signaling for the peer channel needs an HTTP path, so the hub's
/// advertised WAN or tunnel endpoint is probed first; if the channel cannot
/// open, that same endpoint remains the HTTP route instead of failing.
class ConnectionManager {
  ConnectionManager({
    required this.localProbe,
    P2PTransport Function(String httpBase, RemoteCredentials credentials)?
        p2pFactory,
  }) : _p2pFactory = p2pFactory ?? _defaultP2PFactory;

  final Future<bool> Function() localProbe;
  final P2PTransport Function(String httpBase, RemoteCredentials credentials)
      _p2pFactory;

  static const _retryWindow = Duration(seconds: 30);
  static const _probeTimeout = Duration(seconds: 5);

  ConnectionTier _tier = ConnectionTier.offline;
  String? _httpBaseUrl;
  RemoteCredentials? _credentials;
  bool _credentialsChecked = false;
  P2PTransport? _p2p;
  DateTime _lastAttempt = DateTime.fromMillisecondsSinceEpoch(0);
  bool _busy = false;

  ConnectionTier get tier => _tier;

  /// The HTTP endpoint that carries downloads even while P2P is active.
  String? get httpBaseUrl => _httpBaseUrl;

  RemoteCredentials? get credentials => _credentials;

  /// Whether a pairing exists, so any remote tier is possible at all.
  ///
  /// Unpaired phones can only use the LAN. Callers check this before running
  /// the tier probe, so an ordinary offline request fails fast instead of
  /// waiting on a rendezvous that cannot help.
  Future<bool> get hasRemoteCredentials async {
    if (!_credentialsChecked) {
      _credentials = await RemoteCredentials.load();
      _credentialsChecked = true;
    }
    return _credentials != null;
  }

  P2PTransport? get p2p => _tier == ConnectionTier.p2p ? _p2p : null;

  /// Re-reads storage after pairing saves a new device key.
  void reloadCredentials() {
    _credentials = null;
    _credentialsChecked = false;
    invalidate();
  }

  /// Evaluates the tiers, at most once per retry window unless forced.
  Future<ConnectionTier> ensureConnected({bool force = false}) async {
    if (force) invalidate();
    final now = DateTime.now();
    if (_tier != ConnectionTier.offline &&
        now.difference(_lastAttempt) < _retryWindow) {
      return _tier;
    }
    if (_busy) return _tier;
    _busy = true;
    try {
      _lastAttempt = now;
      _teardownP2P();

      if (await localProbe()) {
        _tier = ConnectionTier.local;
        _httpBaseUrl = null;
        return _tier;
      }

      _credentials ??= await RemoteCredentials.load();
      _credentialsChecked = true;
      final credentials = _credentials;
      if (credentials == null) return _setOffline();

      final endpoints =
          await RendezvousClient(credentials.rendezvousUrl).resolve(credentials.schoolId);
      if (endpoints == null) return _setOffline();

      final wan = endpoints.wanUsable ? endpoints.wanUrl : null;
      final wanOk = wan != null && await _probe(wan);
      final tunnelOk =
          endpoints.tunnelUrl != null && await _probe(endpoints.tunnelUrl!);
      final httpBase = wanOk ? wan : (tunnelOk ? endpoints.tunnelUrl : null);
      _httpBaseUrl = httpBase;

      if (httpBase != null) {
        final transport = _p2pFactory(httpBase, credentials);
        try {
          if (await transport.connect()) {
            _p2p = transport;
            _tier = ConnectionTier.p2p;
            return _tier;
          }
        } catch (_) {}
        await transport.close();
      }

      if (wanOk) {
        _tier = ConnectionTier.wan;
        return _tier;
      }
      if (tunnelOk) {
        _tier = ConnectionTier.tunnel;
        return _tier;
      }
      return _setOffline();
    } finally {
      _busy = false;
    }
  }

  ConnectionTier _setOffline() {
    _tier = ConnectionTier.offline;
    _httpBaseUrl = null;
    return _tier;
  }

  /// Marks the current route unusable so the next request re-evaluates.
  void invalidate() {
    _tier = ConnectionTier.offline;
    _lastAttempt = DateTime.fromMillisecondsSinceEpoch(0);
    _teardownP2P();
  }

  void _teardownP2P() {
    final existing = _p2p;
    _p2p = null;
    if (existing != null) unawaited(existing.close());
  }

  static Future<bool> _probe(String base) async {
    final client = HttpClient()..connectionTimeout = _probeTimeout;
    try {
      final request = await client
          .getUrl(Uri.parse('${base.replaceFirst(RegExp(r'/+$'), '')}/ping'))
          .timeout(_probeTimeout);
      final response = await request.close().timeout(_probeTimeout);
      await response.drain<void>();
      return response.statusCode == 200;
    } catch (_) {
      return false;
    } finally {
      client.close(force: true);
    }
  }

  static P2PTransport _defaultP2PFactory(
    String httpBase,
    RemoteCredentials credentials,
  ) =>
      WebRtcTransport(httpBase: httpBase, credentials: credentials);
}
