import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_webrtc/flutter_webrtc.dart';
import 'package:web_socket_channel/io.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import 'p2p_transport.dart';
import 'remote_credentials.dart';

/// WebRTC data-channel transport (Tier 2).
///
/// The channel is reliable and ordered, which keeps request/response pairing
/// simple. Signaling runs over whatever HTTP path already answered (the tunnel
/// or a usable WAN address), because the hub is unreachable without one.
class WebRtcTransport implements P2PTransport {
  WebRtcTransport({required this.httpBase, required this.credentials});

  final String httpBase;
  final RemoteCredentials credentials;

  static const _connectTimeout = Duration(seconds: 25);
  static const _requestTimeout = Duration(seconds: 20);
  static const _iceServers = <Map<String, dynamic>>[
    {
      'urls': [
        'stun:stun.l.google.com:19302',
        'stun:stun.mozilla.org:3478',
      ],
    },
  ];

  RTCPeerConnection? _peer;
  RTCDataChannel? _channel;
  WebSocketChannel? _socket;
  final Map<int, Completer<P2PResponse>> _pending = {};
  int _nextId = 1;
  bool _closed = false;

  @override
  bool get isAlive =>
      !_closed &&
      _channel != null &&
      _channel!.state == RTCDataChannelState.RTCDataChannelOpen;

  void _ensureOpen() {
    if (_closed) throw StateError('transport closed');
  }

  @override
  Future<bool> connect() async {
    try {
      final room = await _createRoom();
      if (room == null) return false;
      _ensureOpen();

      final peer = await createPeerConnection({'iceServers': _iceServers});
      _peer = peer;
      _ensureOpen();
      final channel = await peer.createDataChannel(
        'lumina',
        RTCDataChannelInit()..ordered = true,
      );
      _channel = channel;
      _ensureOpen();

      final opened = Completer<bool>();
      channel.onDataChannelState = (state) {
        if (state == RTCDataChannelState.RTCDataChannelOpen &&
            !opened.isCompleted) {
          opened.complete(true);
        }
      };
      channel.onMessage = _onMessage;

      final offer = await peer.createOffer();
      _ensureOpen();
      await peer.setLocalDescription(offer);
      _ensureOpen();
      await _waitForIce(peer);
      _ensureOpen();

      final socket = IOWebSocketChannel.connect(
        _signalingUri(room),
        pingInterval: const Duration(seconds: 20),
        connectTimeout: const Duration(seconds: 12),
      );
      _socket = socket;
      await socket.ready.timeout(const Duration(seconds: 12));
      _ensureOpen();
      socket.sink.add(jsonEncode({'type': 'offer', 'sdp': offer.sdp}));

      final rawAnswer = await socket.stream.first.timeout(_connectTimeout);
      _ensureOpen();
      final answer = jsonDecode(rawAnswer as String);
      if (answer is! Map || answer['type'] != 'answer' || answer['sdp'] is! String) {
        throw StateError('signaling did not return an answer');
      }
      await peer.setRemoteDescription(
        RTCSessionDescription(answer['sdp'] as String, 'answer'),
      );
      _ensureOpen();

      final connected = await opened.future.timeout(_connectTimeout);
      if (!connected) throw StateError('data channel did not open');
      _ensureOpen();

      // The hub closes signaling as soon as the channel is live.
      unawaited(socket.sink.close());
      _socket = null;
      return true;
    } catch (_) {
      await close();
      return false;
    }
  }

  Future<void> _waitForIce(RTCPeerConnection peer) async {
    final gathered = Completer<void>();
    peer.onIceGatheringState = (state) {
      if (state == RTCIceGatheringState.RTCIceGatheringStateComplete &&
          !gathered.isCompleted) {
        gathered.complete();
      }
    };
    if (peer.iceGatheringState ==
            RTCIceGatheringState.RTCIceGatheringStateComplete &&
        !gathered.isCompleted) {
      gathered.complete();
    }
    // Some networks never report completion; the host candidates already in
    // the SDP are enough to try.
    await gathered.future.timeout(
      const Duration(seconds: 3),
      onTimeout: () {},
    );
  }

  Uri _signalingUri(String room) {
    final base = httpBase.replaceFirst(RegExp(r'/+$'), '');
    final websocket = base
        .replaceFirst('https://', 'wss://')
        .replaceFirst('http://', 'ws://');
    final token = credentials.sign('GET', '/signaling/$room');
    return Uri.parse('$websocket/signaling/$room?token=${Uri.encodeQueryComponent(token)}');
  }

  Future<String?> _createRoom() async {
    final base = httpBase.replaceFirst(RegExp(r'/+$'), '');
    final client = HttpClient()..connectionTimeout = const Duration(seconds: 8);
    try {
      final request = await client.postUrl(Uri.parse('$base/remote/signal-room'));
      request.headers.set(
        'X-Lumina-School-Token',
        credentials.sign('POST', '/remote/signal-room'),
      );
      final response = await request.close().timeout(const Duration(seconds: 8));
      final body = await response.transform(utf8.decoder).join();
      if (response.statusCode != 200) return null;
      final decoded = jsonDecode(body);
      return decoded is Map && decoded['room'] is String
          ? decoded['room'] as String
          : null;
    } catch (_) {
      return null;
    } finally {
      client.close(force: true);
    }
  }

  @override
  Future<P2PResponse> request({
    required String method,
    required String path,
    String query = '',
    Map<String, String> headers = const {},
    String body = '',
  }) async {
    final channel = _channel;
    if (!isAlive || channel == null) {
      return const P2PResponse(
        status: 503,
        body: '{"error":"p2p_disconnected"}',
        transportFailed: true,
      );
    }
    final id = _nextId++;
    final completer = Completer<P2PResponse>();
    _pending[id] = completer;
    unawaited(channel.send(RTCDataChannelMessage(jsonEncode({
      'id': id,
      'method': method,
      'path': path,
      'query': query,
      'headers': headers,
      'body': body,
    }))));
    try {
      return await completer.future.timeout(_requestTimeout);
    } on TimeoutException {
      _pending.remove(id);
      return const P2PResponse(
        status: 504,
        body: '{"error":"p2p_timeout"}',
        transportFailed: true,
      );
    }
  }

  void _onMessage(RTCDataChannelMessage message) {
    final Map<String, dynamic> decoded;
    try {
      final value = jsonDecode(message.text);
      if (value is! Map<String, dynamic>) return;
      decoded = value;
    } catch (_) {
      return;
    }
    final id = decoded['id'];
    final completer = id is int ? _pending.remove(id) : null;
    if (completer == null || completer.isCompleted) return;
    completer.complete(P2PResponse(
      status: decoded['status'] is int ? decoded['status'] as int : 502,
      body: decoded['body'] is String
          ? decoded['body'] as String
          : jsonEncode({'error': decoded['error'] ?? 'p2p_error'}),
      headers: _stringMap(decoded['headers']),
    ));
  }

  static Map<String, String> _stringMap(Object? value) {
    if (value is! Map) return const {};
    return value.map((key, item) => MapEntry(key.toString(), item.toString()));
  }

  @override
  Future<void> close() async {
    _closed = true;
    // Take ownership of whatever connect() has assigned so far. A second close
    // (including one racing an in-flight connect) still releases new fields
    // instead of returning early and leaking the native peer or socket.
    final channel = _channel;
    final peer = _peer;
    final socket = _socket;
    _channel = null;
    _peer = null;
    _socket = null;
    for (final completer in _pending.values) {
      if (!completer.isCompleted) {
        completer.complete(const P2PResponse(
          status: 503,
          body: '{"error":"p2p_disconnected"}',
          transportFailed: true,
        ));
      }
    }
    _pending.clear();
    try {
      await channel?.close();
    } catch (_) {}
    try {
      await peer?.close();
    } catch (_) {}
    try {
      await socket?.sink.close();
    } catch (_) {}
  }
}
