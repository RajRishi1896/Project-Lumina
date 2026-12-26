import 'package:flutter_test/flutter_test.dart';

import 'package:edumesh_android/shared/services/connectivity_service.dart';

void main() {
  test('offline heartbeat backs off from 30s to the 5 minute cap', () {
    final delays = [
      for (var failures = 1; failures <= 7; failures++)
        ConnectivityService.heartbeatDelay(
          online: false,
          offlineFailures: failures,
        ).inSeconds,
    ];
    expect(delays, [30, 60, 120, 240, 300, 300, 300]);
    expect(
      ConnectivityService.heartbeatDelay(
        online: true,
        offlineFailures: 7,
      ).inSeconds,
      30,
    );
  });
}
