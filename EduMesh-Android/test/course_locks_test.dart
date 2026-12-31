// Regression test for chapter-grouped course locks (pure-function seam in
// lib/core/models/course.dart: no SQLite, no widgets).
import 'package:flutter_test/flutter_test.dart';

import 'package:edumesh_android/core/models/course.dart';

CourseResource _res(String id, String topicId, int position,
    {CourseType type = CourseType.textbook}) {
  return CourseResource(
    id: id,
    courseId: 'c1',
    resourceType: type,
    title: id,
    fileSize: 0,
    position: position,
    topicId: topicId,
  );
}

void main() {
  // Fixture: two chapters (t1 sequential, t2 all) + one ungrouped resource.
  final topics = [
    const CourseTopic(id: 't1', title: 'Chapter 1', unlockMode: 'sequential'),
    const CourseTopic(id: 't2', title: 'Chapter 2', position: 1),
  ];
  final resources = [
    _res('r1', 't1', 0),
    _res('r2', 't1', 1),
    _res('r3', 't2', 0),
    _res('r4', 't2', 1),
    _res('r5', '', 2),
  ];

  Set<String> unlocked(Set<String> done) => computeUnlockedResourceIds(
        topics: topics,
        resources: resources,
        completedIds: done,
      );

  group('computeUnlockedResourceIds (chapter locks)', () {
    test('fresh progress: first sequential item + ungrouped unlocked only', () {
      expect(unlocked({}), {'r1', 'r5'});
    });

    test('chapter N unlocks when chapter N-1 fully completes', () {
      // t2 uses unlock_mode 'all': everything opens at once.
      expect(unlocked({'r1', 'r2'}), {'r1', 'r2', 'r3', 'r4', 'r5'});
    });

  });

  group('groupResourcesByTopic', () {
  });

  group('quiz version helpers', () {
  });
}
