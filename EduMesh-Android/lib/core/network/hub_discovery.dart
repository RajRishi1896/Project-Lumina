import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

/// mDNS discovery for the Lumina Hub on a shared WiFi/router or hub hotspot.
///
/// The phone sends a legacy one-shot query from an ephemeral port bound to its
/// local IPv4 interface. Avahi answers unicast with PTR, SRV, A and AAAA
/// records in one packet, avoiding Android :5353 bind/multicast-lock and
/// per-interface join failures. AAAA records are ignored because the hub
/// serves HTTPS on IPv4 only.
const String kHubMdnsService = '_http._tcp.local';
const String kHubMdnsInstancePrefix = 'edumeshhub';
const String kHubMdnsAddress = '224.0.0.251';
const int kHubMdnsPort = 5353;
const int kHubServicePort = 8000;

/// UDP LAN discovery protocol: one broadcast reaches every subnet size.
const int kHubDiscoveryPort = 5354;
const String kHubDiscoveryProbe = 'LUMINA_DISCOVER_V1';

class _SrvRecord {
  const _SrvRecord(this.target, this.port);

  final String target;
  final int port;
}

/// Parsed records from one mDNS response packet, keyed by lowercase owner.
class _MdnsPacket {
  _MdnsPacket({required this.ptr, required this.srv, required this.ipv4});

  final Map<String, List<String>> ptr;
  final Map<String, List<_SrvRecord>> srv;
  final Map<String, Set<String>> ipv4;

  /// Parses the answer, authority, and additional sections of a DNS packet.
  static _MdnsPacket? parse(Uint8List data) {
    if (data.length < 12) return null;
    final view = ByteData.sublistView(data);
    try {
      final questions = view.getUint16(4);
      final answers = view.getUint16(6);
      final authority = view.getUint16(8);
      final additional = view.getUint16(10);
      var offset = 12;
      for (var i = 0; i < questions; i++) {
        final name = _readName(data, offset);
        if (name == null) return null;
        offset = name.next;
        if (offset + 4 > data.length) return null;
        offset += 4;
      }
      final ptr = <String, List<String>>{};
      final srv = <String, List<_SrvRecord>>{};
      final ipv4 = <String, Set<String>>{};
      final total = answers + authority + additional;
      for (var i = 0; i < total; i++) {
        final name = _readName(data, offset);
        if (name == null) return null;
        offset = name.next;
        if (offset + 10 > data.length) return null;
        final type = view.getUint16(offset);
        final dataLength = view.getUint16(offset + 8);
        offset += 10;
        if (offset + dataLength > data.length) return null;
        final key = name.value.toLowerCase();
        if (type == 12) {
          final target = _readName(data, offset);
          if (target != null) {
            ptr.putIfAbsent(key, () => []).add(target.value);
          }
        } else if (type == 33 && dataLength >= 7) {
          final port = view.getUint16(offset + 4);
          final target = _readName(data, offset + 6);
          if (target != null) {
            srv
                .putIfAbsent(key, () => [])
                .add(_SrvRecord(target.value, port));
          }
        } else if (type == 1 && dataLength == 4) {
          final address =
              '${data[offset]}.${data[offset + 1]}.${data[offset + 2]}.${data[offset + 3]}';
          ipv4.putIfAbsent(key, () => {}).add(address);
        }
        offset += dataLength;
      }
      return _MdnsPacket(ptr: ptr, srv: srv, ipv4: ipv4);
    } on RangeError {
      return null;
    }
  }

  static _NameRead? _readName(Uint8List data, int start) {
    final labels = <String>[];
    var offset = start;
    var next = start;
    var jumped = false;
    var jumps = 0;
    while (offset < data.length) {
      final length = data[offset];
      if (length == 0) {
        if (!jumped) next = offset + 1;
        return _NameRead(labels.join('.'), next);
      }
      if ((length & 0xc0) == 0xc0) {
        if (offset + 1 >= data.length) return null;
        final pointer = ((length & 0x3f) << 8) | data[offset + 1];
        if (!jumped) next = offset + 2;
        jumped = true;
        if (++jumps > 32 || pointer >= data.length) return null;
        offset = pointer;
        continue;
      }
      if ((length & 0xc0) != 0) return null;
      final end = offset + 1 + length;
      if (end > data.length) return null;
      labels.add(utf8.decode(data.sublist(offset + 1, end), allowMalformed: true));
      offset = end;
      if (!jumped) next = offset;
    }
    return null;
  }
}

class _NameRead {
  const _NameRead(this.value, this.next);

  final String value;
  final int next;
}

/// Returns hub IPv4 hosts from a single complete mDNS response packet.
List<String> parseMdnsHubHosts(Uint8List packet) {
  final parsed = _MdnsPacket.parse(packet);
  if (parsed == null) return const [];
  return _hubHostsFrom(parsed);
}

/// Runs the LAN discovery sources in order and probes each candidate host.
///
/// mDNS and UDP broadcast are cheap and cover filtered or large subnets; the
/// /24 scan is the bounded fallback when neither announcement arrives. A host
/// that was announced but fails its CA probe must not prevent later sources
/// from being tried.
Future<String?> discoverReachableHubInOrder({
  required Future<List<String>> Function() mdns,
  Future<List<String>> Function()? broadcast,
  required Future<List<String>> Function() lanScan,
  required Future<String?> Function(String host) probe,
}) async {
  final seen = <String>{};
  Future<String?> tryHosts(List<String> hosts) async {
    final unique = hosts.where(seen.add).toList();
    if (unique.isEmpty) return null;
    return firstReachableHost(unique.map(probe).toList());
  }

  final mdnsUrl = await tryHosts(await mdns());
  if (mdnsUrl != null) return mdnsUrl;
  if (broadcast != null) {
    final broadcastUrl = await tryHosts(await broadcast());
    if (broadcastUrl != null) return broadcastUrl;
  }
  return tryHosts(await lanScan());
}

/// Resolves to the first non-null probe result, or null when all probes fail.
Future<String?> firstReachableHost(List<Future<String?>> probes) {
  if (probes.isEmpty) return Future<String?>.value();
  final result = Completer<String?>();
  var pending = probes.length;
  for (final probe in probes) {
    probe.then((value) {
      if (value != null) {
        if (!result.isCompleted) result.complete(value);
      } else if (--pending == 0 && !result.isCompleted) {
        result.complete(null);
      }
    }, onError: (Object _) {
      if (--pending == 0 && !result.isCompleted) result.complete(null);
    });
  }
  return result.future;
}

/// Returns non-link-local IPv4 addresses, skipping IPv6 records.
List<String> selectHubAddresses(Iterable<InternetAddress> addresses) {
  final result = <String>[];
  for (final address in addresses) {
    if (address.type == InternetAddressType.IPv4 &&
        !address.isLinkLocal &&
        !result.contains(address.address)) {
      result.add(address.address);
    }
  }
  return result;
}

/// Queries mDNS on every local IPv4 interface and returns hub IPv4 hosts.
Future<List<String>> discoverHubHostsViaMdns({
  Duration timeout = const Duration(milliseconds: 2000),
}) async {
  final locals = await localIpv4Addresses();
  if (locals.isEmpty) return const [];
  // Return as soon as one interface finds the hub; other sockets expire on
  // their own timeout instead of holding up the login screen.
  final result = Completer<List<String>>();
  var pending = locals.length;
  for (final local in locals) {
    unawaited(_discoverOnInterface(local, timeout).then((hosts) {
      if (hosts.isNotEmpty) {
        if (!result.isCompleted) result.complete(hosts);
      } else if (--pending == 0 && !result.isCompleted) {
        result.complete(const []);
      }
    }, onError: (Object _) {
      if (--pending == 0 && !result.isCompleted) {
        result.complete(const []);
      }
    }));
  }
  return result.future;
}

/// Whether a UDP datagram is a hub discovery beacon reply.
bool isHubBeaconReply(List<int> data) {
  try {
    final decoded = jsonDecode(utf8.decode(data, allowMalformed: true));
    return decoded is Map && decoded['lumina_hub'] == 1;
  } catch (_) {
    return false;
  }
}

/// Sends the UDP discovery probe to the local broadcast domain and returns
/// the IPv4 address of each responding hub.
///
/// Unlike the /24 scan this reaches hubs on any subnet size (the college WiFi
/// is a /18) in one round trip. The responder only reveals the hub address;
/// the app still pins the hub CA before any HTTPS traffic.
Future<List<String>> discoverHubHostsViaUdpBroadcast({
  Duration timeout = const Duration(milliseconds: 1400),
  List<InternetAddress>? localAddresses,
  List<InternetAddress>? targets,
}) async {
  final locals = localAddresses ?? await localIpv4Addresses();
  if (locals.isEmpty) return const [];
  final result = Completer<List<String>>();
  var pending = locals.length;
  for (final local in locals) {
    unawaited(_discoverViaBroadcastOnInterface(local, timeout, targets).then(
      (hosts) {
        if (hosts.isNotEmpty) {
          if (!result.isCompleted) result.complete(hosts);
        } else if (--pending == 0 && !result.isCompleted) {
          result.complete(const []);
        }
      },
      onError: (Object _) {
        if (--pending == 0 && !result.isCompleted) {
          result.complete(const []);
        }
      },
    ));
  }
  return result.future;
}

Future<List<String>> _discoverViaBroadcastOnInterface(
  InternetAddress local,
  Duration timeout,
  List<InternetAddress>? targets,
) async {
  RawDatagramSocket? socket;
  StreamSubscription<RawSocketEvent>? subscription;
  Timer? repeat;
  try {
    socket = await RawDatagramSocket.bind(local, 0);
    socket.broadcastEnabled = true;
    final result = Completer<List<String>>();
    final probe = utf8.encode(kHubDiscoveryProbe);
    final destinations = targets ?? _broadcastTargets(local);
    subscription = socket.listen((event) {
      if (event != RawSocketEvent.read) return;
      final datagram = socket?.receive();
      if (datagram == null || !isHubBeaconReply(datagram.data)) return;
      final host = datagram.address.address;
      if (host.isEmpty) return;
      if (!result.isCompleted) result.complete([host]);
    }, onError: (Object _) {
      if (!result.isCompleted) result.complete(const []);
    });
    void sendProbe() {
      for (final destination in destinations) {
        try {
          socket?.send(probe, destination, kHubDiscoveryPort);
        } catch (_) {}
      }
    }
    sendProbe();
    repeat = Timer.periodic(
      const Duration(milliseconds: 300),
      (_) => sendProbe(),
    );
    return await result.future.timeout(timeout, onTimeout: () => const []);
  } catch (_) {
    return const [];
  } finally {
    repeat?.cancel();
    await subscription?.cancel();
    socket?.close();
  }
}

List<InternetAddress> _broadcastTargets(InternetAddress local) {
  final targets = <InternetAddress>[InternetAddress('255.255.255.255')];
  final parts = local.address.split('.');
  if (parts.length == 4) {
    targets.add(InternetAddress('${parts[0]}.${parts[1]}.${parts[2]}.255'));
  }
  return targets;
}

/// Last-resort discovery when multicast is filtered by the router or phone:
/// probes the local /24 for the hub's plaintext CA endpoint on port 8080.
Future<List<String>> discoverHubHostsViaLanScan({
  Duration timeout = const Duration(milliseconds: 500),
}) async {
  final locals = await localIpv4Addresses();
  final queue = <String>[];
  final seen = <String>{};
  for (final local in locals) {
    final parts = local.address.split('.');
    if (parts.length != 4) continue;
    final first = int.tryParse(parts[0]);
    final second = int.tryParse(parts[1]);
    final isPrivate = first == 10 ||
        (first == 192 && second == 168) ||
        (first == 172 && second != null && second >= 16 && second <= 31);
    if (!isPrivate) continue;
    final prefix = '${parts[0]}.${parts[1]}.${parts[2]}';
    for (var i = 1; i <= 254; i++) {
      final host = '$prefix.$i';
      if (host != local.address && seen.add(host)) queue.add(host);
    }
  }
  if (queue.isEmpty) return const [];
  final matches = <String>[];
  final done = Completer<void>();
  var next = 0;
  var active = 24;
  Future<void> worker() async {
    while (!done.isCompleted && next < queue.length) {
      final host = queue[next++];
      if (await _hasHubCa(host, timeout)) {
        if (!done.isCompleted) {
          matches.add(host);
          done.complete();
        }
        return;
      }
    }
  }

  for (var i = 0; i < active; i++) {
    unawaited(worker().whenComplete(() {
      active--;
      if (active == 0 && !done.isCompleted) done.complete();
    }));
  }
  await done.future;
  return matches;
}

Future<bool> _hasHubCa(String host, Duration timeout) async {
  final client = HttpClient();
  try {
    final request = await client
        .getUrl(Uri.parse('http://$host:8080/tls/hub-ca.crt'))
        .timeout(timeout);
    final response = await request.close().timeout(timeout);
    if (response.statusCode != 200) return false;
    final body =
        await response.transform(utf8.decoder).join().timeout(timeout);
    return body.contains('-----BEGIN CERTIFICATE-----');
  } catch (_) {
    return false;
  } finally {
    client.close(force: true);
  }
}

/// Local Wi-Fi/Ethernet IPv4 addresses, excluding cellular and tunnel links.
Future<List<InternetAddress>> localIpv4Addresses() async {
  try {
    final interfaces = await NetworkInterface.list(
      type: InternetAddressType.IPv4,
    );
    final result = <InternetAddress>[];
    final skip = RegExp(r'^(rmnet|ccmni|pdp|tun|utun|ppp|dummy|lo|v4-|sit|ip6tnl)');
    for (final interface in interfaces) {
      if (skip.hasMatch(interface.name.toLowerCase())) continue;
      for (final address in interface.addresses) {
        if (address.type == InternetAddressType.IPv4 &&
            !address.isLinkLocal &&
            !result.any((existing) => existing.address == address.address)) {
          result.add(address);
        }
      }
    }
    return result;
  } catch (_) {
    return const [];
  }
}

Future<List<String>> _discoverOnInterface(
  InternetAddress local,
  Duration timeout,
) async {
  final firstData = await _queryMdns(local, kHubMdnsService, 12, timeout);
  if (firstData == null) return const [];
  final first = _MdnsPacket.parse(firstData);
  if (first == null) return const [];
  final instances = (first.ptr[kHubMdnsService.toLowerCase()] ?? const [])
      .where((name) =>
          name.toLowerCase().startsWith('$kHubMdnsInstancePrefix.'))
      .toList();
  if (instances.isEmpty) return const [];

  final srv = <String, List<_SrvRecord>>{
    for (final entry in first.srv.entries) entry.key: [...entry.value],
  };
  final ipv4 = <String, Set<String>>{
    for (final entry in first.ipv4.entries) entry.key: {...entry.value},
  };

  Future<void> merge(Uint8List? data) async {
    if (data == null) return;
    final parsed = _MdnsPacket.parse(data);
    if (parsed == null) return;
    for (final entry in parsed.srv.entries) {
      srv.putIfAbsent(entry.key, () => []).addAll(entry.value);
    }
    for (final entry in parsed.ipv4.entries) {
      ipv4.putIfAbsent(entry.key, () => {}).addAll(entry.value);
    }
  }

  for (final instance in instances) {
    final key = instance.toLowerCase();
    if (!srv.containsKey(key)) {
      await merge(await _queryMdns(local, instance, 33, timeout));
    }
    for (final record in srv[key] ?? const <_SrvRecord>[]) {
      if (record.port != kHubServicePort) continue;
      final targetKey = record.target.toLowerCase();
      if (ipv4[targetKey]?.isNotEmpty != true) {
        await merge(await _queryMdns(local, record.target, 1, timeout));
      }
      final hosts = (ipv4[targetKey] ?? const <String>{})
          .where((address) => !address.startsWith('169.254.'))
          .toList();
      if (hosts.isNotEmpty) return hosts;
    }
  }
  return const [];
}

List<String> _hubHostsFrom(_MdnsPacket parsed) {
  final hosts = <String>[];
  for (final targets in parsed.ptr.values) {
    for (final instance in targets) {
      if (!instance.toLowerCase().startsWith('$kHubMdnsInstancePrefix.')) {
        continue;
      }
      for (final record in parsed.srv[instance.toLowerCase()] ?? const []) {
        if (record.port != kHubServicePort) continue;
        for (final address
            in parsed.ipv4[record.target.toLowerCase()] ?? const <String>{}) {
          if (!address.startsWith('169.254.') && !hosts.contains(address)) {
            hosts.add(address);
          }
        }
      }
    }
  }
  return hosts;
}

Future<Uint8List?> _queryMdns(
  InternetAddress local,
  String name,
  int type,
  Duration timeout,
) async {
  RawDatagramSocket? socket;
  StreamSubscription<RawSocketEvent>? subscription;
  Timer? retry;
  try {
    socket = await RawDatagramSocket.bind(local, 0);
    final result = Completer<Uint8List?>();
    final query = _encodeQuery(name, type);
    final destination = InternetAddress(kHubMdnsAddress);
    subscription = socket.listen((event) {
      if (event != RawSocketEvent.read) return;
      final datagram = socket?.receive();
      if (datagram == null) return;
      final data = Uint8List.fromList(datagram.data);
      if (data.length < 12 || (data[2] & 0x80) == 0) return;
      final parsed = _MdnsPacket.parse(data);
      if (parsed == null || !_matchesQuery(parsed, name, type)) return;
      if (!result.isCompleted) result.complete(data);
    }, onError: (Object _) {
      if (!result.isCompleted) result.complete(null);
    });
    socket.send(query, destination, kHubMdnsPort);
    retry = Timer.periodic(const Duration(milliseconds: 400), (_) {
      try {
        socket?.send(query, destination, kHubMdnsPort);
      } catch (_) {}
    });
    return await result.future.timeout(timeout, onTimeout: () => null);
  } catch (_) {
    return null;
  } finally {
    retry?.cancel();
    await subscription?.cancel();
    socket?.close();
  }
}

bool _matchesQuery(_MdnsPacket packet, String name, int type) {
  final key = name.toLowerCase();
  if (type == 12) return packet.ptr.containsKey(key);
  if (type == 33) return packet.srv.containsKey(key);
  if (type == 1) return packet.ipv4.containsKey(key);
  return false;
}

Uint8List _encodeQuery(String name, int type) {
  final bytes = <int>[0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0];
  for (final label in name.split('.').where((part) => part.isNotEmpty)) {
    final encoded = utf8.encode(label);
    bytes.add(encoded.length);
    bytes.addAll(encoded);
  }
  bytes.add(0);
  // QU bit asks responders to unicast the reply to this ephemeral port instead
  // of multicasting on 5353, which Android filters while the phone sleeps.
  bytes.addAll([(type >> 8) & 0xff, type & 0xff, 0x80, 0x01]);
  return Uint8List.fromList(bytes);
}
