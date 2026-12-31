// Regression tests for the Saved-bookmarks converge/tombstone decisions.
//
// These cover BookmarkSync's pure seam only: no SQLite, no network. The
// DB/network halves (push, convergeAfterLogin, catalog freshness) have no
// injectable seam (DBHelper/ApiClient/ConnectivityService are singletons),
// so they are verified by dart analyze + manual pass, not unit tests.
import 'package:flutter_test/flutter_test.dart';

import 'package:edumesh_android/core/services/bookmark_sync.dart';

void main() {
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
}
