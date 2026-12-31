// Regression test for grouped course-download notifications: one verdict per
// group when its last task settles (pure seam in
// lib/shared/services/download_queue.dart: no SQLite, no notifications).
import 'package:flutter_test/flutter_test.dart';

import 'package:edumesh_android/shared/services/download_queue.dart';

void main() {
  group('DownloadGroupTracker verdicts', () {
    test('all-success settles to complete with the group title', () {
      final t = DownloadGroupTracker();
      expect(t.settle('ghost', success: true), isNull);
      t.add('c1', 'Fractions');
      t.add('c1', 'Fractions');
      expect(t.pendingGroupCount, 1);
      expect(t.settle('c1', success: true), isNull);
      expect(t.settle('c1', success: true),
          (GroupVerdict.complete, 'Fractions'));
      expect(t.pendingGroupCount, 0);
      // Verdict fires exactly once; late settles are null.
      expect(t.settle('c1', success: true), isNull);
      expect(t.settle('c1', success: false), isNull);
    });

    test('any failure settles to failed', () {
      final t = DownloadGroupTracker();
      t.add('c1', 'Fractions');
      t.add('c1', 'Fractions');
      t.add('c1', 'Fractions');
      expect(t.settle('c1', success: true), isNull);
      expect(t.settle('c1', success: false), isNull);
      expect(t.settle('c1', success: false),
          (GroupVerdict.failed, 'Fractions'));
    });

  });
}
