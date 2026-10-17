import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:edumesh_android/core/models/zim_article_model.dart';
import 'package:edumesh_android/core/network/api_client.dart';
import 'package:edumesh_android/core/services/mutation_queue.dart';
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
import 'package:edumesh_android/shared/services/download_queue.dart';
import 'package:edumesh_android/shared/services/download_service.dart';
import 'package:edumesh_android/shared/services/zim_download_helper.dart';
import 'package:edumesh_android/shared/services/zim_sync_service.dart';
import 'package:edumesh_android/shared/widgets/offline_library_page.dart';
import 'package:edumesh_android/shared/widgets/pdf_viewer_page.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:path/path.dart' show join;
import 'package:sqflite/sqflite.dart';
import 'package:shared_preferences/shared_preferences.dart';

const _hubUrl = String.fromEnvironment('LUMINA_E2E_HUB_URL');

/// Base64 preserves PEM newlines passed through --dart-define.
const _hubCaBase64 = String.fromEnvironment('LUMINA_E2E_HUB_CA');
const _primaryUsername = String.fromEnvironment('LUMINA_E2E_USERNAME');
const _secondUsername = String.fromEnvironment('LUMINA_E2E_SECOND_USERNAME');
const _password = String.fromEnvironment('LUMINA_E2E_PASSWORD');
const _resourceId = String.fromEnvironment('LUMINA_E2E_RESOURCE_ID');
const _resourceTitle = String.fromEnvironment('LUMINA_E2E_RESOURCE_TITLE');

const _primaryQueuedId = 'e2e_pending_primary_clear';
const _secondQueuedId = 'e2e_pending_second_profile';
const _primaryQueuedTitle = 'Primary profile pending download';
const _secondQueuedTitle = 'Second profile pending download';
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
      await _tapMaterialBack(tester);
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

      await _tapMaterialBack(tester);
      await _waitForWidget<DashboardPage>(
          tester, 'dashboard before profile switch');
      await _tapSemantics(tester, l10n.semanticsProfileSwitcher);
      await _waitForWidget<ProfilePickerPage>(tester, 'profile picker');
      final addProfile = find.text(l10n.profilePickerAddProfile);
      await _waitFor(
          tester, () => addProfile.evaluate().isNotEmpty, 'Add profile action');
      await tester.ensureVisible(addProfile);
      await tester.tap(addProfile);
      await _waitForWidget<LoginPage>(tester, 'add-profile login');
      await _signIn(tester, _secondUsername, l10n);
      await _waitForAsync(
        tester,
        () async => await AuthService().getLoggedUsername() == _secondUsername,
        'second profile sign-in',
      );

      await _setHubUnavailable(tester);
      await DBHelper().addPendingDownload(
        _secondQueuedId,
        '/files/$_secondQueuedId.pdf',
        '$_secondQueuedId.pdf',
        title: _secondQueuedTitle,
      );
      await _openDownloads(tester, l10n);
      await _waitForWidget<OfflineLibraryPage>(
          tester, 'second profile Downloads');
      await _waitFor(
        tester,
        () => find.text(_secondQueuedTitle).evaluate().isNotEmpty,
        'second profile pending download from SQLite',
      );
      expect(find.text(_resourceTitle), findsNothing);
      expect(DownloadQueue().active, isNull);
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

      final offlineBaseUrl = await _setHubUnavailable(tester);
      await DBHelper().addPendingDownload(
        _primaryQueuedId,
        '/files/$_primaryQueuedId.pdf',
        '$_primaryQueuedId.pdf',
        title: _primaryQueuedTitle,
      );
      await _openDownloads(tester, l10n);
      await _waitForWidget<OfflineLibraryPage>(tester, 'offline Downloads');
      await _waitFor(
        tester,
        () => find.text(_primaryQueuedTitle).evaluate().isNotEmpty,
        'persisted pending download in the active profile',
      );
      expect(DownloadQueue().active, isNull);

      // Clear memory and reopen SQLite to verify a fresh UI mount only reads
      // persisted work while offline; it must not start the queued downloads.
      await tester.pumpWidget(const SizedBox.shrink());
      DownloadQueue().clear();
      await DBHelper().closeAll();
      ApiClient.resetResolutionForTesting(offlineBaseUrl);
      await _mount(tester, isLoggedIn: true);
      await _openDownloads(tester, l10n);
      await _waitForWidget<OfflineLibraryPage>(
          tester, 'Downloads after database reopen');
      await _waitFor(
        tester,
        () =>
            find.text(_primaryQueuedTitle).evaluate().isNotEmpty &&
            find.text(l10n.downloadQueueClearAll).evaluate().isNotEmpty,
        'persisted queue and Clear All after database reopen',
      );
      expect(DownloadQueue().active, isNull);
      await tester.tap(find.text(l10n.downloadQueueClearAll));
      await _waitForAsync(
        tester,
        () async =>
            !(await DBHelper().getPendingIds()).contains(_primaryQueuedId),
        'Clear All to delete persisted rows for the active profile',
      );
      expect(await DBHelper().getDownloadedResource(_resourceId), isNotNull);

      await _waitFor(
          tester,
          () => find.text(_resourceTitle).evaluate().isNotEmpty,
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

      await _tapMaterialBack(tester);
      await _waitForWidget<OfflineLibraryPage>(
          tester, 'Downloads after closing offline PDF');
      await _tapMaterialBack(tester);
      await _waitForWidget<DashboardPage>(
          tester, 'dashboard before verifying other profile queue');
      await _tapSemantics(tester, l10n.semanticsProfileSwitcher);
      await _waitForWidget<ProfilePickerPage>(
          tester, 'profile picker to verify second profile queue');
      final secondProfile = find.text('@$_secondUsername');
      await _waitFor(tester, () => secondProfile.evaluate().isNotEmpty,
          'second profile in picker after Clear All');
      await tester.ensureVisible(secondProfile);
      await tester.tap(secondProfile);
      await _waitForAsync(
        tester,
        () async => await AuthService().getLoggedUsername() == _secondUsername,
        'switch to second profile after Clear All',
      );
      await _openDownloads(tester, l10n);
      await _waitForWidget<OfflineLibraryPage>(
          tester, 'second profile Downloads after Clear All');
      await _waitFor(
        tester,
        () => find.text(_secondQueuedTitle).evaluate().isNotEmpty,
        'other profile queue retained after Clear All',
      );
      expect(await DBHelper().getPendingIds(), contains(_secondQueuedId));
      await DownloadQueue().cancel(_secondQueuedId);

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
      await _tapMaterialBack(tester);
      await _waitForWidget<FlashcardDeckListPage>(
          tester, 'flashcard library after saving deck');
      final savedDeck = _deckTitleInLibrary();
      await _waitFor(
          tester, () => savedDeck.evaluate().isNotEmpty, 'deck in My Decks');
      await tester.ensureVisible(savedDeck);
      await tester.tap(savedDeck);
      await _waitForWidget<FlashcardStudyPage>(
          tester, 'flashcard study page before quick return');
      await _tapMaterialBack(tester);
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
      await _waitFor(
          tester, () => deckActions.evaluate().isNotEmpty, 'deck actions menu');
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

      await _exerciseVersion20Upgrade();
      expect(DBHelper().activeProfileStorageKey, 'anonymous');
      final db = await DBHelper().database;
      await _exerciseLocalQueueAndZimFailures(tester, db);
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
        const standaloneId = 'integration_standalone_quiz';
        const serverStandaloneId = 'integration_server_standalone_quiz';
        const removedCourseId = 'integration_removed_course';
        const removedCourseResourceId = 'integration_removed_course_quiz';
        const cleanupStudentId = 'integration_orphan_cleanup_student';
        for (final attempt in [
          {
            'id': 'integration_standalone_attempt',
            'course_id': standaloneId,
            'resource_id': standaloneId,
          },
          {
            'id': 'integration_server_standalone_attempt',
            'course_id': '',
            'resource_id': serverStandaloneId,
          },
          {
            'id': 'integration_removed_course_attempt',
            'course_id': removedCourseId,
            'resource_id': removedCourseResourceId,
          },
        ]) {
          await db.insert('quiz_attempts', {
            ...attempt,
            'student_id': cleanupStudentId,
          });
        }
        await DBHelper().deleteOrphanedCourseData();
        final retainedAttempts = await db.query(
          'quiz_attempts',
          columns: ['id'],
          where: 'student_id = ?',
          whereArgs: [cleanupStudentId],
          orderBy: 'id',
        );
        expect(
          retainedAttempts.map((row) => row['id']),
          [
            'integration_server_standalone_attempt',
            'integration_standalone_attempt'
          ],
        );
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
        await db.delete(
          'quiz_attempts',
          where: 'student_id = ?',
          whereArgs: ['integration_orphan_cleanup_student'],
        );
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

Future<void> _exerciseVersion20Upgrade() async {
  final helper = DBHelper();
  final databasesPath = await getDatabasesPath();
  for (final version in [18, 19]) {
    final profileId = 'e2e_schema_upgrade_v$version';
    final path = join(databasesPath, 'lumina_$profileId.db');
    await helper.closeAll();
    await deleteDatabase(path);
    final fixture = await openDatabase(
      path,
      version: version,
      onCreate: _createVersion18Fixture,
    );
    try {
      const legacyArticleId = 'fixture_article';
      const legacyArchiveId = 'fixture_archive';
      const legacyResourceId = 'zim_${legacyArchiveId}_$legacyArticleId';
      await fixture.insert('activity', {
        'resource_id': legacyResourceId,
        'date': DateTime.now().toIso8601String().substring(0, 10),
        'subject': 'Wikipedia',
        'seconds': 12,
      });
      await fixture.insert('bookmarks', {
        'resource_id': legacyResourceId,
        'title': 'Legacy saved article',
        'subject': 'Wikipedia',
        'grade': '',
        'type': 'kiwix',
        'pdf_url': null,
        'bookmarked_at': 123,
      });
      await fixture.insert('downloads', {
        'resource_id': legacyResourceId,
        'local_path': '/preserved/legacy-zim/index.html',
        'title': 'Legacy downloaded article',
        'subject': 'Wikipedia',
        'grade': '',
        'type': 'kiwix',
        'mtime': 1.5,
        'downloaded_at': 124,
        'server_removed': 0,
      });
      await fixture.insert('pending_downloads', {
        'resource_id': legacyResourceId,
        'url': '/zim/page',
        'file_name': 'legacy.html',
        'title': 'Legacy queued article',
        'subject': 'Wikipedia',
        'grade': '',
        'type': 'kiwix',
        'mtime': 1.5,
        'added_at': 125,
        'group_id': '',
        'group_title': '',
      });
      await fixture.insert('pending_mutations', {
        'endpoint': '/integration/preserved',
        'method': 'POST',
        'body': '{"kept":true}',
        'created_at': 126,
        'retries': 2,
        'priority': 'normal',
      });
      await fixture.insert('flashcard_decks_local', {
        'id': 'fixture_deck',
        'title': 'Legacy deck',
        'subject': 'Science',
        'source': 'local',
        'created_at': 127,
        'updated_at': 128,
      });
      await fixture.insert('flashcard_cards_local', {
        'id': 'fixture_card',
        'deck_id': 'fixture_deck',
        'front': 'Old front',
        'back': 'Old back',
        'position': 0,
      });
      await fixture.insert('flashcard_reviews_local', {
        'card_id': 'fixture_card',
        'ease': 2.7,
        'interval_days': 6,
        'due_at': 129,
        'reviews_count': 3,
        'last_reviewed_at': 128,
      });
      await fixture.insert('flashcard_submissions_local', {
        'id': 'fixture_local_submission',
        'deck_id': 'fixture_deck',
        'status': 'pending',
        'reason': '',
        'submitted_at': 130,
      });
      await fixture.insert('zim_articles_local', {
        'article_id': legacyArticleId,
        'title': 'Legacy article',
        'archive_id': legacyArchiveId,
        'path': 'A/legacy',
        'namespace': 'A',
        'has_thumbnail': 1,
        'is_downloaded': 1,
      });
      await fixture.insert('zim_articles_local', {
        'article_id': 'unknown_archive_article',
        'title': 'Article without archive identity',
        'archive_id': null,
        'path': 'A/unknown',
        'namespace': 'A',
        'has_thumbnail': 0,
        'is_downloaded': 1,
      });
    } finally {
      await fixture.close();
    }

    try {
      await helper.switchProfile(profileId);
      final db = await helper.database;
      expect(await db.getVersion(), 20);

      const articleId = 'fixture_article';
      const archiveId = 'fixture_archive';
      final currentResourceId = const ZimArticleKey(
        archiveId: archiveId,
        articleId: articleId,
      ).resourceId;
      expect(await helper.getBookmarkedIds(), contains(currentResourceId));
      expect(await helper.getPendingIds(), contains(currentResourceId));
      expect(await helper.getDownloadedZimArticleIds(),
          contains(currentResourceId));
      expect(
          await db.query('activity',
              columns: ['resource_id'],
              where: 'subject = ?',
              whereArgs: ['Wikipedia']),
          [
            {'resource_id': currentResourceId},
          ]);
      final download = await helper.getDownloadedResource(currentResourceId);
      expect(download?['local_path'], '/preserved/legacy-zim/index.html');
      expect(download?['title'], 'Legacy downloaded article');
      final queued = await db.query('pending_downloads',
          where: 'resource_id = ?', whereArgs: [currentResourceId]);
      expect(queued.single['file_name'], 'legacy.html');
      expect(queued.single['added_at'], 125);
      final pendingMutation = await db.query('pending_mutations',
          where: 'endpoint = ?', whereArgs: ['/integration/preserved']);
      expect(pendingMutation.single['body'], '{"kept":true}');
      expect(pendingMutation.single['retries'], 2);

      final legacyDeck = await FlashcardService().getDeck('fixture_deck');
      expect(legacyDeck?.cards.single.front, 'Old front');
      expect(legacyDeck?.cards.single.back, 'Old back');
      expect(legacyDeck?.cards.single.intervalDays, 6);
      final legacySubmission = (await db.query(
        'flashcard_submissions_local',
        where: 'id = ?',
        whereArgs: ['fixture_local_submission'],
      ))
          .single;
      expect(legacySubmission['status'], 'pending');
      expect(legacySubmission['submitted_at'], 130);
      expect(legacySubmission['payload_json'], '');
      expect(legacySubmission['server_id'], '');

      final unknownArchive = (await db.query('zim_articles_local',
              where: 'article_id = ?', whereArgs: ['unknown_archive_article']))
          .single;
      expect(unknownArchive['archive_id'], '');
      expect(unknownArchive['path'], 'A/unknown');
      expect(unknownArchive['is_downloaded'], 1);

      await helper.markZimArticleDownloaded(
        articleId,
        title: 'Second archive article',
        archiveId: 'fixture_second_archive',
      );
      final archiveRows = await db.query('zim_articles_local',
          where: 'article_id = ?', whereArgs: [articleId]);
      expect(archiveRows, hasLength(2));
      expect(archiveRows.map((row) => row['archive_id']),
          containsAll([archiveId, 'fixture_second_archive']));
      expect(
          archiveRows
              .singleWhere((row) => row['archive_id'] == archiveId)['path'],
          'A/legacy');

      final newDeckId = await FlashcardService().createDeck(
        'Post-upgrade deck',
        'Science',
        [(front: 'New front', back: 'New back')],
      );
      await db.insert('flashcard_submissions_local', {
        'id': 'fixture_new_submission',
        'deck_id': newDeckId,
        'status': 'pending',
        'submitted_at': 131,
        'payload_json': '{"title":"Post-upgrade deck"}',
      });
      final newSubmission = (await db.query(
        'flashcard_submissions_local',
        where: 'id = ?',
        whereArgs: ['fixture_new_submission'],
      ))
          .single;
      expect(newSubmission['payload_json'], '{"title":"Post-upgrade deck"}');
      expect(newSubmission['server_id'], '');
    } finally {
      await helper.closeAll();
      await helper.switchProfile('anonymous');
      await helper.closeAll();
      await deleteDatabase(path);
    }
  }
}

Future<void> _createVersion18Fixture(Database db, int _) async {
  await db.execute('''CREATE TABLE activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    resource_id TEXT,
    date TEXT,
    subject TEXT,
    seconds INTEGER
  )''');
  await db.execute('''CREATE TABLE bookmarks (
    resource_id TEXT PRIMARY KEY, title TEXT, subject TEXT, grade TEXT,
    type TEXT, pdf_url TEXT, bookmarked_at INTEGER
  )''');
  await db.execute('''CREATE TABLE downloads (
    resource_id TEXT PRIMARY KEY, local_path TEXT, title TEXT, subject TEXT,
    grade TEXT, type TEXT, mtime REAL DEFAULT 0, downloaded_at INTEGER,
    server_removed INTEGER DEFAULT 0
  )''');
  await db.execute('''CREATE TABLE pending_downloads (
    resource_id TEXT PRIMARY KEY, url TEXT, file_name TEXT, title TEXT,
    subject TEXT, grade TEXT, type TEXT, mtime REAL DEFAULT 0,
    added_at INTEGER, group_id TEXT DEFAULT '', group_title TEXT DEFAULT ''
  )''');
  await db.execute('''CREATE TABLE pending_mutations (
    id INTEGER PRIMARY KEY AUTOINCREMENT, endpoint TEXT NOT NULL,
    method TEXT NOT NULL DEFAULT 'POST', body TEXT NOT NULL,
    created_at INTEGER NOT NULL, retries INTEGER NOT NULL DEFAULT 0,
    priority TEXT NOT NULL DEFAULT 'normal'
  )''');
  await db.execute('''CREATE TABLE flashcard_decks_local (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, subject TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'local', created_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0
  )''');
  await db.execute('''CREATE TABLE flashcard_cards_local (
    id TEXT PRIMARY KEY, deck_id TEXT NOT NULL, front TEXT NOT NULL,
    back TEXT NOT NULL, position INTEGER NOT NULL DEFAULT 0
  )''');
  await db.execute('''CREATE TABLE flashcard_reviews_local (
    card_id TEXT PRIMARY KEY, ease REAL NOT NULL DEFAULT 2.5,
    interval_days INTEGER NOT NULL DEFAULT 0, due_at INTEGER NOT NULL DEFAULT 0,
    reviews_count INTEGER NOT NULL DEFAULT 0,
    last_reviewed_at INTEGER NOT NULL DEFAULT 0
  )''');
  await db.execute('''CREATE TABLE flashcard_submissions_local (
    id TEXT PRIMARY KEY, deck_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', reason TEXT DEFAULT '',
    submitted_at INTEGER NOT NULL DEFAULT 0
  )''');
  await db.execute('''CREATE TABLE zim_articles_local (
    article_id TEXT PRIMARY KEY, title TEXT NOT NULL, archive_id TEXT,
    path TEXT DEFAULT '', namespace TEXT DEFAULT 'A',
    has_thumbnail INTEGER DEFAULT 0, is_downloaded INTEGER DEFAULT 0
  )''');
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
  await dbHelper.removePendingDownload(_primaryQueuedId);
  await dbHelper.removePendingDownload(_secondQueuedId);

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

Future<void> _tapMaterialBack(WidgetTester tester) async {
  final appBar = find.byType(AppBar).last;
  await _waitFor(
      tester, () => appBar.evaluate().isNotEmpty, 'visible Material AppBar');
  final backTooltip =
      MaterialLocalizations.of(tester.element(appBar)).backButtonTooltip;
  final back = find
      .descendant(
        of: appBar,
        matching: find.byTooltip(backTooltip),
      )
      .hitTestable();
  if (back.evaluate().isNotEmpty) {
    await tester.tap(back.first);
    return;
  }
  final visibleBackIcon = find
      .descendant(
        of: appBar,
        matching: find.byIcon(Icons.arrow_back),
      )
      .hitTestable();
  await _waitFor(tester, () => visibleBackIcon.evaluate().isNotEmpty,
      'visible AppBar back action');
  await tester.tap(visibleBackIcon.first);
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

/// Exercises the production Dio, SQLite, and ZIM file paths against a small
/// local HTTP fixture that controls only the two failing responses.
Future<void> _exerciseLocalQueueAndZimFailures(
  WidgetTester tester,
  Database db,
) async {
  const mutationEndpoint = '/integration/rate-limited';
  const articleId = 'integration_failed_refresh_article';
  const archiveId = 'integration_http_fixture_archive';
  final fixture = await _LocalProtocolFixture.bind();
  final profileStorageKey = DBHelper().activeProfileStorageKey;
  final generation = ApiClient.sessionGeneration;
  try {
    await db.delete(
      'pending_mutations',
      where: 'endpoint = ?',
      whereArgs: [mutationEndpoint],
    );
    await db.delete(
      'zim_articles_local',
      where: 'article_id = ? AND archive_id = ?',
      whereArgs: [articleId, archiveId],
    );
    await ZimDownloadHelper.deleteArticle(
      articleId: articleId,
      archiveId: archiveId,
      profileStorageKey: profileStorageKey,
    );

    ApiClient.resetResolutionForTesting(fixture.url);
    expect(ConnectivityService().isOnline, isTrue);
    await MutationQueue().enqueue(
      mutationEndpoint,
      method: 'POST',
      body: const {'fixture': 'rate-limit'},
      sessionGeneration: generation,
    );
    final queuedMutation = await db.query(
      'pending_mutations',
      where: 'endpoint = ?',
      whereArgs: [mutationEndpoint],
    );
    expect(queuedMutation, hasLength(1));
    expect(queuedMutation.single['retries'], 0);
    expect(fixture.rateLimitedRequests, 1);
    await MutationQueue().flush();
    expect(fixture.rateLimitedRequests, 1,
        reason: 'A flush during Retry-After must honor the cooldown.');
    final throttledMutation = await db.query(
      'pending_mutations',
      where: 'endpoint = ?',
      whereArgs: [mutationEndpoint],
    );
    expect(throttledMutation, hasLength(1));
    expect(throttledMutation.single['retries'], 0,
        reason: 'HTTP 429 must not consume the regular retry budget.');
    await _waitForAsync(
      tester,
      () async {
        final pending = await db.query(
          'pending_mutations',
          where: 'endpoint = ?',
          whereArgs: [mutationEndpoint],
        );
        return fixture.rateLimitedRequests >= 2 && pending.isEmpty;
      },
      'automatic successful replay to drain the rate-limited mutation',
      timeout: const Duration(seconds: 8),
    );
    expect(fixture.rateLimitedRequests, 2,
        reason: 'The fixture should return 429 once, then 200.');

    final savedPath = await ZimDownloadHelper.saveArticle(
      articleId: articleId,
      archiveId: archiveId,
      sessionGeneration: generation,
    );
    final savedHtml = await File(savedPath).readAsString();
    expect(savedHtml, isNot(contains('/zim/asset')));
    expect(savedHtml,
        matches(RegExp(r'srcset="assets/[^ ]+ 1x, assets/[^ ]+ 2x"')));
    expect(fixture.assetRequests, 3);
    await ZimSyncService.instance.markDownloaded(
      articleId,
      archiveId: archiveId,
      title: 'HTTP fixture article',
      sessionGeneration: generation,
    );
    fixture.failAsset = true;
    await expectLater(
      ZimDownloadHelper.saveArticle(
        articleId: articleId,
        archiveId: archiveId,
        sessionGeneration: generation,
      ),
      throwsA(anything),
    );

    expect(fixture.assetRequests, 6);
    expect(
      await ZimDownloadHelper.findSavedArticle(
          articleId: articleId, archiveId: archiveId),
      savedPath,
    );
    expect(await File(savedPath).readAsString(), savedHtml);
    expect(
      await DBHelper().getDownloadedZimArticleIds(database: db),
      contains(const ZimArticleKey(archiveId: archiveId, articleId: articleId)
          .resourceId),
    );
  } finally {
    await db.delete(
      'pending_mutations',
      where: 'endpoint = ?',
      whereArgs: [mutationEndpoint],
    );
    await ZimSyncService.instance.removeDownloaded(
      articleId,
      archiveId: archiveId,
      sessionGeneration: generation,
    );
    await db.delete(
      'zim_articles_local',
      where: 'article_id = ? AND archive_id = ?',
      whereArgs: [articleId, archiveId],
    );
    await fixture.close();
    ApiClient.resetResolutionForTesting(_hubUrl);
    await ApiClient.pinHubCertificateForTesting(
      Uri.parse(_hubUrl).host,
      utf8.decode(base64.decode(_hubCaBase64)),
    );
    ConnectivityService().start();
  }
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

class _LocalProtocolFixture {
  _LocalProtocolFixture._(this._server) {
    _server.listen((request) => unawaited(_handle(request)));
  }

  final HttpServer _server;
  int rateLimitedRequests = 0;
  int assetRequests = 0;
  bool failAsset = false;

  String get url => 'http://127.0.0.1:${_server.port}';

  static Future<_LocalProtocolFixture> bind() async => _LocalProtocolFixture._(
        await HttpServer.bind(InternetAddress.loopbackIPv4, 0),
      );

  Future<void> _handle(HttpRequest request) async {
    final response = request.response;
    switch (request.uri.path) {
      case '/integration/rate-limited':
        rateLimitedRequests++;
        response.headers.contentType = ContentType.json;
        if (rateLimitedRequests == 1) {
          response.statusCode = HttpStatus.tooManyRequests;
          response.headers.set(HttpHeaders.retryAfterHeader, '2');
          response.write(jsonEncode({'error': 'rate_limit_exceeded'}));
        } else {
          response.statusCode = HttpStatus.ok;
          response.write(jsonEncode({'ok': true}));
        }
        break;
      case '/zim/page':
        response.headers.contentType = ContentType.json;
        const assetUrl =
            '/zim/asset?archive_id=integration_http_fixture_archive&path=';
        response.write(jsonEncode({
          'html': '<html><body><img src="${assetUrl}asset.png" '
              'srcset="${assetUrl}asset.png 1x, ${assetUrl}wide%20%26%20image.png 2x">'
              '<div style="background:url(${assetUrl}background.svg)"></div>'
              '</body></html>',
        }));
        break;
      case '/zim/asset':
        assetRequests++;
        response.headers.contentType = ContentType('image', 'png');
        if (failAsset ||
            !{'asset.png', 'wide & image.png', 'background.svg'}
                .contains(request.uri.queryParameters['path'])) {
          response.statusCode = HttpStatus.notFound;
        } else {
          response.add(const [0x89, 0x50, 0x4e, 0x47]);
        }
        break;
      case '/ping':
        response.statusCode = HttpStatus.noContent;
        break;
      default:
        response.statusCode = HttpStatus.notFound;
        break;
    }
    await response.close();
  }

  Future<void> close() => _server.close(force: true);
}
