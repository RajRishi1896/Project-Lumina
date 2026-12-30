import 'dart:convert';
import 'dart:io';

/// Endpoints the rendezvous Worker knows for one hub right now.
class RemoteEndpoints {
  const RemoteEndpoints({
    required this.tunnelUrl,
    required this.wanUrl,
    required this.wanUsable,
  });

  final String? tunnelUrl;
  final String? wanUrl;
  final bool wanUsable;

  /// Parses a Worker record, rejecting anything that is not a Quick Tunnel.
  static RemoteEndpoints? fromJson(Object? value) {
    if (value is! Map<String, dynamic>) return null;
    final tunnel = value['tunnel_url'];
    final proxy = value['proxy_url'];
    final wan = value['wan_url'];
    // The Worker's stable origin reaches the hub even before Cloudflare
    // publishes the newest trycloudflare.com hostname, so prefer it.
    final proxyUrl = proxy is String && _isStableProxy(proxy) ? proxy : null;
    final tunnelUrl = proxyUrl ??
        (tunnel is String && _isQuickTunnel(tunnel) ? tunnel : null);
    final wanUrl = wan is String && _isHttpUrl(wan) ? wan : null;
    if (tunnelUrl == null && wanUrl == null) return null;
    return RemoteEndpoints(
      tunnelUrl: tunnelUrl,
      wanUrl: wanUrl,
      wanUsable: value['wan_usable'] == true,
    );
  }

  static bool _isQuickTunnel(String value) {
    final uri = Uri.tryParse(value);
    return uri != null &&
        uri.scheme == 'https' &&
        uri.host.endsWith('.trycloudflare.com');
  }

  static bool _isStableProxy(String value) {
    final uri = Uri.tryParse(value);
    return uri != null &&
        uri.scheme == 'https' &&
        (uri.host.endsWith('.workers.dev') ||
            uri.host.endsWith('.trycloudflare.com'));
  }

  static bool _isHttpUrl(String value) {
    final uri = Uri.tryParse(value);
    return uri != null && (uri.scheme == 'https' || uri.scheme == 'http');
  }
}

/// Resolves a school ID to its current public endpoints.
class RendezvousClient {
  const RendezvousClient(this.baseUrl);

  final String baseUrl;
  static final RegExp _trailingSlashRe = RegExp(r'/+$');

  /// Returns null when the Worker has no live record or cannot be reached.
  ///
  /// [timeout] bounds the whole resolve rather than each socket step, so a
  /// stalled connection cannot multiply the wait. The default leaves a probe
  /// inside the connection manager's five-second attempt budget.
  Future<RemoteEndpoints?> resolve(
    String schoolId, {
    Duration timeout = const Duration(seconds: 4),
  }) async {
    final client = HttpClient()..connectionTimeout = timeout;
    try {
      return await _fetch(client, schoolId).timeout(timeout);
    } catch (_) {
      return null;
    } finally {
      client.close(force: true);
    }
  }

  Future<RemoteEndpoints?> _fetch(HttpClient client, String schoolId) async {
    final base = baseUrl.replaceFirst(_trailingSlashRe, '');
    final request = await client.getUrl(
      Uri.parse('$base/resolve/${Uri.encodeComponent(schoolId)}'),
    );
    final response = await request.close();
    final body = await response.transform(utf8.decoder).join();
    if (response.statusCode != 200) return null;
    return RemoteEndpoints.fromJson(jsonDecode(body));
  }
}
