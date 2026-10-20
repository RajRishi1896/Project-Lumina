import 'package:flutter_test/flutter_test.dart';

import 'package:edumesh_android/core/services/flashcard_scheduler.dart';

void main() {
  final dayMs = const Duration(days: 1).inMilliseconds;

  test(
      'per-grade interval and ease transitions respect SM-2 rules and 1-day floor',
      () {
    final again = scheduleNext(ReviewGrade.again, 2.5, 10, 1000);
    expect(again.intervalDays, 1);
    expect(again.ease, closeTo(2.35, 0.001));
    expect(again.dueAt, 1000 + dayMs);

    final hard = scheduleNext(ReviewGrade.hard, 2.5, 10, 0);
    expect(hard.intervalDays, 12);
    expect(hard.ease, closeTo(2.4, 0.001));

    final good = scheduleNext(ReviewGrade.good, 2.5, 5, 0);
    expect(good.intervalDays, 13);
    expect(good.ease, 2.5);

    final easy = scheduleNext(ReviewGrade.easy, 2.5, 5, 0);
    expect(easy.intervalDays, 7);
    expect(easy.ease, closeTo(2.6, 0.001));

    expect(scheduleNext(ReviewGrade.again, 1.3, 0, 0).intervalDays, 1);
  });

  test(
      'brand-new card (ease 2.5, interval 0): Again/Hard/Good yield 1 day, Easy yields 4',
      () {
    for (final grade in [
      ReviewGrade.again,
      ReviewGrade.hard,
      ReviewGrade.good
    ]) {
      final next = scheduleNext(grade, 2.5, 0, 1000);
      expect(next.intervalDays, 1,
          reason: '$grade on a new card must produce the 1-day floor');
      expect(next.dueAt, 1000 + dayMs);
    }
    final easyNext = scheduleNext(ReviewGrade.easy, 2.5, 0, 1000);
    expect(easyNext.intervalDays, 4,
        reason: 'Easy on a new card must jump to 4 days');
    expect(easyNext.dueAt, 1000 + 4 * dayMs);
  });

  test(
      'Again always yields the minimum 1-day step regardless of prior interval',
      () {
    expect(scheduleNext(ReviewGrade.again, 2.5, 7, 0).intervalDays, 1);
    expect(scheduleNext(ReviewGrade.again, 3.0, 365, 0).intervalDays, 1);
  });

  test('mature card (ease 2.5, interval 30): documented per-grade steps', () {
    expect(scheduleNext(ReviewGrade.hard, 2.5, 30, 0).intervalDays, 36);
    expect(scheduleNext(ReviewGrade.good, 2.5, 30, 0).intervalDays, 75);
    expect(scheduleNext(ReviewGrade.easy, 2.5, 30, 0).intervalDays, 42);
  });

  test(
      'Easy beats Again/Hard for the same input, and beats Good when ease is low',
      () {
    const lowEase = 10;
    expect(scheduleNext(ReviewGrade.good, 1.3, lowEase, 0).intervalDays, 13);
    expect(scheduleNext(ReviewGrade.easy, 1.3, lowEase, 0).intervalDays, 14);

    // Good multiplies by the full ease factor, so once ease > 1.4 Good
    // outgrows Easy; assert the real behaviour so a future change is a
    // conscious decision.
    expect(
      scheduleNext(ReviewGrade.good, 2.5, 30, 0).intervalDays,
      greaterThan(scheduleNext(ReviewGrade.easy, 2.5, 30, 0).intervalDays),
    );
    for (final ease in [1.3, 2.5, 3.0]) {
      final easyStep = scheduleNext(ReviewGrade.easy, ease, 20, 0).intervalDays;
      expect(
          easyStep,
          greaterThan(
              scheduleNext(ReviewGrade.again, ease, 20, 0).intervalDays));
      expect(
          easyStep,
          greaterThan(
              scheduleNext(ReviewGrade.hard, ease, 20, 0).intervalDays));
    }
  });

  test('ease clamps at [1.3, 3.0] and moves in-range values by grade', () {
    expect(scheduleNext(ReviewGrade.easy, 2.95, 10, 0).ease, 3.0);
    expect(scheduleNext(ReviewGrade.again, 1.3, 10, 0).ease, 1.3);
    expect(scheduleNext(ReviewGrade.easy, 2.5, 10, 0).ease, closeTo(2.6, 1e-9));
    expect(scheduleNext(ReviewGrade.hard, 2.5, 10, 0).ease, closeTo(2.4, 1e-9));
    expect(scheduleNext(ReviewGrade.good, 2.5, 10, 0).ease, 2.5);
  });

  test(
      'next interval grows monotonically with the current interval (Good/Easy/Hard)',
      () {
    for (final grade in [
      ReviewGrade.hard,
      ReviewGrade.good,
      ReviewGrade.easy
    ]) {
      int? previous;
      for (final current in [1, 2, 4, 8, 16, 32, 64]) {
        final step = scheduleNext(grade, 2.5, current, 0).intervalDays;
        if (previous != null) {
          expect(step, greaterThanOrEqualTo(previous),
              reason: '$grade step must not shrink as interval grows $current');
        }
        previous = step;
      }
    }
  });

  test('dueAt is always reviewedAt + intervalDays days, for every grade', () {
    for (final grade in ReviewGrade.values) {
      final next = scheduleNext(grade, 2.5, 12, 987654321);
      expect(next.dueAt, 987654321 + next.intervalDays * dayMs,
          reason: '$grade dueAt must stay consistent with its interval');
    }
  });
}
