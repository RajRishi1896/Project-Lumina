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
    final wan = value['wan_url'];
    final tunnelUrl = tunnel is String && _isQuickTunnel(tunnel) ? tunnel : null;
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

  static bool _isHttpUrl(String value) {
    final uri = Uri.tryParse(value);
    return uri != null && (uri.scheme == 'https' || uri.scheme == 'http');
  }
}

/// Resolves a school ID to its current public endpoints.
class RendezvousClient {
  const RendezvousClient(this.baseUrl);

  final String baseUrl;

  /// Returns null when the Worker has no live record or cannot be reached.
  Future<RemoteEndpoints?> resolve(
    String schoolId, {
    Duration timeout = const Duration(seconds: 6),
  }) async {
    final client = HttpClient()..connectionTimeout = timeout;
    try {
      final request = await client
          .getUrl(Uri.parse(
              '${baseUrl.replaceAll(RegExp(r'/+$'), '')}/resolve/${Uri.encodeComponent(schoolId)}'))
          .timeout(timeout);
      final response = await request.close().timeout(timeout);
      final body = await response
          .transform(utf8.decoder)
          .join()
          .timeout(timeout);
      if (response.statusCode != 200) return null;
      return RemoteEndpoints.fromJson(jsonDecode(body));
    } catch (_) {
      return null;
    } finally {
      client.close(force: true);
    }
  }
}
