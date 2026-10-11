import 'dart:convert';
import 'dart:io';

import 'package:edumesh_android/core/models/zim_article_model.dart';
import 'package:edumesh_android/core/network/api_client.dart';
import 'package:edumesh_android/core/services/course_service.dart';
import 'package:edumesh_android/core/services/flashcard_service.dart';
import 'package:edumesh_android/core/services/recent_resources.dart';
import 'package:edumesh_android/core/storage/db_helper.dart';
import 'package:edumesh_android/features/auth/data/auth_service.dart';
import 'package:edumesh_android/features/auth/presentation/app_tour_page.dart';
import 'package:edumesh_android/features/auth/presentation/login_page.dart';
import 'package:edumesh_android/features/auth/presentation/profile_picker_page.dart';
import 'package:edumesh_android/features/dashboard/presentation/browse_page.dart';
import 'package:edumesh_android/features/dashboard/presentation/dashboard_page.dart';
import 'package:edumesh_android/features/dashboard/presentation/flashcard_deck_list_page.dart';
import 'package:edumesh_android/features/dashboard/presentation/flashcard_edit_page.dart';
import 'package:edumesh_android/features/dashboard/presentation/flashcard_flip_card.dart';
import 'package:edumesh_android/features/dashboard/presentation/flashcard_study_page.dart';
import 'package:edumesh_android/features/dashboard/presentation/resource_detail_page.dart';
import 'package:edumesh_android/l10n/app_localizations.dart';
import 'package:edumesh_android/main.dart' show LuminaApp;
import 'package:edumesh_android/pages/app_shell.dart';
import 'package:edumesh_android/shared/services/connectivity_service.dart';
import 'package:edumesh_android/shared/services/download_service.dart';
import 'package:edumesh_android/shared/services/zim_sync_service.dart';
import 'package:edumesh_android/shared/widgets/offline_library_page.dart';
import 'package:edumesh_android/shared/widgets/pdf_viewer_page.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

const _hubUrl = String.fromEnvironment('LUMINA_E2E_HUB_URL');
/// Base64 preserves PEM newlines passed through --dart-define.
const _hubCaBase64 = String.fromEnvironment('LUMINA_E2E_HUB_CA');
const _primaryUsername = String.fromEnvironment('LUMINA_E2E_USERNAME');
const _secondUsername = String.fromEnvironment('LUMINA_E2E_SECOND_USERNAME');
const _password = String.fromEnvironment('LUMINA_E2E_PASSWORD');
const _resourceId = String.fromEnvironment('LUMINA_E2E_RESOURCE_ID');
const _resourceTitle = String.fromEnvironment('LUMINA_E2E_RESOURCE_TITLE');

const _deckTitle = 'E2E offline replay deck';
const _cardFront = 'What must survive reconnect?';
const _cardBack = 'The saved answer.';

final _fixtureUsernames = {
  _primaryUsername,
  if (_secondUsername != _primaryUsername) _secondUsername,
};

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets(
    'profile switch keeps a real downloaded lesson isolated and available offline',
    (tester) async {
      _requireBackendConfiguration();
      await _prepareScenario(tester);
      final l10n = await _englishL10n();

      await _mount(tester, isLoggedIn: false);
      await _signInThroughWelcome(tester, _primaryUsername, l10n);
      await _openBrowseLesson(tester, l10n);
      await tester.pageBack();
      await _waitForWidget<BrowsePage>(
          tester, 'browse page after opening lesson');
      await _waitForAsync(
        tester,
        () async => (await RecentResources.load())
            .any((item) => item['id'] == _resourceId),
        'resource visit in the profile-scoped recent list',
      );

      // The ResourceDetailPage is reached through Dashboard's Recently Viewed
      // card; remounting also verifies the persisted visit survives reopening.
      await _mount(tester, isLoggedIn: true);
      await _waitFor(
        tester,
        () => find.text(_resourceTitle).evaluate().isNotEmpty,
        'recent resource rendered after app remount',
      );
      final recentResource = find.text(_resourceTitle).last;
      await tester.ensureVisible(recentResource);
      await tester.tap(recentResource);
      await _waitForWidget<ResourceDetailPage>(tester, 'resource detail page');
      final downloadActions = find.byTooltip(l10n.dialogDownloadTitle);
      await _waitFor(
        tester,
        () => downloadActions.evaluate().isNotEmpty,
        'resource download action',
      );
      await tester.tap(downloadActions.first);
      await _waitForWidget<AlertDialog>(tester, 'download confirmation');
      await tester.tap(find.text(l10n.dialogDownloadButton).last);
      await _waitForAsync(
        tester,
        () async {
          final item = await DBHelper().getDownloadedResource(_resourceId);
          final localPath = item?['local_path']?.toString() ?? '';
          return localPath.isNotEmpty &&
              await File(localPath).exists() &&
              await File(localPath).length() > 0;
        },
        'real resource download and SQLite tracking',
        timeout: const Duration(seconds: 90),
      );

      await tester.pageBack();
      await _waitForWidget<DashboardPage>(
          tester, 'dashboard before profile switch');
      await _tapSemantics(tester, l10n.semanticsProfileSwitcher);
      await _waitForWidget<ProfilePickerPage>(tester, 'profile picker');
      final addProfile = find.text(l10n.profilePickerAddProfile);
      await _waitFor(tester, () => addProfile.evaluate().isNotEmpty,
          'Add profile action');
      await tester.ensureVisible(addProfile);
      await tester.tap(addProfile);
      await _waitForWidget<LoginPage>(tester, 'add-profile login');
      await _signIn(tester, _secondUsername, l10n);
      await _waitForAsync(
        tester,
        () async => await AuthService().getLoggedUsername() == _secondUsername,
        'second profile sign-in',
      );

      await _openDownloads(tester, l10n);
      await _waitForWidget<OfflineLibraryPage>(
          tester, 'second profile Downloads');
      await _waitFor(
        tester,
        () => find.text(l10n.emptyOfflineLibraryMessage).evaluate().isNotEmpty,
        'empty Downloads state for the second profile',
      );
      expect(find.text(_resourceTitle), findsNothing);
      final downloadsBack = find.descendant(
        of: find.byType(OfflineLibraryPage),
        matching: find.byIcon(Icons.arrow_back),
      );
      await _waitFor(tester, () => downloadsBack.evaluate().isNotEmpty,
          'Downloads back action');
      await tester.tap(downloadsBack);
      await _waitForWidget<DashboardPage>(
          tester, 'dashboard after second-profile Downloads');

      await _tapSemantics(tester, l10n.semanticsProfileSwitcher);
      await _waitForWidget<ProfilePickerPage>(
          tester, 'profile picker for return');
      final primaryProfile = find.text('@$_primaryUsername');
      await _waitFor(tester, () => primaryProfile.evaluate().isNotEmpty,
          'original profile in picker');
      await tester.ensureVisible(primaryProfile);
      await tester.tap(primaryProfile);
      await _waitForAsync(
        tester,
        () async => await AuthService().getLoggedUsername() == _primaryUsername,
        'switch back to the original profile',
      );
      await _waitForWidget<AppShell>(tester, 'original profile shell');

      await _setHubUnavailable(tester);
      await _openDownloads(tester, l10n);
      await _waitForWidget<OfflineLibraryPage>(tester, 'offline Downloads');
      await _waitFor(tester, () => find.text(_resourceTitle).evaluate().isNotEmpty,
          'downloaded lesson in offline Downloads');
      final downloadedResource = find.text(_resourceTitle);
      await tester.ensureVisible(downloadedResource);
      await tester.tap(downloadedResource);
      await _waitForWidget<PdfViewerPage>(tester, 'locally opened PDF');
      await _waitFor(
        tester,
        () => find.text(l10n.pdfPageOfLabel(1, 1)).evaluate().isNotEmpty,
        'rendered offline PDF page',
      );
      expect(ConnectivityService().isOnline, isFalse);

      await _useLiveHub();
      ConnectivityService().start();
      await _waitForAsync(
        tester,
        () async => ConnectivityService().isOnline,
        'hub restored after offline library check',
      );
    },
  );

  testWidgets(
    'flashcard submission survives hub outage and database reopen then replays',
    (tester) async {
      _requireBackendConfiguration();
      await _prepareScenario(tester);
      final l10n = await _englishL10n();

      await _mount(tester, isLoggedIn: false);
      await _signInThroughWelcome(tester, _primaryUsername, l10n);
      await _tapSemantics(tester, l10n.flashcardMyDecks);
      await _waitForWidget<FlashcardDeckListPage>(tester, 'flashcard library');
      await _tapSemantics(tester, l10n.flashcardNewDeck);
      await _waitForWidget<FlashcardEditPage>(tester, 'new deck editor');

      final titleField = _editorField(maxLength: 80);
      final frontField = _editorField(maxLines: 2);
      final backField = _editorField(maxLines: 3);
      await _waitFor(
        tester,
        () => [titleField, frontField, backField]
            .every((field) => field.evaluate().isNotEmpty),
        'new deck editor fields',
      );
      await tester.enterText(titleField, _deckTitle);
      await tester.enterText(frontField, _cardFront);
      await tester.enterText(backField, _cardBack);
      await tester.tap(find.text(l10n.flashcardSaveDeck));
      await _waitForAsync(
        tester,
        () async => (await FlashcardService().listDecks()).any(
          (deck) =>
              deck.title == _deckTitle &&
              deck.cards.length == 1 &&
              deck.cards.single.front == _cardFront &&
              deck.cards.single.back == _cardBack,
        ),
        'saved deck and card in local SQLite',
      );
      await tester.pageBack();
      await _waitForWidget<FlashcardDeckListPage>(
          tester, 'flashcard library after saving deck');
      final savedDeck = _deckTitleInLibrary();
      await _waitFor(tester, () => savedDeck.evaluate().isNotEmpty,
          'deck in My Decks');
      await tester.ensureVisible(savedDeck);
      await tester.tap(savedDeck);
      await _waitForWidget<FlashcardStudyPage>(
          tester, 'flashcard study page before quick return');
      await tester.pageBack();
      await _waitForWidget<FlashcardDeckListPage>(
          tester, 'flashcard library after quick return');
      await _waitFor(
        tester,
        () => savedDeck.evaluate().isNotEmpty,
        'deck after quick return',
      );
      await tester.ensureVisible(savedDeck);
      await tester.tap(savedDeck);
      await _waitForWidget<FlashcardStudyPage>(tester, 'flashcard study page');
      await _waitFor(
        tester,
        () => find.byType(FlashcardFlipCard).evaluate().isNotEmpty,
        'loaded flashcard',
      );
      await tester.tap(find.byType(FlashcardFlipCard));
      await _waitFor(
          tester,
          () => find.text(l10n.flashcardGood).evaluate().isNotEmpty,
          'self-grading controls');
      await tester.tap(find.text(l10n.flashcardGood));
      await _waitFor(
          tester,
          () => find.text(l10n.flashcardSessionComplete).evaluate().isNotEmpty,
          'completed study session');
      await tester.tap(find.text(l10n.buttonContinue));
      await _waitForWidget<FlashcardDeckListPage>(
          tester, 'flashcard library after study');
      final editDeckActions = find.byIcon(Icons.edit_outlined);
      await _waitFor(tester, () => editDeckActions.evaluate().isNotEmpty,
          'deck edit action');
      await tester.ensureVisible(editDeckActions.first);
      await tester.tap(editDeckActions.first);
      await _waitForWidget<FlashcardEditPage>(tester, 'deck details');
      final offlineBaseUrl = await _setHubUnavailable(tester);
      final deckActions = find.byType(PopupMenuButton<String>).hitTestable();
      await _waitFor(tester, () => deckActions.evaluate().isNotEmpty,
          'deck actions menu');
      await tester.tap(deckActions.first);
      final sendDeckItem = find.text(l10n.flashcardDeckSent);
      await _waitFor(tester, () => sendDeckItem.evaluate().isNotEmpty,
          'Send deck menu item');
      await tester.tap(sendDeckItem.last);
      await _waitForAsync(
        tester,
        () async => (await _localSubmission(_deckTitle)) != null,
        'persist-first local submission',
      );

      final beforeRestart = await _localSubmission(_deckTitle);
      expect(beforeRestart, isNotNull);
      final pendingBefore = await _pendingFlashcardMutation();
      expect(pendingBefore, isNotNull);

      // A database close and app widget remount exercise durable SQLite state;
      // this is deliberately not described as an OS-process restart.
      await tester.pumpWidget(const SizedBox.shrink());
      await DBHelper().closeAll();
      ApiClient.resetResolutionForTesting(offlineBaseUrl);
      await _mount(tester, isLoggedIn: true);
      final afterRestart = await _localSubmission(_deckTitle);
      expect(afterRestart, isNotNull);
      expect(afterRestart!['id'], beforeRestart!['id']);
      expect(afterRestart['payload_json'], beforeRestart['payload_json']);
      final pendingAfter = await _pendingFlashcardMutation();
      expect(pendingAfter?['body'], pendingBefore!['body']);

      await _tapSemantics(tester, l10n.flashcardMyDecks);
      await _waitForWidget<FlashcardDeckListPage>(
          tester, 'persisted deck after remount');
      final persistedDeck = _deckTitleInLibrary();
      await _waitFor(tester, () => persistedDeck.evaluate().isNotEmpty,
          'persisted deck rendered after remount');

      await _useLiveHub();
      ConnectivityService().start();
      await _waitForAsync(
        tester,
        () async =>
            ConnectivityService().isOnline &&
            await _pendingFlashcardMutation() == null,
        'queued submission replay after hub recovery',
        timeout: const Duration(seconds: 60),
      );

      final submissions = await ApiClient.get('/api/flashcards/my-submissions');
      expect(submissions.data, isA<List<dynamic>>());
      final matching = (submissions.data as List)
          .whereType<Map>()
          .where((row) =>
              row['client_submission_id'] == beforeRestart['id'] &&
              row['title'] == _deckTitle)
          .toList();
      expect(matching, hasLength(1));
    },
  );

  testWidgets(
    'Android SQLite keeps ZIM identity and cached local service mappings',
    (tester) async {
      _requireBackendConfiguration();
      await _prepareScenario(tester);

      expect(await AuthService().getLoggedUsername(), isNull);
      expect(await AuthService().getUniqueUserId(), isNull);
      expect(DBHelper().activeProfileStorageKey, 'anonymous');

      final db = await DBHelper().database;
      const courseId = 'integration_general_grade_course';
      const articleId = 'integration_shared_article';
      String? deckId;
      try {
        await db.delete('courses', where: 'id = ?', whereArgs: [courseId]);
        await db.delete('zim_articles_local',
            where: 'article_id = ?', whereArgs: [articleId]);
        for (final archiveId in [
          'integration_archive_a',
          'integration_archive_b'
        ]) {
          ZimSyncService.instance
              .unmarkDownloaded(articleId, archiveId: archiveId);
        }
        final priorDecks = await db.query(
          'flashcard_decks_local',
          columns: ['id'],
          where: 'title = ?',
          whereArgs: ['SQLite subject round trip'],
        );
        for (final row in priorDecks) {
          await FlashcardService().deleteDeck(row['id'] as String);
        }
        await db.insert('courses', {
          'id': courseId,
          'title': 'General grade course',
          'description': 'SQLite/service integration row',
          'subject': 'Science',
          'grade': 'General',
          'language': 'en',
          'published': 1,
          'synced_at': DateTime.now().millisecondsSinceEpoch,
        });
        final cachedCourse = (await CourseService().getCachedCatalog())
            .singleWhere((course) => course.id == courseId);
        expect(cachedCourse.grade, 0);
        expect(cachedCourse.published, 1);

        final createdDeckId = await FlashcardService().createDeck(
          'SQLite subject round trip',
          'General',
          [(front: 'front', back: 'back')],
        );
        deckId = createdDeckId;
        final decks = await FlashcardService().listDecks();
        expect(
          decks.singleWhere((deck) => deck.id == createdDeckId).subject,
          'General',
        );

        await ZimSyncService.instance.markDownloaded(
          articleId,
          archiveId: 'integration_archive_a',
          title: 'Article from archive A',
        );
        await ZimSyncService.instance.markDownloaded(
          articleId,
          archiveId: 'integration_archive_b',
          title: 'Article from archive B',
        );
        final articleRows = await db.query(
          'zim_articles_local',
          where: 'article_id = ?',
          whereArgs: [articleId],
          orderBy: 'archive_id',
        );
        expect(articleRows, hasLength(2));
        expect(articleRows.map((row) => row['archive_id']),
            ['integration_archive_a', 'integration_archive_b']);
        final articleKeys = articleRows
            .map((row) => ZimArticleKey(
                  archiveId: row['archive_id'] as String,
                  articleId: row['article_id'] as String,
                ).resourceId)
            .toSet();
        expect(articleKeys, hasLength(2));
        expect(await DBHelper().getDownloadedZimArticleIds(database: db),
            containsAll(articleKeys));
        await ZimSyncService.instance.removeDownloaded(
          articleId,
          archiveId: 'integration_archive_a',
        );
        await ZimSyncService.instance.loadDownloadedIds();
        final remainingArticle = const ZimArticleKey(
          archiveId: 'integration_archive_b',
          articleId: articleId,
        ).resourceId;
        expect(await DBHelper().getDownloadedZimArticleIds(database: db),
            contains(remainingArticle));
        expect(ZimSyncService.instance.downloadedIds.intersection(articleKeys),
            {remainingArticle});
      } finally {
        if (deckId != null) await FlashcardService().deleteDeck(deckId);
        await db.delete('courses', where: 'id = ?', whereArgs: [courseId]);
        await db.delete('zim_articles_local',
            where: 'article_id = ?', whereArgs: [articleId]);
        for (final archiveId in [
          'integration_archive_a',
          'integration_archive_b',
        ]) {
          ZimSyncService.instance.unmarkDownloaded(
            articleId,
            archiveId: archiveId,
          );
        }
      }
    },
  );
}

void _requireBackendConfiguration() {
  final required = {
    'LUMINA_E2E_HUB_URL': _hubUrl,
    'LUMINA_E2E_HUB_CA': _hubCaBase64,
    'LUMINA_E2E_USERNAME': _primaryUsername,
    'LUMINA_E2E_SECOND_USERNAME': _secondUsername,
    'LUMINA_E2E_PASSWORD': _password,
    'LUMINA_E2E_RESOURCE_ID': _resourceId,
    'LUMINA_E2E_RESOURCE_TITLE': _resourceTitle,
  };
  final missing = required.entries
      .where((entry) => entry.value.trim().isEmpty)
      .map((entry) => entry.key)
      .toList();
  if (missing.isNotEmpty) {
    throw StateError(
        'Missing real-hub integration defines: ${missing.join(', ')}');
  }
  if (!_hubUrl.startsWith('https://')) {
    throw StateError('The live hub must serve HTTPS: $_hubUrl');
  }
  if (_primaryUsername == _secondUsername ||
      !_fixtureUsernames.every((username) => username.startsWith('e2e_'))) {
    throw StateError(
        'Integration profiles must be distinct synthetic e2e_* users.');
  }
}

Future<void> _prepareScenario(WidgetTester tester) async {
  // Only remove named test fixtures, and refuse to mutate any other identity.
  await tester.pumpWidget(const SizedBox.shrink());
  await _clearSyntheticFixtureData();

  final prefs = await SharedPreferences.getInstance();
  await prefs.setBool(AppTourPage.seenPrefKey, true);
  await prefs.setString('app_locale', 'en');
  await _useLiveHub();
  ConnectivityService().start();
  final online = await ConnectivityService().ping(
    timeout: const Duration(seconds: 12),
  );
  if (!online) {
    throw StateError('The configured live hub did not answer /ping.');
  }
  await _waitFor(tester, () => ConnectivityService().isOnline,
      'connectivity monitor to confirm the live hub');
}

Future<void> _clearSyntheticFixtureData() async {
  final auth = AuthService();
  final profiles = await auth.getKnownProfiles();
  final unsafe = profiles
      .where((profile) =>
          !_fixtureUsernames.contains(profile['username']?.toString() ?? ''))
      .toList();
  if (unsafe.isNotEmpty) {
    throw StateError(
      'Refusing to reset non-fixture profile identities in Android secure storage.',
    );
  }

  final activeUsername = await auth.getLoggedUsername();
  final activeId = await auth.getUniqueUserId();
  if (activeUsername != null && !_fixtureUsernames.contains(activeUsername)) {
    throw StateError('Refusing to reset active non-fixture profile.');
  }
  if (activeUsername != null && activeId == null) {
    throw StateError('Refusing to reset a fixture profile without its ID.');
  }
  if (activeUsername == null &&
      activeId != null &&
      profiles.every((profile) => profile['userId']?.toString() != activeId)) {
    throw StateError('Refusing to reset an unidentified active profile.');
  }

  final profileIds = <String>{
    for (final profile in profiles)
      if ((profile['userId']?.toString() ?? '').isNotEmpty)
        profile['userId'].toString(),
    if (activeId != null && activeUsername != null) activeId,
  };
  for (final profileId in profileIds) {
    if (await auth.getUniqueUserId() != profileId &&
        !await auth.switchToProfile(profileId)) {
      throw StateError('Could not select synthetic profile for cleanup.');
    }
    await _clearFixtureData();
    // The known-profile guard above restricts this local removal to fixtures.
    if (!await auth.logoutLocal()) {
      throw StateError('Could not clear the selected synthetic profile.');
    }
  }
  if (await auth.getLoggedUsername() != null ||
      await auth.getUniqueUserId() != null ||
      DBHelper().activeProfileStorageKey != 'anonymous') {
    throw StateError(
        'Fixture cleanup did not return storage to the anonymous profile.');
  }
}

/// Removes only this journey's named lesson, deck, and queued submission.
Future<void> _clearFixtureData() async {
  final dbHelper = DBHelper();
  await DownloadService().deleteDownload(_resourceId);
  await dbHelper.removePendingDownload(_resourceId);

  final db = await dbHelper.database;
  final deckRows = await db.query(
    'flashcard_decks_local',
    columns: ['id'],
    where: 'title = ?',
    whereArgs: [_deckTitle],
  );
  final pending = await db.query(
    'pending_mutations',
    columns: ['id', 'body'],
    where: 'endpoint = ? AND method = ?',
    whereArgs: ['/api/flashcards/submit', 'POST'],
  );
  for (final mutation in pending) {
    try {
      final body = jsonDecode(mutation['body']?.toString() ?? '');
      if (body is Map && body['title'] == _deckTitle) {
        await db.delete(
          'pending_mutations',
          where: 'id = ?',
          whereArgs: [mutation['id']],
        );
      }
    } on FormatException {
      continue;
    }
  }
  for (final row in deckRows) {
    final deckId = row['id']?.toString() ?? '';
    if (deckId.isEmpty) continue;
    await FlashcardService().deleteDeck(deckId);
  }
}

Future<AppLocalizations> _englishL10n() =>
    AppLocalizations.delegate.load(const Locale('en'));

/// Replaces the current navigator so a remount starts at the app's root route.
Future<void> _mount(WidgetTester tester, {required bool isLoggedIn}) async {
  await tester.pumpWidget(const SizedBox.shrink());
  await tester.pumpWidget(
    ProviderScope(child: LuminaApp(isLoggedIn: isLoggedIn)),
  );
  if (isLoggedIn) {
    await _waitForWidget<AppShell>(tester, 'application shell');
  }
}

Future<void> _signInThroughWelcome(
  WidgetTester tester,
  String username,
  AppLocalizations l10n,
) async {
  final enterPortal = find.text(l10n.ctaEnterPortal);
  await tester.ensureVisible(enterPortal);
  await tester.tap(enterPortal);
  await _waitForWidget<LoginPage>(tester, 'login page');
  await _signIn(tester, username, l10n);
}

Future<void> _signIn(
  WidgetTester tester,
  String username,
  AppLocalizations l10n,
) async {
  final loginToggle = find.text(l10n.toggleToLogin);
  if (loginToggle.evaluate().isNotEmpty) {
    await tester.tap(loginToggle);
  }
  await _waitFor(
      tester,
      () =>
          _loginField(l10n.hintUsername).evaluate().isNotEmpty &&
          _loginField(l10n.labelPassword).evaluate().isNotEmpty,
      'login input fields');
  await tester.enterText(_loginField(l10n.hintUsername), username);
  await tester.enterText(_loginField(l10n.labelPassword), _password);
  await tester.tap(find.text(l10n.buttonLogin));
  await _waitForWidget<AppShell>(tester, 'signed-in application shell',
      timeout: const Duration(seconds: 45));
}

Future<void> _openDownloads(
  WidgetTester tester,
  AppLocalizations l10n,
) async {
  await _waitForWidget<DashboardPage>(tester, 'dashboard before Downloads');
  final downloads = find.text(l10n.offlineLibraryAppBarTitle);
  final dashboardScrolls = find.descendant(
    of: find.byType(DashboardPage),
    matching: find.byWidgetPredicate(
      (widget) =>
          widget is Scrollable && widget.axisDirection == AxisDirection.down,
    ),
  );
  await _waitFor(tester, () => dashboardScrolls.evaluate().isNotEmpty,
      'dashboard scroll list');
  await tester.scrollUntilVisible(downloads, 300,
      scrollable: dashboardScrolls.first);
  await tester.tap(downloads.first);
}

Future<void> _openBrowseLesson(
  WidgetTester tester,
  AppLocalizations l10n,
) async {
  await tester.tap(find.text(l10n.bottomNavBrowse));
  await _waitForWidget<BrowsePage>(tester, 'Browse page');
  final resourcesTab = find.text(l10n.browseTabResources);
  await tester.tap(resourcesTab);
  await _waitFor(tester, () => find.text(_resourceTitle).evaluate().isNotEmpty,
      'seeded live-hub resource in Browse');
  final resource = find.text(_resourceTitle).first;
  await tester.ensureVisible(resource);
  await tester.tap(resource);
  await _waitForWidget<PdfViewerPage>(tester, 'opened PDF resource');
  await _waitFor(
    tester,
    () => find.text(l10n.pdfPageOfLabel(1, 1)).evaluate().isNotEmpty,
    'rendered PDF page from Browse',
  );
}

Finder _loginField(String hint) => find.byWidgetPredicate(
      (widget) => widget is TextField && widget.decoration?.hintText == hint,
      description: 'login field with hint "$hint"',
    );

/// Uses field limits because the editor labels are siblings, not input decorations.
Finder _editorField({int? maxLength, int? maxLines}) => find.byWidgetPredicate(
      (widget) =>
          widget is TextField &&
          (maxLength == null || widget.maxLength == maxLength) &&
          (maxLines == null || widget.maxLines == maxLines),
      description: 'flashcard editor field',
    );

Finder _deckTitleInLibrary() => find.descendant(
      of: find.byType(FlashcardDeckListPage),
      matching: find.text(_deckTitle),
    );

Future<void> _tapSemantics(WidgetTester tester, String label) async {
  final finder = find.byWidgetPredicate(
    (widget) =>
        widget is Semantics &&
        widget.properties.label == label &&
        widget.properties.button == true,
    description: 'button semantics "$label"',
  );
  await _waitFor(
      tester, () => finder.evaluate().isNotEmpty, 'button semantics "$label"');
  await tester.ensureVisible(finder.first);
  await tester.tap(finder.first);
}

/// Pins the supplied CA for the production HTTPS request path.
Future<void> _useLiveHub() async {
  // Finish outage discovery before replacing the fixture endpoint.
  await ApiClient.maybeReResolve().timeout(const Duration(seconds: 20));
  ApiClient.resetResolutionForTesting(_hubUrl);
  await ApiClient.pinHubCertificateForTesting(
    Uri.parse(_hubUrl).host,
    utf8.decode(base64.decode(_hubCaBase64)),
  );
}

Future<String> _setHubUnavailable(WidgetTester tester) async {
  final probe = await ServerSocket.bind(InternetAddress.loopbackIPv4, 0);
  final url = 'http://127.0.0.1:${probe.port}';
  await probe.close();
  ApiClient.resetResolutionForTesting(url);
  ConnectivityService().start();
  await _waitFor(tester, () => !ConnectivityService().isOnline,
      'ConnectivityService to observe unavailable loopback hub',
      timeout: const Duration(seconds: 25));
  await ApiClient.maybeReResolve(force: true)
      .timeout(const Duration(seconds: 20));
  // Keep later offline actions on loopback after discovery finishes.
  ApiClient.resetResolutionForTesting(url);
  return url;
}

Future<Map<String, Object?>?> _localSubmission(String title) async {
  final db = await DBHelper().database;
  final rows = await db.query(
    'flashcard_submissions_local',
    where: 'deck_id IN (SELECT id FROM flashcard_decks_local WHERE title = ?)',
    whereArgs: [title],
    orderBy: 'submitted_at DESC',
    limit: 1,
  );
  return rows.isEmpty ? null : rows.single;
}

Future<Map<String, Object?>?> _pendingFlashcardMutation() async {
  final db = await DBHelper().database;
  final rows = await db.query(
    'pending_mutations',
    where: 'endpoint = ? AND method = ?',
    whereArgs: ['/api/flashcards/submit', 'POST'],
    orderBy: 'id DESC',
    limit: 1,
  );
  return rows.isEmpty ? null : rows.single;
}

/// Pumps bounded frames until a real app route is mounted or the journey fails.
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
