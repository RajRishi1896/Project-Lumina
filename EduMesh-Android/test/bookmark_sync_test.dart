// Regression tests for the Saved-bookmarks converge/tombstone decisions.
//
// These cover BookmarkSync's pure seam only: no SQLite, no network. The
// DB/network halves (push, convergeAfterLogin, catalog freshness) have no
// injectable seam (DBHelper/ApiClient/ConnectivityService are singletons),
// so they are verified by dart analyze + manual pass, not unit tests.
import 'package:flutter_test/flutter_test.dart';

import 'package:edumesh_android/core/services/bookmark_sync.dart';

void main() {
  group('BookmarkSync.isCatalogBacked', () {
    test(
        'matches catalog-backed resource types case-insensitively and excludes zim/course/empty',
        () {
      expect(BookmarkSync.isCatalogBacked('kiwix'), isFalse);
      expect(BookmarkSync.isCatalogBacked('course'), isFalse);
      expect(BookmarkSync.isCatalogBacked(''), isFalse);
      for (final t in [
        'textbook',
        'videos',
        'video',
        'pyq',
        'pastPaper',
        'quiz',
        'notes'
      ]) {
        expect(BookmarkSync.isCatalogBacked(t), isTrue, reason: t);
      }
      expect(BookmarkSync.isCatalogBacked('KIWIX'), isFalse);
      expect(BookmarkSync.isCatalogBacked(' Course '), isFalse);
      expect(BookmarkSync.isCatalogBacked('Textbook'), isTrue);
    });
  });

  group('BookmarkSync.localOnlyIds (push-back decision)', () {
    test('returns only offline-created ids absent from server', () {
      expect(
        BookmarkSync.localOnlyIds({'1', '2'}, {'1', '2', '3'}),
        isEmpty,
      );
      expect(
        BookmarkSync.localOnlyIds({'1', '2', '9'}, {'1', '2'}),
        {'9'},
      );
      expect(BookmarkSync.localOnlyIds({}, {'1'}), isEmpty);
    });
  });

  group('BookmarkSync.missingForInsert (pull decision)', () {
    Map<String, dynamic> row(String id, [String title = 't']) => {
          'resource_id': id,
          'title': title,
          'subject': 's',
          'grade': '9',
          'resource_type': 'textbook',
        };

    test(
        'inserts only server ids absent locally without overwriting existing rows',
        () {
      final missing = BookmarkSync.missingForInsert(
        [row('1', 'server-title'), row('2'), row('3')],
        {'1', '3'},
      );
      expect(missing.map((b) => b['resource_id']), ['2']);
      // The existing row keeps its local title: converge must not overwrite.
      expect(missing.any((b) => b['resource_id'] == '1'), isFalse);
      expect(BookmarkSync.missingForInsert([], {'1'}), isEmpty);
      final fresh = BookmarkSync.missingForInsert([row('1'), row('2')], {});
      expect(fresh.map((b) => b['resource_id']), ['1', '2']);
    });
  });

  group('BookmarkSync.isTombstoneEligible', () {
    test(
        'flags only online, fresh-cache, absent catalog-backed rows and never offline/stale/present/zim/course',
        () {
      expect(
        BookmarkSync.isTombstoneEligible(
          isOnline: true,
          catalogFresh: true,
          inCatalog: false,
          rawType: 'textbook',
        ),
        isTrue,
      );
      expect(
        BookmarkSync.isTombstoneEligible(
          isOnline: false,
          catalogFresh: true,
          inCatalog: false,
          rawType: 'textbook',
        ),
        isFalse,
      );
      expect(
        BookmarkSync.isTombstoneEligible(
          isOnline: true,
          catalogFresh: false,
          inCatalog: false,
          rawType: 'videos',
        ),
        isFalse,
      );
      expect(
        BookmarkSync.isTombstoneEligible(
          isOnline: true,
          catalogFresh: true,
          inCatalog: true,
          rawType: 'notes',
        ),
        isFalse,
      );
      for (final t in ['kiwix', 'course']) {
        expect(
          BookmarkSync.isTombstoneEligible(
            isOnline: true,
            catalogFresh: true,
            inCatalog: false,
            rawType: t,
          ),
          isFalse,
          reason: t,
        );
      }
    });
  });
}
