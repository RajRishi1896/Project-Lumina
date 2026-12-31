import 'package:flutter_test/flutter_test.dart';

import 'package:edumesh_android/core/services/flashcard_scheduler.dart';

void main() {
  test('mature card (ease 2.5, interval 30): documented per-grade steps', () {
    expect(scheduleNext(ReviewGrade.hard, 2.5, 30, 0).intervalDays, 36);
    expect(scheduleNext(ReviewGrade.good, 2.5, 30, 0).intervalDays, 75);
    expect(scheduleNext(ReviewGrade.easy, 2.5, 30, 0).intervalDays, 42);
  });

  test('ease clamps at [1.3, 3.0] and moves in-range values by grade', () {
    expect(scheduleNext(ReviewGrade.easy, 2.95, 10, 0).ease, 3.0);
    expect(scheduleNext(ReviewGrade.again, 1.3, 10, 0).ease, 1.3);
    expect(scheduleNext(ReviewGrade.easy, 2.5, 10, 0).ease, closeTo(2.6, 1e-9));
    expect(scheduleNext(ReviewGrade.hard, 2.5, 10, 0).ease, closeTo(2.4, 1e-9));
    expect(scheduleNext(ReviewGrade.good, 2.5, 10, 0).ease, 2.5);
  });

}
