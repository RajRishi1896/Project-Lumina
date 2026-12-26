/// One JSON request/response over a peer transport.
class P2PResponse {
  const P2PResponse({
    required this.status,
    required this.body,
    this.headers = const {},
    this.transportFailed = false,
  });

  final int status;
  final String body;
  final Map<String, String> headers;

  /// Whether the response is a local transport failure rather than a reply
  /// from the hub, so the adapter can trigger transport re-evaluation.
  final bool transportFailed;
}

/// Small-payload transport used only while the peer channel is connected.
///
/// Downloads and media never use this: they need HTTP Range streaming, which
/// the connection manager routes over the tunnel instead.
abstract class P2PTransport {
  /// Whether the channel can currently carry a request.
  bool get isAlive => true;

  /// Opens the peer connection and data channel.
  Future<bool> connect();

  /// Sends one request and waits for its matching response.
  Future<P2PResponse> request({
    required String method,
    required String path,
    String query = '',
    Map<String, String> headers = const {},
    String body = '',
  });

  /// Releases the peer connection and signaling socket.
  Future<void> close();
}
