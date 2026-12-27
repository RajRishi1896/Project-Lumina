import 'dart:io';

import 'package:edumesh_android/core/network/api_client.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('mDNS discovery picks global IPv4 and ignores IPv6 records', () {
    expect(
      ApiClient.selectHubAddress([
        InternetAddress('fe80::1', type: InternetAddressType.IPv6),
        InternetAddress('2406:7400::1', type: InternetAddressType.IPv6),
        InternetAddress('192.168.0.47'),
      ]),
      '192.168.0.47',
    );
    expect(
      ApiClient.selectHubAddress([
        InternetAddress('fe80::1', type: InternetAddressType.IPv6),
        InternetAddress('2406:7400::1', type: InternetAddressType.IPv6),
      ]),
      isNull,
    );
  });
}
