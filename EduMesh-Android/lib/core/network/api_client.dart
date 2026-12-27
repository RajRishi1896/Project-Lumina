import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:dio/dio.dart';
import 'package:dio/io.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:multicast_dns/multicast_dns.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../../features/auth/data/auth_service.dart';
import 'connection_manager.dart';
import 'connection_tier.dart';
import 'p2p_adapter.dart';
import 'remote_credentials.dart';

/// A singleton HTTP client wrapper around [Dio] that handles server discovery,
/// trust-on-first-use of the hub certificate, token-based authentication, and
/// automatic retry on 401 responses.
class ApiClient {
  static const String _defaultDomain = 'https://127.0.0.1:8000';

  /// Standard Android hotspot gateway IP — last-resort fallback when mDNS
  /// and loopback discovery both fail (typical when phone connects to hub WiFi).
  static const String _gatewayFallback = 'https://10.42.0.1:8000';
  // ponytail: compiled once; fileBaseUrl is called per URL construction.
  static final RegExp _apiSuffixRe = RegExp(r'/api/?$');
  static String _baseUrl = _defaultDomain;
  static bool _initialized = false;
  static Completer<void>? _initCompleter;
  static final Map<int, Completer<void>> _refreshCompleters = {};
  static Completer<void>? _resolveCompleter;
  static DateTime _lastResolveAttempt = DateTime.fromMillisecondsSinceEpoch(0);
  static const _resolveRetryWindow = Duration(seconds: 30);

  /// Plaintext captive-portal probe listener on the hub. Only two things ever
  /// use it: the OS portal checks and the one-time CA fetch below.
  static const int _probePort = 8080;
  static const String _caPath = '/tls/hub-ca.crt';
  static const FlutterSecureStorage _secureStorage = FlutterSecureStorage();
  static const MethodChannel _nativeHubTrustChannel =
      MethodChannel('com.edumesh.android/hub_tls');
  static SecurityContext? _securityContext;
  static String? _pinnedHost;

  /// Why the hub certificate is unusable, or null when it is pinned. Requests
  /// are rejected while this is set: the app never falls back to plaintext.
  static String? certificateError;

  /// Callback invoked when a token refresh fails and the user must be logged out.
  static void Function()? onForceLogout;

  /// Clears local credentials after an unrecoverable 401.
  ///
  /// Local cleanup avoids another network request and retains profile data.
  static Future<void> _forceLogoutLocal(int expectedGeneration) async {
    if (AuthService.sessionGeneration != expectedGeneration) return;
    try {
      final loggedOut = await AuthService()
          .logoutLocal(expectedGeneration: expectedGeneration);
      if (loggedOut) onForceLogout?.call();
    } catch (_) {}
  }

  /// Monotonic session-generation counter from [AuthService]: bumped on
  /// every logout/profile switch. Background services snapshot it at start
  /// and re-check before writing per-profile data.
  static int get sessionGeneration => AuthService.sessionGeneration;

  static final Dio _dio = _createDio(pinned: true);
  static final Dio _remoteDio = _createDio(remote: true);
  static final Dio _p2pDio = _createDio()
    ..httpClientAdapter = P2PAdapter(() => _connection.p2p);

  /// Tiered transport selection shared by every request helper.
  static final ConnectionManager _connection =
      ConnectionManager(localProbe: _probeLocalHub);

  static Dio _createDio({bool pinned = false, bool remote = false}) {
    final dio = Dio(BaseOptions(
      baseUrl: _baseUrl,
      connectTimeout: const Duration(seconds: 15),
      receiveTimeout: const Duration(seconds: 30),
      sendTimeout: const Duration(seconds: 15),
      extra: {'lumina_pinned': pinned, 'lumina_remote': remote},
    ));
    dio.interceptors.add(InterceptorsWrapper(
      onRequest: (options, handler) {
        // Fail closed on the LAN path: without a pinned CA there is no way to
        // authenticate the hub. Tunnel requests use platform trust instead.
        final pinError = certificateError;
        if (options.extra['lumina_pinned'] == true && pinError != null) {
          handler.reject(DioException(
            requestOptions: options,
            type: DioExceptionType.connectionError,
            error: 'Hub certificate unavailable: $pinError',
          ));
          return;
        }
        if (options.extra['lumina_remote'] == true) {
          final credentials = _connection.credentials;
          if (credentials != null && _connection.tier.isRemote) {
            options.headers['X-Lumina-School-Token'] =
                credentials.signUri(options.method, options.uri);
          }
        }
        final currentGeneration = AuthService.sessionGeneration;
        final requestGeneration = options.extra['lumina_gen'] as int?;
        if (requestGeneration != null &&
            requestGeneration != currentGeneration) {
          handler.reject(DioException(
            requestOptions: options,
            type: DioExceptionType.cancel,
            error: 'stale session generation',
          ));
          return;
        }
        options.extra['lumina_gen'] = requestGeneration ?? currentGeneration;
        handler.next(options);
      },
      onError: (error, handler) async {
        if (error.requestOptions.extra['lumina_probe'] != true &&
            (error.type == DioExceptionType.connectionError ||
                error.type == DioExceptionType.connectionTimeout ||
                error.type == DioExceptionType.receiveTimeout ||
                error.error is HandshakeException)) {
          // The next request re-evaluates the tier order instead of staying
          // pinned to a route that just died. Internal probes report their
          // result to ConnectionManager, so they must not invalidate the
          // attempt that is still evaluating the next tier.
          _connection.invalidate();
        }
        // A handshake failure means the hub presents a certificate our pinned
        // CA did not sign: the hub was re-provisioned. Refuse rather than
        // trusting the new certificate silently.
        if (error.error is HandshakeException) {
          handler.reject(DioException(
            requestOptions: error.requestOptions,
            type: DioExceptionType.connectionError,
            error: 'The hub certificate changed. Reinstall the app to trust '
                'the new one.',
          ));
          return;
        }
        final requestGeneration =
            error.requestOptions.extra['lumina_gen'] as int?;
        final refreshGeneration =
            requestGeneration ?? AuthService.sessionGeneration;
        if (requestGeneration != null &&
            requestGeneration != AuthService.sessionGeneration) {
          handler.next(error);
          return;
        }
        if (error.response?.statusCode == 401) {
          // An anonymous request has no session to refresh or invalidate.
          if (!error.requestOptions.headers.containsKey('Authorization')) {
            handler.next(error);
            return;
          }
          final path = error.requestOptions.path;
          // Auth/logout endpoints must bypass the refresh queue: a 401 on
          // /logout re-entering this interceptor would await the completer
          // held by the very logout that triggered it (circular await).
          if (path.endsWith('/student/token') ||
              path.endsWith('/token') ||
              path.endsWith('/register') ||
              path.endsWith('/student/refresh-token') ||
              path.endsWith('/student/renew-session') ||
              path.endsWith('/logout')) {
            handler.next(error);
            return;
          }
          if (error.requestOptions.extra['lumina_retried'] == true) {
            await _forceLogoutLocal(refreshGeneration);
            handler.next(error);
            return;
          }
          final activeRefresh = _refreshCompleters[refreshGeneration];
          if (activeRefresh != null) {
            try {
              // ponytail: 8s cap so a deadlocked refresh degrades to
              // force-logout instead of freezing the caller forever.
              await activeRefresh.future.timeout(const Duration(seconds: 8));
            } catch (_) {
              if (refreshGeneration != AuthService.sessionGeneration) {
                handler.next(error);
                return;
              }
              await _forceLogoutLocal(refreshGeneration);
              handler.next(error);
              return;
            }
            // Profile switched (or logged out) while we waited on the
            // refresh completer. Whatever token is current belongs to
            // another student: retrying would send this request under it.
            // Surface the original 401 without triggering force-logout.
            if (AuthService.sessionGeneration != refreshGeneration) {
              handler.next(error);
              return;
            }
            final newToken = await AuthService().getSessionToken();
            if (AuthService.sessionGeneration != refreshGeneration) {
              handler.next(error);
              return;
            }
            error.requestOptions.headers['Authorization'] = 'Bearer $newToken';
            error.requestOptions.extra['lumina_retried'] = true;
            try {
              final retryResponse = await dio.fetch(error.requestOptions);
              handler.resolve(retryResponse);
            } catch (_) {
              handler.next(error);
            }
            return;
          }
          final refreshCompleter = Completer<void>();
          _refreshCompleters[refreshGeneration] = refreshCompleter;
          try {
            try {
              // refreshSession already falls back to renewSession internally;
              // calling renewSession here too double-renews per 401.
              if (await AuthService().refreshSession()) {
                // Profile switched while this request was in flight or the
                // refresh was running: the fresh token belongs to another
                // student, so retrying would send it under their identity.
                if (AuthService.sessionGeneration != refreshGeneration) {
                  handler.next(error);
                  return;
                }
                final newToken = await AuthService().getSessionToken();
                if (AuthService.sessionGeneration != refreshGeneration) {
                  handler.next(error);
                  return;
                }
                error.requestOptions.headers['Authorization'] =
                    'Bearer $newToken';
                error.requestOptions.extra['lumina_retried'] = true;
                try {
                  final retryResponse = await dio.fetch(error.requestOptions);
                  handler.resolve(retryResponse);
                } catch (_) {
                  handler.next(error);
                }
                return;
              }
            } catch (_) {}
            // Only tear down the session when it is still the one this
            // request belonged to. A refresh that bailed because another
            // profile switched in must not log THAT profile out.
            if (AuthService.sessionGeneration == refreshGeneration) {
              await _forceLogoutLocal(refreshGeneration);
            }
          } finally {
            if (!refreshCompleter.isCompleted) refreshCompleter.complete();
            if (identical(
                _refreshCompleters[refreshGeneration], refreshCompleter)) {
              _refreshCompleters.remove(refreshGeneration);
            }
          }
        }
        handler.next(error);
      },
    ));
    return dio;
  }

  static bool _httpClientConfigured = false;

  static void _configureHttpClient() {
    if (_httpClientConfigured) return;
    final adapter = _dio.httpClientAdapter;
    if (adapter is! IOHttpClientAdapter) return;
    adapter.createHttpClient = () {
      // context: null means the platform trust store; once the hub CA is
      // pinned, the chain and hostname are validated against it alone.
      final client = HttpClient(context: _securityContext);
      client.idleTimeout = const Duration(seconds: 30);
      client.connectionTimeout = const Duration(seconds: 10);
      return client;
    };
    _httpClientConfigured = true;
  }

  static String _caStorageKey(String host) => 'lumina_hub_ca_pem_$host';

  /// Fetches the hub CA over HTTP to establish TLS trust.
  ///
  /// This unauthenticated first-contact fetch carries the accepted TOFU risk.
  static Future<String?> _fetchHubCertificate(String host,
      {Duration timeout = const Duration(seconds: 5)}) async {
    final client = HttpClient();
    try {
      final request = await client
          .getUrl(Uri.parse('http://$host:$_probePort$_caPath'))
          .timeout(timeout);
      final response = await request.close().timeout(timeout);
      final body =
          await response.transform(utf8.decoder).join().timeout(timeout);
      if (response.statusCode != 200 ||
          !body.contains('-----BEGIN CERTIFICATE-----')) {
        return null;
      }
      return body;
    } catch (_) {
      return null;
    } finally {
      client.close(force: true);
    }
  }

  static SecurityContext _trustContext(String pem) {
    final context = SecurityContext();
    // The pinned CA validates the chain and hostname; it does not bypass checks.
    context.setTrustedCertificatesBytes(utf8.encode(pem));
    return context;
  }

  static Future<void> _trustAndStore(String host, String pem,
      {bool store = true}) async {
    final context = _trustContext(pem);
    if (store) {
      await _secureStorage.write(key: _caStorageKey(host), value: pem);
    }
    if (!kIsWeb && Platform.isAndroid) {
      final installed = await _nativeHubTrustChannel.invokeMethod<bool>(
        'installPinnedHubCa',
        {'host': host, 'pem': pem},
      );
      if (installed != true) {
        throw StateError('Android did not install the pinned hub certificate.');
      }
    }
    _securityContext = context;
    _pinnedHost = host;
    certificateError = null;
  }

  /// Pins the CA for the selected hub; requests stay blocked if pinning fails.
  static Future<void> _pinHubCertificate() async {
    final host = Uri.parse(_baseUrl).host;
    final key = _caStorageKey(host);
    if (_securityContext != null && _pinnedHost == host) return;
    final stored = await _secureStorage.read(key: key);
    final pem = stored ?? await _fetchHubCertificate(host);
    if (pem == null) {
      certificateError =
          'Could not fetch the hub certificate from port $_probePort. Check '
          'that you are connected to the hub WiFi, then try again.';
      throw StateError(certificateError!);
    }
    await _trustAndStore(host, pem, store: stored == null);
  }

  /// Pins the supplied CA for integration tests that exercise HTTPS.
  @visibleForTesting
  static Future<void> pinHubCertificateForTesting(
      String host, String pem) async {
    if (!pem.contains('-----BEGIN CERTIFICATE-----')) {
      throw StateError('Refusing to install a hub certificate without PEM data.');
    }
    await _trustAndStore(host, pem);
  }

  /// Sets the [token] on all outgoing requests as a Bearer authorization header.
  static void setAuth(String token) {
    for (final dio in [_dio, _remoteDio, _p2pDio]) {
      dio.options.headers['Authorization'] = 'Bearer $token';
    }
  }

  /// Removes the Bearer authorization header from all outgoing requests.
  static void clearAuth() {
    for (final dio in [_dio, _remoteDio, _p2pDio]) {
      dio.options.headers.remove('Authorization');
    }
  }

  /// Picks the Dio instance for one request after restoring connectivity.
  static Future<Dio> _transportFor(String path, {bool binary = false}) async {
    await _ensureInitialized();
    // A phone without a pairing can only reach the hub over the LAN. Skipping
    // the tier machine keeps that path fast and preserves local-only
    // behaviour (including a session that expired on the hub).
    if (!await _connection.hasRemoteCredentials) return _dio;
    final tier = await _connection.ensureConnected();
    if (tier == ConnectionTier.local) {
      _dio.options.baseUrl = _baseUrl;
      return _dio;
    }
    final httpBase = _connection.httpBaseUrl;
    if (httpBase == null) {
      throw DioException(
        requestOptions: RequestOptions(path: path),
        type: DioExceptionType.connectionError,
        error: 'No hub connection is available. Check the EduMesh WiFi, or '
            'ask an admin to enable remote access.',
      );
    }
    _remoteDio.options.baseUrl = httpBase;
    if (!binary && tier == ConnectionTier.p2p && _p2pEligible(path)) {
      _p2pDio.options.baseUrl = httpBase;
      return _p2pDio;
    }
    return _remoteDio;
  }

  /// Whether a path can travel over the data channel instead of the tunnel.
  static bool _p2pEligible(String path) {
    final clean = path.split('?').first;
    return !clean.startsWith('/files/') &&
        !clean.startsWith('/static/') &&
        !clean.startsWith('/zim/asset') &&
        !clean.startsWith('/zim/thumbnail');
  }

  /// The classroom gateway probe used by the tier state machine.
  ///
  /// Bounded to three seconds: off the hotspot this probe usually misses, and
  /// waiting for the general request timeout delays remote failover.
  static Future<bool> _probeLocalHub() async {
    final cancelToken = CancelToken();
    try {
      await _ensureInitialized();
      if (certificateError != null) return false;
      final response = await _dio.get<dynamic>(
        '/ping',
        cancelToken: cancelToken,
        options: Options(
          connectTimeout: const Duration(seconds: 2),
          receiveTimeout: const Duration(seconds: 2),
          sendTimeout: const Duration(seconds: 2),
          extra: const {'lumina_probe': true},
        ),
      ).timeout(const Duration(seconds: 3));
      return response.statusCode == 200;
    } catch (_) {
      cancelToken.cancel('local probe finished');
      return false;
    }
  }

  static Future<void> _ensureInitialized() async {
    _configureHttpClient();
    if (_initialized) return;
    if (_initCompleter != null) {
      await _initCompleter!.future;
      return;
    }
    _initCompleter = Completer<void>();
    try {
      await _doInitialize();
    } finally {
      _initCompleter!.complete();
      _initCompleter = null;
    }
  }

  static const String _mdnsServiceType = '_http._tcp.local.';
  static const String _mdnsInstanceName = 'EduMeshHub';
  static const int _hubPort = 8000;

  /// Probes loopback addresses 127.0.0.1..127.0.0.255 for a hub and returns
  /// the first https base URL whose plaintext probe port serves the CA.
  ///
  /// Closed loopback ports fail fast (connection refused); a per-attempt
  /// timeout of 400ms covers silently-dropping firewalls, and a 10s overall
  /// budget bounds the whole sweep on slow devices.
  static Future<String?> _loopbackDiscover() async {
    final deadline = DateTime.now().add(const Duration(seconds: 10));
    for (var x = 1; x <= 255; x++) {
      if (DateTime.now().isAfter(deadline)) return null;
      final host = '127.0.0.$x';
      final pem = await _fetchHubCertificate(host,
          timeout: const Duration(milliseconds: 400));
      if (pem != null) return 'https://$host:$_hubPort';
    }
    return null;
  }

  /// Looks up the hub via mDNS and returns its base URL.
  ///
  /// The hub advertises `EduMeshHub._http._tcp.local.` on port 8000. Returns
  /// `https://{ip}:8000`, or null if no hub is advertised, the lookup times
  /// out (4s), or multicast is unavailable.
  static Future<String?> _mdnsDiscover() async {
    final client = MDnsClient();
    try {
      // Socket stream errors bypass this catch when WiFi disconnects.
      await client.start(onError: (Object _) => client.stop());
      final ptr = await client
          .lookup<PtrResourceRecord>(
              ResourceRecordQuery.serverPointer(_mdnsServiceType))
          .timeout(const Duration(seconds: 4))
          .firstWhere(
            (r) => r.domainName.startsWith('$_mdnsInstanceName.'),
            orElse: () => throw StateError('hub not advertised'),
          );
      final srv = await client
          .lookup<SrvResourceRecord>(
              ResourceRecordQuery.service(ptr.domainName))
          .timeout(const Duration(seconds: 4))
          .firstWhere(
            (r) => r.target.isNotEmpty,
            orElse: () => throw StateError('no SRV record'),
          );
      final ips = await client
          .lookup<IPAddressResourceRecord>(
              ResourceRecordQuery.addressIPv4(srv.target))
          .timeout(const Duration(seconds: 4))
          .toList();
      final host = selectHubAddress(ips.map((r) => r.address));
      return host == null ? null : 'https://$host:$_hubPort';
    } catch (_) {
      return null;
    } finally {
      client.stop();
    }
  }

  /// Picks the IPv4 address the hub serves HTTPS on.
  ///
  /// The server listens on IPv4 only, and an unbracketed IPv6 address would
  /// produce an invalid URL, so AAAA records are skipped.
  @visibleForTesting
  static String? selectHubAddress(Iterable<InternetAddress> addresses) {
    for (final address in addresses) {
      if (address.type == InternetAddressType.IPv4 && !address.isLinkLocal) {
        return address.address;
      }
    }
    return null;
  }

  static Future<void> _doInitialize() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final fallbackIp = prefs.getString('server_fallback_ip');
      if (fallbackIp != null && fallbackIp.isNotEmpty) {
        _baseUrl = 'https://$fallbackIp:8000';
        debugPrint('ApiClient: Using fallback IP $fallbackIp');
      } else {
        final mdnsUrl = await _mdnsDiscover();
        if (mdnsUrl != null) {
          _baseUrl = mdnsUrl;
          debugPrint('ApiClient: mDNS discovered hub at $mdnsUrl');
          final host = Uri.tryParse(mdnsUrl)?.host;
          if (host != null && host.isNotEmpty) {
            await prefs.setString('server_fallback_ip', host);
          }
        } else {
          final loopback = await _loopbackDiscover();
          if (loopback != null) {
            _baseUrl = loopback;
            debugPrint('ApiClient: loopback discovered hub at $loopback');
            final host = Uri.tryParse(loopback)?.host;
            if (host != null && host.isNotEmpty) {
              await prefs.setString('server_fallback_ip', host);
            }
          } else {
            // Ponytail: gateway fallback. On hotspot WiFi the hub is at
            // 10.42.0.1; neither mDNS nor 127.0.0.x scan finds it.
            _baseUrl = _gatewayFallback;
            debugPrint('ApiClient: using gateway fallback $_gatewayFallback');
          }
        }
      }
      _dio.options.baseUrl = _baseUrl;
      await _pinHubCertificate();
      _initialized = true;
    } catch (e) {
      debugPrint('ApiClient initialization error: $e');
      certificateError ??= e.toString();
      _dio.options.baseUrl = _baseUrl;
      _initialized = true;
    }
  }

  /// Sends a GET request to the given [path] with optional [queryParameters].
  /// Resolves the server base URL first via [_ensureInitialized].
  static Future<Response<T>> get<T>(String path,
      {Map<String, dynamic>? queryParameters,
      CancelToken? cancelToken,
      int? sessionGeneration,
      Duration? connectTimeout,
      Duration? receiveTimeout}) async {
    final generation = sessionGeneration ?? AuthService.sessionGeneration;
    if (generation != AuthService.sessionGeneration) {
      throw StateError('session changed before GET $path');
    }
    await _ensureInitialized();
    if (generation != AuthService.sessionGeneration) {
      throw StateError('session changed before GET $path');
    }
    final dio = await _transportFor(path);
    return dio.get<T>(path,
        queryParameters: queryParameters,
        cancelToken: cancelToken,
        options: Options(
          extra: {'lumina_gen': generation},
          connectTimeout: connectTimeout,
          receiveTimeout: receiveTimeout,
        ));
  }

  /// Sends a GET request returning raw bytes (for images, PDFs, etc.).
  /// The response [data] is [Uint8List] regardless of Content-Type.
  static Future<Response<Uint8List>> getBinary(String path,
      {Map<String, dynamic>? queryParameters,
      CancelToken? cancelToken,
      int? sessionGeneration}) async {
    final generation = sessionGeneration ?? AuthService.sessionGeneration;
    if (generation != AuthService.sessionGeneration) {
      throw StateError('session changed before GET $path');
    }
    await _ensureInitialized();
    if (generation != AuthService.sessionGeneration) {
      throw StateError('session changed before GET $path');
    }
    final target = _requestTarget(path);
    final dio = await _transportFor(target, binary: true);
    return dio.get<Uint8List>(
      target,
      queryParameters: queryParameters,
      cancelToken: cancelToken,
      options: Options(
        responseType: ResponseType.bytes,
        extra: {'lumina_gen': generation},
      ),
    );
  }

  /// Streams a response body (used by resumable downloads).
  ///
  /// Selects the current transport first, so a queued download that was
  /// created on the LAN continues over the tunnel after the hotspot drops.
  static Future<Response<ResponseBody>> getStream(String path,
      {Map<String, dynamic>? headers,
      CancelToken? cancelToken,
      ProgressCallback? onReceiveProgress,
      Duration receiveTimeout = const Duration(minutes: 5),
      int? sessionGeneration}) async {
    final generation = sessionGeneration ?? AuthService.sessionGeneration;
    if (generation != AuthService.sessionGeneration) {
      throw StateError('session changed before GET $path');
    }
    final target = _requestTarget(path);
    final dio = await _transportFor(target, binary: true);
    if (generation != AuthService.sessionGeneration) {
      throw StateError('session changed before GET $path');
    }
    return dio.get<ResponseBody>(
      target,
      cancelToken: cancelToken,
      onReceiveProgress: onReceiveProgress,
      options: Options(
        responseType: ResponseType.stream,
        receiveTimeout: receiveTimeout,
        headers: headers,
        extra: {'lumina_gen': generation},
      ),
    );
  }

  /// Downloads a file through the current transport and saves it at [savePath].
  static Future<Response<dynamic>> download(String path, String savePath) async {
    final target = _requestTarget(path);
    final dio = await _transportFor(target, binary: true);
    return dio.download(target, savePath);
  }

  /// Rewrites a hub-local absolute URL to the active remote origin.
  ///
  /// Catalog URLs are relative, but course downloads are built as absolute
  /// URLs when the user taps. If the hub moved from the hotspot to the tunnel
  /// before that queued download started, the old host must not be reused.
  static String _requestTarget(String path) {
    final uri = Uri.tryParse(path);
    if (uri == null || !uri.hasScheme) return path;
    final remote = _connection.httpBaseUrl;
    if (remote == null) return path;
    final localHost = Uri.tryParse(_baseUrl)?.host;
    final gatewayHost = Uri.tryParse(_gatewayFallback)?.host;
    if (uri.host != localHost && uri.host != gatewayHost) return path;
    return Uri.parse(remote)
        .replace(path: uri.path, query: uri.hasQuery ? uri.query : null)
        .toString();
  }

  /// Headers a native media player must send on every request.
  ///
  /// Returns an empty map on the LAN, where the pinned TLS trust is enough.
  static Map<String, String> fileHeaders(String url) {
    final credentials = _connection.credentials;
    if (credentials == null || _connection.httpBaseUrl == null) {
      return const {};
    }
    final uri = Uri.tryParse(url);
    if (uri == null) return const {};
    return {'X-Lumina-School-Token': credentials.signUri('GET', uri)};
  }

  /// Sends a POST request to the given [path] with optional [data] and [queryParameters].
  /// Resolves the server base URL first via [_ensureInitialized].
  static Future<Response<T>> post<T>(String path,
      {dynamic data,
      Map<String, dynamic>? queryParameters,
      int? sessionGeneration}) async {
    final generation = sessionGeneration ?? AuthService.sessionGeneration;
    if (generation != AuthService.sessionGeneration) {
      throw StateError('session changed before POST $path');
    }
    await _ensureInitialized();
    if (generation != AuthService.sessionGeneration) {
      throw StateError('session changed before POST $path');
    }
    final dio = await _transportFor(path);
    return dio.post<T>(path,
        data: data,
        queryParameters: queryParameters,
        options: Options(extra: {'lumina_gen': generation}));
  }

  /// Sends a PUT request while preserving the caller's session generation
  /// across initialization and Dio interceptor dispatch.
  static Future<Response<T>> put<T>(String path,
      {dynamic data,
      Map<String, dynamic>? queryParameters,
      int? sessionGeneration}) async {
    final generation = sessionGeneration ?? AuthService.sessionGeneration;
    if (generation != AuthService.sessionGeneration) {
      throw StateError('session changed before PUT $path');
    }
    await _ensureInitialized();
    if (generation != AuthService.sessionGeneration) {
      throw StateError('session changed before PUT $path');
    }
    final dio = await _transportFor(path);
    return dio.put<T>(path,
        data: data,
        queryParameters: queryParameters,
        options: Options(extra: {'lumina_gen': generation}));
  }

  /// Sends a DELETE request under the caller's session generation.
  static Future<Response<T>> delete<T>(String path,
      {int? sessionGeneration}) async {
    final generation = sessionGeneration ?? AuthService.sessionGeneration;
    if (generation != AuthService.sessionGeneration) {
      throw StateError('session changed before DELETE $path');
    }
    await _ensureInitialized();
    if (generation != AuthService.sessionGeneration) {
      throw StateError('session changed before DELETE $path');
    }
    final dio = await _transportFor(path);
    return dio.delete<T>(path,
        options: Options(extra: {'lumina_gen': generation}));
  }

  /// The underlying [Dio] instance used for all HTTP requests.
  /// Does NOT resolve the server base URL: call [ensureInitialized] first if needed.
  static Dio get dio {
    return _dio;
  }

  /// The resolved server base URL (e.g. `https://127.0.0.1:8000`).
  static String get baseUrl => _baseUrl;

  /// The server base URL with any trailing `/api` stripped, for file URLs.
  ///
  /// Follows the active remote origin so media URLs built by callers never
  /// point at the unreachable hotspot address while the tunnel is carrying
  /// traffic.
  static String get fileBaseUrl {
    final remote = _connection.httpBaseUrl;
    return (remote ?? _baseUrl).replaceAll(_apiSuffixRe, '');
  }

  /// Ensures the server base URL is resolved via DNS or fallback IP.
  /// Safe to call multiple times; only performs initialization once.
  static Future<void> ensureInitialized() => _ensureInitialized();

  /// Drops cached pairing state so the next request re-reads storage.
  static void reloadRemoteCredentials() => _connection.reloadCredentials();

  /// Clears the cached transport result so the next request probes
  /// immediately, used when the platform reports a network change.
  static void forceReconnect() => _connection.invalidate(force: true);

  static Future<bool>? _autoConfigureInFlight;

  /// Automatically pairs this device for remote access when the hub allows it.
  ///
  /// Runs only on the local pinned hub with the current Bearer session.
  /// Concurrent calls share one attempt so login and startup cannot create two
  /// devices. Returns whether remote credentials are stored; never throws.
  static Future<bool> autoConfigureRemote({String? deviceName}) {
    final inFlight = _autoConfigureInFlight;
    if (inFlight != null) return inFlight;
    final attempt = _autoConfigureRemote(deviceName)
        .whenComplete(() => _autoConfigureInFlight = null);
    _autoConfigureInFlight = attempt;
    return attempt;
  }

  static Future<bool> _autoConfigureRemote(String? deviceName) async {
    try {
      if (await _connection.hasRemoteCredentials) return true;
      if (!await _probeLocalHub()) return false;
      final timeouts = Options(
        receiveTimeout: const Duration(seconds: 8),
        sendTimeout: const Duration(seconds: 8),
      );
      final status = await _dio.get<Map<String, dynamic>>(
        '/remote/status',
        options: timeouts,
      );
      final statusData = status.data;
      if (statusData == null ||
          statusData['enabled'] != true ||
          statusData['rendezvous_configured'] != true) {
        return false;
      }
      final trimmed = deviceName?.trim() ?? '';
      final pair = await _dio.post<Map<String, dynamic>>(
        '/remote/pair-device',
        data: {'device_name': trimmed.isEmpty ? 'Student device' : trimmed},
        options: timeouts,
      );
      final data = pair.data;
      if (data == null) return false;
      final schoolId = data['school_id'];
      final deviceId = data['device_id'];
      final deviceKey = data['device_key'];
      final rendezvousUrl = data['rendezvous_url'];
      if (schoolId is! String ||
          schoolId.isEmpty ||
          deviceId is! String ||
          deviceId.isEmpty ||
          deviceKey is! String ||
          deviceKey.isEmpty ||
          rendezvousUrl is! String ||
          rendezvousUrl.isEmpty) {
        return false;
      }
      await RemoteCredentials(
        schoolId: schoolId,
        deviceId: deviceId,
        deviceKey: deviceKey,
        rendezvousUrl: rendezvousUrl,
      ).save();
      reloadRemoteCredentials();
      return true;
    } catch (_) {
      return false;
    }
  }

  /// Re-resolves a failed cached endpoint at most once per retry window.
  /// mDNS is preferred; the hotspot gateway remains a bounded fallback when a
  /// stale cached address is no longer advertised.
  static Future<void> maybeReResolve({bool force = false}) async {
    final uri = Uri.tryParse(_baseUrl);
    if (uri == null) return;
    if (InternetAddress.tryParse(uri.host) == null) return;
    final now = DateTime.now();
    if (_resolveCompleter != null) {
      await _resolveCompleter!.future;
      return;
    }
    if (now.difference(_lastResolveAttempt) < _resolveRetryWindow) return;
    _lastResolveAttempt = now;
    final completer = Completer<void>();
    _resolveCompleter = completer;
    try {
      final mdnsUrl = await _mdnsDiscover();
      String? replacement = mdnsUrl;
      if (mdnsUrl == null && force) {
        if (_gatewayFallback == _baseUrl) {
          replacement = _gatewayFallback;
        } else {
          // Only adopt the gateway when a hub answers there: an
          // unconditional swap discards a working address and rewrites the
          // cached fallback IP on networks where 10.42.0.1 is not the hub
          // (plain LAN, emulator QA).
          final gatewayPem = await _fetchHubCertificate(
              Uri.parse(_gatewayFallback).host,
              timeout: const Duration(milliseconds: 400));
          if (gatewayPem != null) replacement = _gatewayFallback;
        }
      }
      if (replacement == _baseUrl) {
        // Retry a failed first pin after connectivity returns at the same IP.
        if (certificateError != null) await _pinHubCertificate();
      } else if (replacement != null) {
        _baseUrl = replacement;
        _dio.options.baseUrl = _baseUrl;
        final prefs = await SharedPreferences.getInstance();
        final host = Uri.tryParse(replacement)?.host;
        if (host != null && host.isNotEmpty) {
          await prefs.setString('server_fallback_ip', host);
        }
        // Re-pin for the new hub: a stored CA from another hub must not be
        // reused here, and the failure must surface as a pin error, not a
        // swallowed one.
        _securityContext = null;
        _pinnedHost = null;
        await _pinHubCertificate();
        debugPrint('ApiClient: re-resolved hub at $replacement');
      }
    } catch (e) {
      debugPrint('ApiClient: hub re-resolution failed; $e');
    } finally {
      completer.complete();
      _resolveCompleter = null;
    }
  }

  /// Points the client at a specific fixture hub for native integration
  /// workflows.
  ///
  /// Drops the pinned CA, so a test that needs a trusted hub must call
  /// [pinHubCertificateForTesting] again afterwards.
  @visibleForTesting
  static void resetResolutionForTesting(String baseUrl) {
    _baseUrl = baseUrl;
    _dio.options.baseUrl = baseUrl;
    _initialized = true;
    _initCompleter = null;
    _resolveCompleter = null;
    _securityContext = null;
    _pinnedHost = null;
    certificateError = null;
    _lastResolveAttempt = DateTime.fromMillisecondsSinceEpoch(0);
    _connection.reloadCredentials();
  }
}
