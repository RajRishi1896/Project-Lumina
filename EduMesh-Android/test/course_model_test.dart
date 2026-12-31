// Model and pure-helper contracts used by course playback and quiz grading.
import 'package:flutter_test/flutter_test.dart';

import 'package:edumesh_android/core/models/course.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  group('CourseResource.fromJson (course-player local-table fallback)', () {
    test('parses every field from a full local course_resources row map', () {
      final r = CourseResource.fromJson(const {
        'id': 42,
        'course_id': 7,
        'resource_type': 'video',
        'title': 'Photosynthesis lecture',
        'original_name': 'lecture-01.mp4',
        'filename': 'a3f2e1b0.mp4',
        'file_size': 10485760,
        'page_count': 0,
        'duration_seconds': 615,
        'position': 3,
      });
      expect(r.id, '42'); // ints are stringified via toString
      expect(r.courseId, '7');
      expect(r.resourceType,
          CourseType.videos); // 'video' is a deprecated alias for videos
      expect(r.title, 'Photosynthesis lecture');
      expect(r.originalName, 'lecture-01.mp4');
      expect(r.filename, 'a3f2e1b0.mp4');
      expect(r.fileSize, 10485760);
      expect(r.pageCount, 0);
      expect(r.durationSeconds, 615);
      expect(r.position, 3);
      expect(r.isQuiz, isFalse);
    });
  });

  group('resolveAnswerOption (server index-key mapping)', () {
    test('stripped server question + raw _answer_key grades correctly', () {
      // Server strips correct_answer from questions and ships the raw key
      // separately; the player injects it before shuffling.
      final q = QuizQuestion.fromJson(const {
        'id': 'q-0',
        'type': 'mcq',
        'question': 'Capital of France?',
        'options': ['Paris', 'London', 'Berlin'],
      });
      expect(q.correctAnswer, isNull); // stripped: no key in question
      final injected =
          resolveAnswerOption(q.options, 0); // raw key {correct_answer: 0}
      expect(injected, 'Paris');
    });
  });

  group('nextCoursePosition (player resume watermark)', () {
    CourseResource cres(String id, int pos,
            [CourseType t = CourseType.textbook]) =>
        CourseResource(
            id: id,
            courseId: 'c1',
            resourceType: t,
            title: id,
            fileSize: 0,
            position: pos);

    test('all done yields length, not the stale pre-completion position', () {
      final rs = [cres('a', 0), cres('b', 1), cres('c', 2)];
      // Regression: the old for-loop never broke when everything was done,
      // so newPos stayed at the stale _currentPosition (e.g. 0).
      expect(nextCoursePosition(rs, {'a': true, 'b': true, 'c': true}), 3);
      expect(
          nextCoursePosition(rs, {'a': true, 'b': true, 'c': true}), rs.length);
    });

  });

  group('mergeCourseCompletions (player progress rebuild)', () {
    CourseResource cres(String id, int pos,
            [CourseType t = CourseType.textbook]) =>
        CourseResource(
            id: id,
            courseId: 'c1',
            resourceType: t,
            title: id,
            fileSize: 0,
            position: pos);

    test('quiz passes merge in; legacy watermark covers pre-position non-quiz',
        () {
      final rs = [cres('a', 0), cres('q', 1, CourseType.quiz), cres('c', 2)];
      final done = mergeCourseCompletions(
          resources: rs,
          savedIds: const {},
          passedQuizIds: {'q'},
          currentPosition: 1,
          courseCompleted: false);
      expect(done, {'a', 'q'});
    });
  });
}
