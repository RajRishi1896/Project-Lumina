/// Transport tiers, evaluated in order for every restore of connectivity.
enum ConnectionTier {
  /// The classroom hotspot gateway answered on the LAN.
  local,

  /// A WebRTC data channel carries small JSON API calls.
  p2p,

  /// The mapped public WAN address answered directly.
  wan,

  /// The Cloudflare Quick Tunnel is the HTTP fallback.
  tunnel,

  /// Nothing answered; the app keeps serving cached content.
  offline,
}

extension ConnectionTierLabel on ConnectionTier {
  /// Short label for diagnostics and the connection banner.
  String get label => switch (this) {
        ConnectionTier.local => 'Local hub',
        ConnectionTier.p2p => 'Peer-to-peer',
        ConnectionTier.wan => 'Direct WAN',
        ConnectionTier.tunnel => 'Cloud tunnel',
        ConnectionTier.offline => 'Offline',
      };

  /// Whether requests need the per-device school token.
  bool get isRemote => this == ConnectionTier.p2p ||
      this == ConnectionTier.wan ||
      this == ConnectionTier.tunnel;
}
