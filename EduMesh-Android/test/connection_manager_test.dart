import 'dart:async';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

import 'package:edumesh_android/core/network/connection_manager.dart';
import 'package:edumesh_android/core/network/connection_tier.dart';
import 'package:edumesh_android/core/network/p2p_transport.dart';
import 'package:edumesh_android/core/network/remote_credentials.dart';
import 'package:edumesh_android/core/network/rendezvous_client.dart';

const _credentials = RemoteCredentials(
  schoolId: 'LUMINA-12345678',
  deviceId: 'device-test',
  deviceKey: 'secret-test',
  rendezvousUrl: 'https://rendezvous.example',
);

class _FakeP2PTransport implements P2PTransport {
  _FakeP2PTransport({this.gate, this.result = true});

  final Completer<void>? gate;
  final bool result;
  int connectCalls = 0;
  int closeCalls = 0;
  bool alive = true;

  @override
  bool get isAlive => alive;

  @override
  Future<bool> connect() async {
    connectCalls++;
    if (gate != null) await gate!.future;
    return result;
  }

  @override
  Future<P2PResponse> request({
    required String method,
    required String path,
    String query = '',
    Map<String, String> headers = const {},
    String body = '',
  }) async =>
      const P2PResponse(status: 503, body: '{}');

  @override
  Future<void> close() async {
    closeCalls++;
  }
}

class _PingServer {
  _PingServer(this.server, this.gate) {
    server.listen((request) async {
      requests++;
      if (!firstRequest.isCompleted) firstRequest.complete();
      try {
        if (gate != null) await gate!.future;
        request.response.statusCode =
            healthy ? HttpStatus.ok : HttpStatus.serviceUnavailable;
        await request.response.close();
      } catch (_) {}
    });
  }

  final HttpServer server;
  final Completer<void>? gate;
  late final Completer<void> firstRequest = Completer<void>();
  bool healthy = true;
  int requests = 0;

  String get url => 'http://${server.address.address}:${server.port}';

  static Future<_PingServer> start({bool gated = false}) async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    return _PingServer(server, gated ? Completer<void>() : null);
  }

  Future<void> close() async {
    if (gate != null && !gate!.isCompleted) gate!.complete();
    await server.close(force: true);
  }
}

void main() {
  test('concurrent callers share one probe and offline retry is cached',
      () async {
    var now = DateTime(2026, 1, 1, 12);
    var gate = Completer<bool>();
    var localCalls = 0;
    final manager = ConnectionManager(
      localProbe: () {
        localCalls++;
        return gate.future;
      },
      credentialsLoader: () async => null,
      now: () => now,
    );

    final first = manager.ensureConnected();
    final second = manager.ensureConnected();
    gate.complete(false);
    expect(await first, ConnectionTier.offline);
    expect(await second, ConnectionTier.offline);
    expect(localCalls, 1);

    // A straggler request failing after the attempt must not erase the
    // offline retry window, and a burst stays on the cached result.
    manager.invalidate();
    for (var i = 0; i < 25; i++) {
      expect(await manager.ensureConnected(), ConnectionTier.offline);
    }
    expect(localCalls, 1);

    now = now.add(const Duration(seconds: 4));
    expect(await manager.ensureConnected(), ConnectionTier.offline);
    expect(localCalls, 1);

    now = now.add(const Duration(seconds: 2));
    gate = Completer<bool>();
    final retry = manager.ensureConnected();
    expect(localCalls, 2);
    gate.complete(false);
    expect(await retry, ConnectionTier.offline);
  });

  test('remote failover races endpoints and upgrades to P2P in background',
      () async {
    final tunnel = await _PingServer.start();
    final wan = await _PingServer.start(gated: true);
    addTearDown(() async {
      await wan.close();
      await tunnel.close();
    });
    var now = DateTime(2026, 1, 1, 12);
    final p2pGate = Completer<void>();
    final transport = _FakeP2PTransport(gate: p2pGate);
    var resolverCalls = 0;
    var p2pCreated = 0;
    final manager = ConnectionManager(
      localProbe: () async => false,
      credentialsLoader: () async => _credentials,
      endpointResolver: (_) async {
        resolverCalls++;
        return RemoteEndpoints(
          tunnelUrl: tunnel.url,
          wanUrl: wan.url,
          wanUsable: true,
        );
      },
      p2pFactory: (_, __) {
        p2pCreated++;
        return transport;
      },
      now: () => now,
    );

    final attempt = manager.ensureConnected();
    await tunnel.firstRequest.future;
    final tier = await attempt.timeout(const Duration(seconds: 1));
    expect(tier, ConnectionTier.tunnel);
    expect(manager.httpBaseUrl, tunnel.url);
    expect(p2pCreated, 1);
    expect(transport.connectCalls, 1);
    expect(manager.tier, ConnectionTier.tunnel);

    p2pGate.complete();
    await Future<void>.delayed(Duration.zero);
    expect(manager.tier, ConnectionTier.p2p);
    expect(manager.p2p, same(transport));

    now = now.add(const Duration(seconds: 31));
    expect(await manager.ensureConnected(), ConnectionTier.p2p);
    expect(resolverCalls, 1);
    expect(p2pCreated, 1);
    expect(transport.closeCalls, 0);
  });

  test('endpoint cache skips resolve and refreshes after the hub moves',
      () async {
    final oldTunnel = await _PingServer.start();
    final newTunnel = await _PingServer.start();
    addTearDown(() async {
      await oldTunnel.close();
      await newTunnel.close();
    });
    var now = DateTime(2026, 1, 1, 12);
    var resolverCalls = 0;
    final manager = ConnectionManager(
      localProbe: () async => false,
      credentialsLoader: () async => _credentials,
      endpointResolver: (_) async {
        resolverCalls++;
        return RemoteEndpoints(
          tunnelUrl: resolverCalls == 1 ? oldTunnel.url : newTunnel.url,
          wanUrl: null,
          wanUsable: false,
        );
      },
      p2pFactory: (_, __) => _FakeP2PTransport(result: false),
      now: () => now,
    );

    expect(await manager.ensureConnected(), ConnectionTier.tunnel);
    expect(manager.httpBaseUrl, oldTunnel.url);
    expect(resolverCalls, 1);

    now = now.add(const Duration(seconds: 31));
    expect(await manager.ensureConnected(), ConnectionTier.tunnel);
    await manager.debugPendingAttempt;
    expect(resolverCalls, 1);
    expect(oldTunnel.requests, 2);

    oldTunnel.healthy = false;
    now = now.add(const Duration(seconds: 31));
    expect(await manager.ensureConnected(), ConnectionTier.tunnel);
    await manager.debugPendingAttempt;
    expect(manager.httpBaseUrl, newTunnel.url);
    expect(resolverCalls, 2);
    expect(oldTunnel.requests, 3);
    expect(newTunnel.requests, 1);
  });

  test('failed P2P upgrades back off instead of retrying every refresh',
      () async {
    final tunnel = await _PingServer.start();
    addTearDown(tunnel.close);
    var now = DateTime(2026, 1, 1, 12);
    var p2pCreated = 0;
    final manager = ConnectionManager(
      localProbe: () async => false,
      credentialsLoader: () async => _credentials,
      endpointResolver: (_) async => RemoteEndpoints(
        tunnelUrl: tunnel.url,
        wanUrl: null,
        wanUsable: false,
      ),
      p2pFactory: (_, __) {
        p2pCreated++;
        return _FakeP2PTransport(result: false);
      },
      now: () => now,
    );

    expect(await manager.ensureConnected(), ConnectionTier.tunnel);
    await Future<void>.delayed(Duration.zero);
    expect(p2pCreated, 1);

    // 31s later: tunnel refresh runs, but the 60s P2P backoff still holds.
    now = now.add(const Duration(seconds: 31));
    await manager.ensureConnected();
    await manager.debugPendingAttempt;
    expect(p2pCreated, 1);

    // 62s after the first failure: one retry, then a 120s backoff.
    now = now.add(const Duration(seconds: 31));
    await manager.ensureConnected();
    await manager.debugPendingAttempt;
    await Future<void>.delayed(Duration.zero);
    expect(p2pCreated, 2);

    // A refresh inside the 120s backoff must not create another transport.
    now = now.add(const Duration(seconds: 31));
    await manager.ensureConnected();
    await manager.debugPendingAttempt;
    expect(p2pCreated, 2);

    // After the backoff expires the next refresh retries once.
    now = now.add(const Duration(seconds: 121));
    await manager.ensureConnected();
    await manager.debugPendingAttempt;
    await Future<void>.delayed(Duration.zero);
    expect(p2pCreated, 3);
  });
}
