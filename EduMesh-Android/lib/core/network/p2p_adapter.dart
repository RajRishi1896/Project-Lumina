import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';

import 'p2p_transport.dart';

/// A [HttpClientAdapter] that forwards small JSON calls over the peer channel.
///
/// Dio keeps handling serialization and response decoding, so callers see the
/// same [Response] they get on the LAN. Binary and streamed responses are
/// rejected here: those go through the tunnel, where Range requests work.
class P2PAdapter implements HttpClientAdapter {
  P2PAdapter(this.transport);

  final P2PTransport? Function() transport;

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    final active = transport();
    if (active == null) {
      throw DioException(
        requestOptions: options,
        type: DioExceptionType.connectionError,
        error: 'Peer-to-peer transport is not connected.',
      );
    }
    if (options.responseType == ResponseType.stream) {
      throw DioException(
        requestOptions: options,
        type: DioExceptionType.connectionError,
        error: 'Streamed responses must use the tunnel.',
      );
    }

    final body = await _readBody(requestStream);
    final headers = options.headers.map(
      (key, value) => MapEntry(key, value.toString()),
    );
    final response = await active.request(
      method: options.method,
      path: options.uri.path,
      query: options.uri.query,
      headers: headers,
      body: body,
    );
    if (response.transportFailed) {
      // The peer link dropped or timed out. Surface it as a transport error so
      // the Dio error interceptor invalidates the tier instead of handing the
      // caller a plain 503 that never triggers re-evaluation.
      throw DioException(
        requestOptions: options,
        type: response.status == 504
            ? DioExceptionType.receiveTimeout
            : DioExceptionType.connectionError,
        error: 'Peer-to-peer transport failed.',
      );
    }
    return ResponseBody.fromString(
      response.body,
      response.status,
      headers: {
        Headers.contentTypeHeader: [
          response.headers['content-type'] ?? Headers.jsonContentType,
        ],
      },
    );
  }

  static Future<String> _readBody(Stream<Uint8List>? stream) async {
    if (stream == null) return '';
    final builder = BytesBuilder(copy: false);
    await for (final chunk in stream) {
      builder.add(chunk);
    }
    return utf8.decode(builder.takeBytes(), allowMalformed: true);
  }

  @override
  void close({bool force = false}) {}
}
