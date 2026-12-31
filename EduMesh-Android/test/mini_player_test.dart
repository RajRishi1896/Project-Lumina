import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:video_player/video_player.dart';
import 'package:video_player_platform_interface/video_player_platform_interface.dart';

import 'package:edumesh_android/l10n/app_localizations.dart';
import 'package:edumesh_android/shared/widgets/mini_player_controller.dart';
import 'package:edumesh_android/shared/widgets/mini_player_widget.dart';

class _TestVideoPlayerPlatform extends VideoPlayerPlatform {
  int _nextPlayerId = 0;
  final streams = <int, StreamController<VideoEvent>>{};
  final disposedPlayers = <int>{};
  int viewBuilds = 0;

  @override
  Future<void> init() async {}

  @override
  Future<int?> createWithOptions(VideoCreationOptions options) async {
    final playerId = _nextPlayerId++;
    late final StreamController<VideoEvent> stream;
    stream = StreamController<VideoEvent>(
      sync: true,
      onListen: () {
        scheduleMicrotask(() {
          stream.add(
            VideoEvent(
              eventType: VideoEventType.initialized,
              size: const Size(160, 90),
              duration: const Duration(seconds: 8),
            ),
          );
        });
      },
    );
    streams[playerId] = stream;
    return playerId;
  }

  @override
  Stream<VideoEvent> videoEventsFor(int playerId) => streams[playerId]!.stream;

  @override
  Future<void> dispose(int playerId) async {
    disposedPlayers.add(playerId);
    await streams[playerId]?.close();
  }

  @override
  Future<void> setLooping(int playerId, bool looping) async {}

  @override
  Future<void> setVolume(int playerId, double volume) async {}

  @override
  Future<void> setPlaybackSpeed(int playerId, double speed) async {}

  @override
  Future<void> play(int playerId) async {}

  @override
  Future<void> pause(int playerId) async {}

  @override
  Future<void> seekTo(int playerId, Duration position) async {}

  @override
  Future<Duration> getPosition(int playerId) async => Duration.zero;

  @override
  Widget buildView(int playerId) {
    viewBuilds++;
    return const SizedBox.shrink();
  }
}

void main() {
  setUp(() {
    SharedPreferences.setMockInitialValues({});
    // Reset the singleton state between tests.
    MiniPlayerController().stop();
  });

  tearDown(() {
    MiniPlayerController().stop();
  });

  // -----------------------------------------------------------
  // Controller unit tests
  // -----------------------------------------------------------

  test('fires the transferred completion callback once when video ends', () {
    final ctrl = MiniPlayerController();
    final vc = VideoPlayerController.networkUrl(
      Uri.parse('http://example.com/v.mp4'),
    );
    var completions = 0;

    ctrl.start(
      'T',
      'http://example.com/v.mp4',
      vc,
      onEnded: () => completions++,
    );
    // Repeated adoption must keep the completion callback owned once.
    ctrl.start('T', 'http://example.com/v.mp4', vc);
    ctrl.start('T', 'http://example.com/v.mp4', vc);
    vc.value = const VideoPlayerValue(
      duration: Duration(seconds: 10),
      position: Duration(seconds: 10),
      isInitialized: true,
      isCompleted: true,
    );

    expect(completions, 1);
    expect(ctrl.isActive, false);
    expect(ctrl.videoController, isNull);
  });

  testWidgets('mini-player position ticks do not rebuild the video surface',
      (tester) async {
    final previousPlatform = VideoPlayerPlatform.instance;
    final platform = _TestVideoPlayerPlatform();
    VideoPlayerPlatform.instance = platform;
    addTearDown(() => VideoPlayerPlatform.instance = previousPlatform);

    final controller = VideoPlayerController.networkUrl(
      Uri.parse('https://hub.example/video.mp4'),
    );
    await controller.initialize();

    final mini = MiniPlayerController();
    mini.start('Mini lesson', 'https://hub.example/video.mp4', controller);

    await tester.pumpWidget(
      const MaterialApp(
        localizationsDelegates: AppLocalizations.localizationsDelegates,
        supportedLocales: AppLocalizations.supportedLocales,
        home: Scaffold(body: MiniPlayerWidget()),
      ),
    );
    await tester.pump();
    await tester.pump();

    expect(find.text('Mini lesson'), findsOneWidget);
    final buildsBefore = platform.viewBuilds;
    expect(buildsBefore, greaterThan(0));

    // Position notifications arrive several times per second during playback.
    // They must only update the leaf progress/control widgets, not rebuild the
    // VideoPlayer surface or the whole overlay.
    for (var second = 1; second <= 4; second++) {
      controller.value = controller.value.copyWith(
        position: Duration(seconds: second),
        isPlaying: true,
      );
      await tester.pump();
    }

    expect(platform.viewBuilds, buildsBefore);
    expect(find.text('Mini lesson'), findsOneWidget);

    // Expanded leaf controls still update on ticks without rebuilding the
    // video surface, and error state swaps to the fallback icon.
    mini.expand();
    await tester.pump();
    final buildsExpanded = platform.viewBuilds;
    expect(find.text('0:04 / 0:08'), findsOneWidget);
    controller.value = controller.value.copyWith(
      position: const Duration(seconds: 5),
      isPlaying: true,
    );
    await tester.pump();
    expect(platform.viewBuilds, buildsExpanded);
    expect(find.text('0:05 / 0:08'), findsOneWidget);

    controller.value = controller.value.copyWith(
      errorDescription: 'playback failed',
    );
    await tester.pump();
    expect(find.byType(VideoPlayer), findsNothing);
    expect(find.byIcon(Icons.play_circle_fill), findsOneWidget);

    await tester.pumpWidget(const SizedBox.shrink());
  });
}
