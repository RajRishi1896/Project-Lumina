import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';

import 'package:edumesh_android/core/network/hub_discovery.dart';

/// Avahi response to a PTR query for _http._tcp.local from the live hub:
/// PTR EduMeshHub._http._tcp.local, SRV -> projectlumina.local:8000,
/// AAAA 2406:7400:9d:d9e5:3ed8:7fb:5a46:e5e3, A 192.168.0.47.
const _avahiResponseHex =
    '123484000001000500000000055f68747470045f746370056c6f63616c00000c0001'
    'c00c000c00010000000a000d0a4564754d657368487562c00cc02e00100001000000'
    '0a000100c02e002100010000000a0016000000001f400d70726f6a6563746c756d696e'
    '61c017c05a001c00010000000a001024067400009dd9e53ed807fb5a46e5e3c05a0001'
    '00010000000a0004c0a8002f';

Uint8List _hexBytes(String hex) {
  final bytes = <int>[];
  for (var i = 0; i < hex.length; i += 2) {
    bytes.add(int.parse(hex.substring(i, i + 2), radix: 16));
  }
  return Uint8List.fromList(bytes);
}

void main() {
  test('mDNS parser reads the IPv4 hub address from compressed names', () {
    expect(parseMdnsHubHosts(_hexBytes(_avahiResponseHex)), ['192.168.0.47']);
  });

  test('selectHubAddresses prefers global IPv4 and ignores IPv6/link-local',
      () {
    expect(
      selectHubAddresses([
        InternetAddress('fe80::1', type: InternetAddressType.IPv6),
        InternetAddress('2406:7400::1', type: InternetAddressType.IPv6),
        InternetAddress('169.254.10.5'),
        InternetAddress('192.168.0.47'),
        InternetAddress('192.168.0.47'),
        InternetAddress('10.42.0.1'),
      ]),
      ['192.168.0.47', '10.42.0.1'],
    );
  });

  test('mDNS parser rejects malformed packets', () {
    expect(parseMdnsHubHosts(Uint8List(0)), isEmpty);
    expect(parseMdnsHubHosts(Uint8List.fromList([1, 2, 3])), isEmpty);
  });

  test('UDP beacon parser accepts only hub discovery replies', () {
    expect(
      isHubBeaconReply(utf8.encode('{"lumina_hub":1,"https_port":8000}')),
      isTrue,
    );
    expect(isHubBeaconReply(utf8.encode('{"lumina_hub":0}')), isFalse);
    expect(isHubBeaconReply(utf8.encode('not json')), isFalse);
    expect(isHubBeaconReply(const [0xff, 0xfe]), isFalse);
  });

  test('UDP broadcast discovery receives a hub beacon on loopback', () async {
    final server = await RawDatagramSocket.bind(
      InternetAddress.loopbackIPv4,
      kHubDiscoveryPort,
    );
    server.listen((event) {
      if (event != RawSocketEvent.read) return;
      final datagram = server.receive();
      if (datagram == null) return;
      if (utf8.decode(datagram.data) == kHubDiscoveryProbe) {
        server.send(
          utf8.encode('{"lumina_hub":1,"https_port":8000}'),
          datagram.address,
          datagram.port,
        );
      }
    });
    try {
      final hosts = await discoverHubHostsViaUdpBroadcast(
        timeout: const Duration(milliseconds: 800),
        localAddresses: [InternetAddress.loopbackIPv4],
        targets: [InternetAddress.loopbackIPv4],
      );
      expect(hosts, ['127.0.0.1']);
    } finally {
      server.close();
    }
  });

  test('discovery race prefers mDNS on router LAN and gateway on hotspot', () async {
    final gate = Completer<String?>();
    final router = await firstReachableHost([
      gate.future,
      Future.value('https://192.168.0.47:8000'),
    ]);
    expect(router, 'https://192.168.0.47:8000');
    expect(await firstReachableHost([
      Future<String?>.value(),
      Future.value('https://10.42.0.1:8000'),
    ]), 'https://10.42.0.1:8000');
    expect(await firstReachableHost([
      Future<String?>.value(),
      Future<String?>.error(StateError('offline')),
    ]), isNull);
    if (!gate.isCompleted) gate.complete(null);
  });
}
