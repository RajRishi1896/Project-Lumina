import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:video_player/video_player.dart';
import 'package:video_player_platform_interface/video_player_platform_interface.dart';

import 'package:edumesh_android/l10n/app_localizations.dart';
import 'package:edumesh_android/shared/widgets/video_player_page.dart';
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

  test(
      'controller lifecycle: start, expand/collapse/toggle, notifyListeners, and stop',
      () {
    final ctrl = MiniPlayerController();
    expect(ctrl.isActive, false);
    expect(ctrl.isExpanded, false);
    expect(ctrl.videoController, isNull);
    expect(ctrl.title, '');
    expect(ctrl.videoUrl, '');

    var notifyCount = 0;
    void onChanged() => notifyCount++;
    ctrl.addListener(onChanged);

    final vc = VideoPlayerController.networkUrl(
      Uri.parse('http://example.com/video.mp4'),
    );

    ctrl.start('Test Video', 'http://example.com/video.mp4', vc);
    expect(ctrl.isActive, true);
    expect(ctrl.isExpanded, false);
    expect(ctrl.title, 'Test Video');
    expect(ctrl.videoUrl, 'http://example.com/video.mp4');
    expect(identical(ctrl.videoController, vc), true);
    expect(notifyCount, 1);

    ctrl.expand();
    expect(ctrl.isExpanded, true);
    expect(notifyCount, 2);
    ctrl.expand(); // no-op
    expect(ctrl.isExpanded, true);
    expect(notifyCount, 2);

    ctrl.collapse();
    expect(ctrl.isExpanded, false);
    expect(notifyCount, 3);
    ctrl.collapse(); // no-op
    expect(ctrl.isExpanded, false);
    expect(notifyCount, 3);

    ctrl.toggleExpanded();
    expect(ctrl.isExpanded, true);
    ctrl.toggleExpanded();
    expect(ctrl.isExpanded, false);

    ctrl.expand();
    expect(ctrl.isExpanded, true);
    final beforeStopCount = notifyCount;
    ctrl.stop();
    expect(ctrl.isActive, false);
    expect(ctrl.isExpanded, false);
    expect(ctrl.videoController, isNull);
    expect(notifyCount, beforeStopCount + 1);

    ctrl.removeListener(onChanged);
  });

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

  testWidgets('reopened video stays owned and usable after one-shot completion',
      (tester) async {
    tester.binding.defaultBinaryMessenger.setMockMessageHandler(
      'dev.flutter.pigeon.wakelock_plus_platform_interface.WakelockPlusApi.toggle',
      (message) async => const StandardMessageCodec().encodeMessage(
        const <Object?>[],
      ),
    );
    final previousPlatform = VideoPlayerPlatform.instance;
    final platform = _TestVideoPlayerPlatform();
    VideoPlayerPlatform.instance = platform;
    addTearDown(() => VideoPlayerPlatform.instance = previousPlatform);

    final controller = VideoPlayerController.networkUrl(
      Uri.parse('https://hub.example/video.mp4'),
    );
    addTearDown(controller.dispose);
    await controller.initialize();
    final mini = MiniPlayerController();
    var completions = 0;
    mini.start(
      'Course video',
      'https://hub.example/video.mp4',
      controller,
      onEnded: () => completions++,
    );
    final session = mini.takeForFullscreen();

    expect(session, isNotNull);
    expect(mini.isActive, false);
    expect(mini.videoController, isNull);
    controller.value = controller.value.copyWith(
      position: controller.value.duration,
      isPlaying: false,
      isCompleted: true,
    );

    await tester.pumpWidget(
      const MaterialApp(
        localizationsDelegates: AppLocalizations.localizationsDelegates,
        supportedLocales: AppLocalizations.supportedLocales,
        home: Scaffold(body: Text('Course host')),
      ),
    );
    unawaited(
      tester.state<NavigatorState>(find.byType(Navigator)).push<void>(
            MaterialPageRoute<void>(
              builder: (_) => VideoPlayerPage(
                title: session!.title,
                videoUrl: session.videoUrl,
                existingController: session.controller,
                completion: session.completion,
              ),
            ),
          ),
    );
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));
    await tester.pump();

    expect(completions, 1);
    expect(find.byType(VideoPlayerPage), findsOneWidget);
    expect(platform.disposedPlayers, isEmpty);

    controller.value = controller.value.copyWith(
      position: const Duration(seconds: 4),
      isPlaying: true,
      isCompleted: false,
    );
    await tester.pump();
    controller.value = controller.value.copyWith(
      position: controller.value.duration,
      isPlaying: false,
      isCompleted: true,
    );
    await tester.pump();
    expect(completions, 1);
    expect(find.byType(VideoPlayerPage), findsOneWidget);
    expect(platform.disposedPlayers, isEmpty);
  });

  test('start disposes previous controller when replaced', () {
    final ctrl = MiniPlayerController();
    final vc1 = VideoPlayerController.networkUrl(
      Uri.parse('http://example.com/v1.mp4'),
    );
    final vc2 = VideoPlayerController.networkUrl(
      Uri.parse('http://example.com/v2.mp4'),
    );

    ctrl.start('First', 'http://example.com/v1.mp4', vc1);
    ctrl.start('Second', 'http://example.com/v2.mp4', vc2);

    // The old controller should have been disposed; the new one is active.
    expect(ctrl.title, 'Second');
    expect(identical(ctrl.videoController, vc2), true);

    vc2.dispose();
  });

  test('setQuizActive pauses and resumes', () {
    final ctrl = MiniPlayerController();
    final vc = VideoPlayerController.networkUrl(
      Uri.parse('http://example.com/v.mp4'),
    );
    ctrl.start('T', 'http://example.com/v.mp4', vc);

    ctrl.setQuizActive(true);
    expect(ctrl.isQuizActive, true);

    ctrl.setQuizActive(false);
    expect(ctrl.isQuizActive, false);

    vc.dispose();
  });

  test('identical controller is not double-disposed on start', () {
    final ctrl = MiniPlayerController();
    final vc = VideoPlayerController.networkUrl(
      Uri.parse('http://example.com/v.mp4'),
    );
    ctrl.start('T', 'http://example.com/v.mp4', vc);

    int notifyCount = 0;
    void onChanged() => notifyCount++;
    ctrl.addListener(onChanged);

    // Starting with the same controller should not dispose or re-add.
    ctrl.start('T', 'http://example.com/v.mp4', vc);
    // notifyCount should be 1 (from the second start's notifyListeners)
    expect(notifyCount, 1);

    ctrl.stop();
    ctrl.removeListener(onChanged);
    vc.dispose();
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
