import 'dart:async';
import 'dart:io';

import 'package:edumesh_android/core/network/api_client.dart';
import 'package:edumesh_android/core/network/hub_discovery.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('CA probe tolerates a slow hub on loaded WiFi (1.5s response)',
      () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 8080);
    final serving = () async {
      await for (final request in server) {
        await Future<void>.delayed(const Duration(milliseconds: 1500));
        request.response
          ..statusCode = 200
          ..headers.contentType = ContentType.text
          ..write('-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n');
        await request.response.close();
      }
    }();
    try {
      final url = await ApiClient.probeHubHostForTesting('127.0.0.1');
      expect(url, 'https://127.0.0.1:8000');
    } finally {
      await server.close(force: true);
      unawaited(serving.catchError((_) {}));
    }
  });

  test('falls through to broadcast and LAN scan when mDNS hosts fail probe',
      () async {
    final probed = <String>[];
    final url = await discoverReachableHubInOrder(
      mdns: () async => ['192.168.11.122'],
      broadcast: () async => ['192.168.11.123'],
      lanScan: () async => ['192.168.22.200'],
      probe: (host) async {
        probed.add(host);
        return host == '192.168.22.200' ? 'https://$host:8000' : null;
      },
    );
    expect(url, 'https://192.168.22.200:8000');
    expect(probed, ['192.168.11.122', '192.168.11.123', '192.168.22.200']);
  });

  test('uses a broadcast-discovered hub when mDNS finds nothing', () async {
    final url = await discoverReachableHubInOrder(
      mdns: () async => const [],
      broadcast: () async => ['192.168.11.122'],
      lanScan: () async => const [],
      probe: (host) async => host == '192.168.11.122' ? 'https://$host:8000' : null,
    );
    expect(url, 'https://192.168.11.122:8000');
  });

  test('uses mDNS host directly without falling through', () async {
    var scanCalled = false;
    final url = await discoverReachableHubInOrder(
      mdns: () async => ['192.168.11.122'],
      broadcast: () async => const [],
      lanScan: () async {
        scanCalled = true;
        return const [];
      },
      probe: (host) async => 'https://$host:8000',
    );
    expect(url, 'https://192.168.11.122:8000');
    expect(scanCalled, isFalse);
  });
}
