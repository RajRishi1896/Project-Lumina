import 'package:flutter_test/flutter_test.dart';
import 'package:edumesh_android/core/network/rendezvous_client.dart';

void main() {
  test('prefers stable Worker proxy over quick tunnel host', () {
    final endpoints = RemoteEndpoints.fromJson({
      'tunnel_url': 'https://fresh-name.trycloudflare.com',
      'proxy_url': 'https://lumina-rendezvous.example.workers.dev',
      'wan_url': null,
      'wan_usable': false,
    });
    expect(
      endpoints?.tunnelUrl,
      'https://lumina-rendezvous.example.workers.dev',
    );
  });

}
