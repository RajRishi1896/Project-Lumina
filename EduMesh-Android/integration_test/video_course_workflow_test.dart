import 'dart:async';
import 'dart:convert';

import 'package:dio/dio.dart';
import 'package:edumesh_android/core/models/course.dart';
import 'package:edumesh_android/core/network/api_client.dart';
import 'package:edumesh_android/core/services/course_service.dart';
import 'package:edumesh_android/core/storage/db_helper.dart';
import 'package:edumesh_android/core/utils/profile_scoped_prefs.dart';
import 'package:edumesh_android/features/auth/data/auth_service.dart';
import 'package:edumesh_android/features/auth/presentation/app_tour_page.dart';
import 'package:edumesh_android/features/auth/presentation/login_page.dart';
import 'package:edumesh_android/features/dashboard/presentation/browse_page.dart';
import 'package:edumesh_android/features/dashboard/presentation/course_player_page.dart';
import 'package:edumesh_android/l10n/app_localizations.dart';
import 'package:edumesh_android/main.dart' show LuminaApp;
import 'package:edumesh_android/pages/app_shell.dart';
import 'package:edumesh_android/shared/services/connectivity_service.dart';
import 'package:edumesh_android/shared/widgets/mini_player_controller.dart';
import 'package:edumesh_android/shared/widgets/resource_thumbnail.dart';
import 'package:edumesh_android/shared/widgets/video_player_page.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:video_player/video_player.dart';

const _hubUrl = String.fromEnvironment('LUMINA_E2E_HUB_URL');
const _hubCaBase64 = String.fromEnvironment('LUMINA_E2E_HUB_CA');
const _username = String.fromEnvironment('LUMINA_E2E_USERNAME');
const _password = String.fromEnvironment('LUMINA_E2E_PASSWORD');
const _adminPassword = String.fromEnvironment('LUMINA_ADMIN_PASSWORD');
const _courseId = String.fromEnvironment('LUMINA_E2E_VIDEO_COURSE_ID');
const _resourceId = String.fromEnvironment('LUMINA_E2E_VIDEO_RESOURCE_ID');
const _nextResourceId =
    String.fromEnvironment('LUMINA_E2E_NEXT_VIDEO_RESOURCE_ID');
const _courseTitle = String.fromEnvironment('LUMINA_E2E_VIDEO_COURSE_TITLE');
const _videoTitle = String.fromEnvironment('LUMINA_E2E_VIDEO_TITLE');
const _nextVideoTitle = String.fromEnvironment('LUMINA_E2E_NEXT_VIDEO_TITLE');
const _pipChannel = MethodChannel('com.edumesh.android/pip');

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets(
    'hub video uses pinned native TLS and course completion survives mini-player handoffs',
    (tester) async {
      _requireBackendConfiguration();
      await _prepareScenario(tester);
      final l10n = await AppLocalizations.delegate.load(const Locale('en'));

      await _mount(tester, isLoggedIn: false);
      await _signInThroughWelcome(tester, l10n);
      await tester.tap(find.text(l10n.bottomNavBrowse));
      await _waitForWidget<BrowsePage>(tester, 'Browse page');

      final courseMatches = find.text(_courseTitle);
      await _waitFor(
          tester, () => courseMatches.evaluate().isNotEmpty, 'video course');
      final course = courseMatches.last;
      await tester.ensureVisible(course);
      await tester.tap(course);
      await _waitForWidget<CoursePlayerPage>(tester, 'course player');
      final nextLessonMatches = find.text(_nextVideoTitle);
      await _waitFor(tester, () => nextLessonMatches.evaluate().isNotEmpty,
          'second sequential lesson');
      final nextLesson = nextLessonMatches.last;
      final nextLessonCards =
          find.ancestor(of: nextLesson, matching: find.byType(ResourceCard));
      await _waitFor(tester, () => nextLessonCards.evaluate().isNotEmpty,
          'second lesson resource card');
      final nextLessonCard = nextLessonCards.last;
      expect(
        find.descendant(
          of: nextLessonCard,
          matching: find.text(l10n.coursePlayerLocked),
        ),
        findsOneWidget,
      );
      final lessonMatches = find.text(_videoTitle);
      await _waitFor(
          tester, () => lessonMatches.evaluate().isNotEmpty, 'video lesson');
      final lesson = lessonMatches.last;
      final lessonCard =
          find.ancestor(of: lesson, matching: find.byType(ResourceCard));
      final startLesson = find.descendant(
          of: lessonCard, matching: find.text(l10n.coursePlayerStart));
      await _waitFor(tester, () => startLesson.evaluate().isNotEmpty,
          'first lesson unlocked after loading progress');
      await tester.ensureVisible(startLesson);
      await tester.tap(startLesson);
      await _waitForWidget<VideoPlayerPage>(tester, 'native video player');

      final minimize = find.byTooltip(l10n.buttonMinimizeVideo).hitTestable();
      await _waitFor(
        tester,
        () => minimize.evaluate().isNotEmpty,
        'ready video minimize action',
        timeout: const Duration(seconds: 45),
      );
      await tester.tap(minimize);
      await _waitFor(
        tester,
        () =>
            MiniPlayerController().isActive &&
            MiniPlayerController().videoController?.value.isInitialized == true,
        'video handed to the in-app mini-player',
      );
      final controller = MiniPlayerController().videoController!;
      await _waitForNativePlayback(
        controller,
        (value) => value.position > Duration.zero,
        'native HTTPS video to advance in the mini-player',
      );
      await _tapButtonSemantics(tester, l10n.semanticsTogglePlay);
      await _waitForNativePlayback(
        controller,
        (value) => !value.isPlaying,
        'video to pause before reopening',
      );

      final miniVideos = find.byType(VideoPlayer);
      await _waitFor(tester, () => miniVideos.evaluate().isNotEmpty,
          'mini-player video tap target');
      final miniVideo = miniVideos.last.hitTestable();
      await _waitFor(tester, () => miniVideo.evaluate().isNotEmpty,
          'visible mini-player video tap target');
      await tester.tap(miniVideo);
      await _waitForWidget<VideoPlayerPage>(tester, 'reopened native video');
      await _waitFor(
        tester,
        () => find
            .byTooltip(l10n.buttonMinimizeVideo)
            .hitTestable()
            .evaluate()
            .isNotEmpty,
        'minimize action after reopening',
      );
      final seekSliders = find.byType(Slider);
      await _waitFor(tester, () => seekSliders.evaluate().isNotEmpty,
          'visible video seek control');
      final seekSlider = seekSliders.last.hitTestable();
      await _waitFor(tester, () => seekSlider.evaluate().isNotEmpty,
          'hit-testable video seek control');
      final seekBounds = tester.getRect(seekSlider);
      await tester.drag(seekSlider, Offset(seekBounds.width * 0.25, 0));
      await tester.tap(find.byTooltip(l10n.buttonMinimizeVideo).hitTestable());
      await _waitFor(
        tester,
        () =>
            MiniPlayerController().isActive &&
            identical(MiniPlayerController().videoController, controller),
        'same native controller transferred back to the mini-player',
      );
      await _tapButtonSemantics(tester, l10n.semanticsTogglePlay);
      await _waitForNativePlayback(
        controller,
        (value) =>
            value.duration > Duration.zero &&
            value.position.inMilliseconds >=
                value.duration.inMilliseconds * 0.4,
        'visible seek control to move toward the middle after resume',
      );

      await _waitForNativePlayback(
        controller,
        (value) => value.isCompleted,
        'video completion after the repeated handoff',
        timeout: const Duration(seconds: 40),
      );
      await _waitFor(
        tester,
        () => !MiniPlayerController().isActive,
        'mini-player to close after video completion',
      );
      await _waitForAsync(
        tester,
        () async {
          final response = await ApiClient.get('/api/courses/$_courseId');
          final progress =
              response.data is Map ? (response.data as Map)['progress'] : null;
          return progress is Map &&
              progress['completed'] == 0 &&
              progress['completed_count'] == 1 &&
              progress['total_resources'] == 2 &&
              progress['current_position'] == 1;
        },
        'first lesson progress on the HTTPS hub',
      );
      final nextStart = find.descendant(
        of: nextLessonCard,
        matching: find.text(l10n.coursePlayerStart),
      );
      await _waitFor(
        tester,
        () => nextStart.evaluate().isNotEmpty,
        'first lesson completion to unlock the next lesson',
      );
      await tester.tap(nextStart);
      await _waitForWidget<VideoPlayerPage>(tester, 'unlocked native video');
      final nextVideos = find.byType(VideoPlayer);
      await _waitFor(tester, () => nextVideos.evaluate().isNotEmpty,
          'unlocked native video surface');
      final nextVideo = nextVideos.last;
      final nextController = tester.widget<VideoPlayer>(nextVideo).controller;
      await _waitForNativePlayback(
        nextController,
        (value) => value.position > Duration.zero,
        'unlocked video playback to advance',
      );
      await nextController.pause();
      await _waitForNativePlayback(
        nextController,
        (value) => !value.isPlaying,
        'unlocked video to pause before seeking',
      );
      final nextSeekSliders = find.byType(Slider);
      await _waitFor(tester, () => nextSeekSliders.evaluate().isNotEmpty,
          'unlocked video seek control');
      final nextSeekSlider = nextSeekSliders.last.hitTestable();
      await _waitFor(tester, () => nextSeekSlider.evaluate().isNotEmpty,
          'hit-testable unlocked video seek control');
      final nextSeekBounds = tester.getRect(nextSeekSlider);
      await tester.drag(
        nextSeekSlider,
        Offset(nextSeekBounds.width * 0.25, 0),
      );
      await nextController.play();
      await _waitForNativePlayback(
        nextController,
        (value) =>
            value.duration > Duration.zero &&
            value.position.inMilliseconds >=
                value.duration.inMilliseconds * 0.4,
        'unlocked video seek control to move toward the middle',
      );
      await _waitForNativePlayback(
        nextController,
        (value) => value.isCompleted,
        'second lesson completion in fullscreen',
        timeout: const Duration(seconds: 40),
      );
      await _waitForAsync(
        tester,
        () async {
          final response = await ApiClient.get('/api/courses/$_courseId');
          final progress =
              response.data is Map ? (response.data as Map)['progress'] : null;
          return progress is Map &&
              progress['completed'] == 1 &&
              progress['completed_count'] == 2 &&
              progress['total_resources'] == 2 &&
              progress['current_position'] == 2;
        },
        'completed two-lesson course progress on the HTTPS hub',
      );

      final db = await DBHelper().database;
      final studentId = await AuthService().getUniqueUserId();
      expect(studentId, isNotNull);
      final rows = await db.query(
        'course_progress',
        where: 'course_id = ? AND student_id = ?',
        whereArgs: [_courseId, studentId],
      );
      expect(rows, hasLength(1));
      expect(rows.single['completed'], 1);
      expect(rows.single['completed_count'], 2);
      expect(rows.single['total_resources'], 2);
      expect(rows.single['current_position'], 2);
      await tester
          .tap(find.byTooltip(l10n.tooltipBackToResource).hitTestable());
      await _waitFor(
        tester,
        () => find.text(l10n.coursePlayerCompleted).evaluate().isNotEmpty,
        'completed course UI after returning from the second lesson',
      );
      expect(
        await ProfileScopedPrefs.getStringList(courseDonePrefsKey(_courseId)),
        containsAll([_resourceId, _nextResourceId]),
      );
      expect(find.text(l10n.coursePlayerCompleted), findsWidgets);

      // Another device has already completed the course; this cache is behind.
      await tester.pumpWidget(const SizedBox.shrink());
      await db.update('course_progress', {
        'completed': 0,
        'completed_count': 0,
        'current_position': 1,
      }, where: 'course_id = ? AND student_id = ?',
          whereArgs: [_courseId, studentId]);
      await CourseService().loadEnrolledCourses();
      final restored = await db.query('course_progress',
          where: 'course_id = ? AND student_id = ?',
          whereArgs: [_courseId, studentId]);
      expect(restored.single['completed_count'], 2);
      expect(restored.single['completed'], 1);
      expect(restored.single['current_position'], 1);

      final teacherLogin = await ApiClient.dio.post('/token',
          data: {'username': 'admin', 'password': _adminPassword},
          options: Options(contentType: Headers.formUrlEncodedContentType));
      final teacherToken = teacherLogin.data['access_token'];
      if (teacherToken is! String) throw TestFailure('Missing teacher token.');
      final teacherOptions =
          Options(headers: {'Authorization': 'Bearer $teacherToken'});
      final other = await ApiClient.dio.post('/api/teacher/courses',
          data: {'title': 'Other published course', 'subject': 'General',
            'grade': 9, 'language': 'en'}, options: teacherOptions);
      final otherId = other.data['id'];
      await ApiClient.dio.post('/api/teacher/courses/$otherId/quiz',
          data: {'title': 'Other quiz', 'questions': [{
            'id': 'one', 'type': 'mcq', 'question': '1+1?',
            'options': ['2', '3'], 'correct_answer': 0,
          }]}, options: teacherOptions);
      await ApiClient.dio.post('/api/teacher/courses/$otherId/publish',
          options: teacherOptions);
      await ApiClient.dio.post('/api/teacher/courses/$_courseId/publish',
          options: teacherOptions);
      try {
        final catalog = await CourseService().fetchCatalog();
        expect(catalog.any((course) => course.id == _courseId), isFalse);
        expect((await CourseService().getCachedCatalog())
            .any((course) => course.id == _courseId), isFalse);
        expect(await db.query('course_progress',
            where: 'course_id = ? AND student_id = ?',
            whereArgs: [_courseId, studentId]), hasLength(1));
        final cached = await CourseService().getCachedCourseDetail(_courseId);
        expect(cached?['resources'], hasLength(2));
        await ApiClient.dio.post('/api/teacher/courses/$otherId/publish',
            options: teacherOptions);
        expect(await CourseService().fetchCatalog(), isEmpty);
      } finally {
        await ApiClient.dio.post('/api/teacher/courses/$_courseId/publish',
            options: teacherOptions);
      }
    },
  );
}

void _requireBackendConfiguration() {
  final required = {
    'LUMINA_E2E_HUB_URL': _hubUrl,
    'LUMINA_E2E_HUB_CA': _hubCaBase64,
    'LUMINA_E2E_USERNAME': _username,
    'LUMINA_E2E_PASSWORD': _password,
    'LUMINA_ADMIN_PASSWORD': _adminPassword,
    'LUMINA_E2E_VIDEO_COURSE_ID': _courseId,
    'LUMINA_E2E_VIDEO_RESOURCE_ID': _resourceId,
    'LUMINA_E2E_NEXT_VIDEO_RESOURCE_ID': _nextResourceId,
    'LUMINA_E2E_VIDEO_COURSE_TITLE': _courseTitle,
    'LUMINA_E2E_VIDEO_TITLE': _videoTitle,
    'LUMINA_E2E_NEXT_VIDEO_TITLE': _nextVideoTitle,
  };
  final missing = required.entries
      .where((entry) => entry.value.trim().isEmpty)
      .map((entry) => entry.key)
      .toList();
  if (missing.isNotEmpty) {
    throw StateError(
      'Missing real-hub integration defines: ${missing.join(', ')}',
    );
  }
  if (!_hubUrl.startsWith('https://') ||
      !_username.startsWith('e2e_') ||
      _resourceId == _courseId ||
      _resourceId == _nextResourceId ||
      _courseId == _nextResourceId) {
    throw StateError(
        'The video journey requires a pinned HTTPS hub and synthetic fixtures.');
  }
}

Future<void> _prepareScenario(WidgetTester tester) async {
  await tester.pumpWidget(const SizedBox.shrink());
  final auth = AuthService();
  final activeUsername = await auth.getLoggedUsername();
  if (activeUsername != null) {
    if (!activeUsername.startsWith('e2e_')) {
      throw StateError('Refusing to replace a non-fixture active profile.');
    }
    if (!await auth.logoutLocal()) {
      throw StateError(
          'Could not return the synthetic profile to the login screen.');
    }
  }

  final prefs = await SharedPreferences.getInstance();
  await prefs.setBool(AppTourPage.seenPrefKey, true);
  await prefs.setString('app_locale', 'en');
  tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(
    _pipChannel,
    (call) async => false,
  );
  addTearDown(() => tester.binding.defaultBinaryMessenger
      .setMockMethodCallHandler(_pipChannel, null));

  ApiClient.resetResolutionForTesting(_hubUrl);
  await ApiClient.pinHubCertificateForTesting(
    Uri.parse(_hubUrl).host,
    utf8.decode(base64.decode(_hubCaBase64)),
  );
  ConnectivityService().start();
  final online = await ConnectivityService().ping(
    timeout: const Duration(seconds: 12),
  );
  if (!online) {
    throw StateError('The configured HTTPS hub did not answer /ping.');
  }
  await _waitForAsync(
    tester,
    () async => ConnectivityService().isOnline,
    'connectivity monitor to confirm the HTTPS hub',
  );
}

Future<void> _mount(WidgetTester tester, {required bool isLoggedIn}) async {
  await tester.pumpWidget(const SizedBox.shrink());
  await tester
      .pumpWidget(ProviderScope(child: LuminaApp(isLoggedIn: isLoggedIn)));
  if (isLoggedIn) await _waitForWidget<AppShell>(tester, 'application shell');
}

Future<void> _signInThroughWelcome(
  WidgetTester tester,
  AppLocalizations l10n,
) async {
  final enterPortal = find.text(l10n.ctaEnterPortal);
  await _waitFor(
      tester, () => enterPortal.evaluate().isNotEmpty, 'welcome action');
  await tester.ensureVisible(enterPortal);
  await tester.tap(enterPortal);
  await _waitForWidget<LoginPage>(tester, 'login page');
  final username = find.byWidgetPredicate(
    (widget) =>
        widget is TextField && widget.decoration?.hintText == l10n.hintUsername,
  );
  final password = find.byWidgetPredicate(
    (widget) =>
        widget is TextField &&
        widget.decoration?.hintText == l10n.labelPassword,
  );
  final loginToggle = find.text(l10n.toggleToLogin);
  if (loginToggle.evaluate().isNotEmpty) await tester.tap(loginToggle);
  await _waitFor(
    tester,
    () => username.evaluate().isNotEmpty && password.evaluate().isNotEmpty,
    'login input fields',
  );
  await tester.enterText(username, _username);
  await tester.enterText(password, _password);
  await tester.tap(find.text(l10n.buttonLogin));
  await _waitForWidget<AppShell>(
    tester,
    'signed-in application shell',
    timeout: const Duration(seconds: 45),
  );
  if (await AuthService().getLoggedUsername() != _username) {
    throw StateError(
        'The synthetic video student did not become the active profile.');
  }
}

Future<void> _waitForWidget<T extends Widget>(
  WidgetTester tester,
  String description, {
  Duration timeout = const Duration(seconds: 30),
}) async {
  await _waitFor(
      tester, () => find.byType(T).evaluate().isNotEmpty, description,
      timeout: timeout);
}

Future<void> _waitFor(
  WidgetTester tester,
  bool Function() condition,
  String description, {
  Duration timeout = const Duration(seconds: 30),
}) async {
  final watch = Stopwatch()..start();
  while (!condition()) {
    if (watch.elapsed >= timeout) {
      throw TestFailure('Timed out waiting for $description.');
    }
    await tester.pump(const Duration(milliseconds: 100));
  }
}

Future<void> _waitForAsync(
  WidgetTester tester,
  Future<bool> Function() condition,
  String description, {
  Duration timeout = const Duration(seconds: 30),
}) async {
  final watch = Stopwatch()..start();
  while (watch.elapsed < timeout) {
    final result = await condition().timeout(
      timeout - watch.elapsed,
      onTimeout: () => false,
    );
    if (result) return;
    await tester.pump(const Duration(milliseconds: 100));
  }
  throw TestFailure('Timed out waiting for $description.');
}

Future<void> _waitForNativePlayback(
  VideoPlayerController controller,
  bool Function(VideoPlayerValue value) condition,
  String description, {
  Duration timeout = const Duration(seconds: 12),
}) async {
  if (condition(controller.value)) return;
  final reached = Completer<void>();
  void check() {
    if (!reached.isCompleted && condition(controller.value)) reached.complete();
  }

  controller.addListener(check);
  try {
    check();
    await reached.future.timeout(
      timeout,
      onTimeout: () {
        final value = controller.value;
        throw TestFailure(
          'Timed out waiting for $description '
          '(position ${value.position.inMilliseconds}ms of '
          '${value.duration.inMilliseconds}ms; playing=${value.isPlaying}).',
        );
      },
    );
  } finally {
    controller.removeListener(check);
  }
}

Future<void> _tapButtonSemantics(WidgetTester tester, String label) async {
  final buttons = find.byWidgetPredicate(
    (widget) =>
        widget is Semantics &&
        widget.properties.label == label &&
        widget.properties.button == true,
  );
  if (buttons.evaluate().isEmpty) {
    final videos = find.byType(VideoPlayer);
    await _waitFor(tester, () => videos.evaluate().isNotEmpty,
        'video surface while revealing controls');
    final visibleVideos = videos.hitTestable();
    await _waitFor(tester, () => visibleVideos.evaluate().isNotEmpty,
        'visible video surface while revealing controls');
    await tester.tap(visibleVideos.last);
  }
  await _waitFor(tester, () => buttons.evaluate().isNotEmpty,
      'video button semantics "$label"');
  final visibleButtons = buttons.hitTestable();
  await _waitFor(tester, () => visibleButtons.evaluate().isNotEmpty,
      'visible video button semantics "$label"');
  await tester.tap(visibleButtons.last);
}
