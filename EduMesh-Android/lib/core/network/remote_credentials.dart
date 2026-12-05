import 'dart:convert';
import 'dart:math';

import 'package:crypto/crypto.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';

/// Per-device credentials issued by `/remote/pair`.
///
/// The key signs one request at a time: method, path, query, timestamp, and
/// nonce are covered, so a captured token cannot be replayed against another
/// route or after five minutes. The key itself never leaves the device.
class RemoteCredentials {
  const RemoteCredentials({
    required this.schoolId,
    required this.deviceId,
    required this.deviceKey,
    required this.rendezvousUrl,
  });

  final String schoolId;
  final String deviceId;
  final String deviceKey;
  final String rendezvousUrl;

  static const _storage = FlutterSecureStorage();
  static const _schoolKey = 'lumina_remote_school_id';
  static const _deviceKeyKey = 'lumina_remote_device_id';
  static const _signingKey = 'lumina_remote_device_key';
  static const _rendezvousKey = 'lumina_remote_rendezvous';

  static final Random _random = Random.secure();

  /// Reads stored credentials, or returns null when this device never paired.
  static Future<RemoteCredentials?> load() async {
    final schoolId = await _storage.read(key: _schoolKey);
    final deviceId = await _storage.read(key: _deviceKeyKey);
    final deviceKey = await _storage.read(key: _signingKey);
    final rendezvousUrl = await _storage.read(key: _rendezvousKey);
    if (schoolId == null ||
        deviceId == null ||
        deviceKey == null ||
        rendezvousUrl == null ||
        schoolId.isEmpty ||
        deviceId.isEmpty ||
        deviceKey.isEmpty ||
        rendezvousUrl.isEmpty) {
      return null;
    }
    return RemoteCredentials(
      schoolId: schoolId,
      deviceId: deviceId,
      deviceKey: deviceKey,
      rendezvousUrl: rendezvousUrl,
    );
  }

  /// Persists credentials returned by the hub.
  Future<void> save() async {
    await _storage.write(key: _schoolKey, value: schoolId);
    await _storage.write(key: _deviceKeyKey, value: deviceId);
    await _storage.write(key: _signingKey, value: deviceKey);
    await _storage.write(key: _rendezvousKey, value: rendezvousUrl);
  }

  /// Removes this device's pairing.
  static Future<void> clear() async {
    await _storage.delete(key: _schoolKey);
    await _storage.delete(key: _deviceKeyKey);
    await _storage.delete(key: _signingKey);
    await _storage.delete(key: _rendezvousKey);
  }

  /// Signs one request as `v1.<device>.<ts>.<nonce>.<hmac>`.
  String sign(String method, String path, {String query = ''}) {
    final timestamp = DateTime.now().millisecondsSinceEpoch ~/ 1000;
    final nonce = base64Url
        .encode(List<int>.generate(9, (_) => _random.nextInt(256)))
        .replaceAll('=', '');
    final message = [
      deviceId,
      '$timestamp',
      nonce,
      method.toUpperCase(),
      path,
      query,
    ].join('\n');
    final digest = Hmac(sha256, utf8.encode(deviceKey))
        .convert(utf8.encode(message));
    final signature = base64Url.encode(digest.bytes).replaceAll('=', '');
    return 'v1.$deviceId.$timestamp.$nonce.$signature';
  }

  /// Signs a request from a parsed URI.
  ///
  /// The server compares against ASGI's decoded path, while [Uri.path] keeps
  /// percent-encoding. Signing the encoded form rejects files whose names
  /// contain spaces or other escaped characters.
  String signUri(String method, Uri uri) =>
      sign(method, Uri.decodeComponent(uri.path), query: uri.query);
}
