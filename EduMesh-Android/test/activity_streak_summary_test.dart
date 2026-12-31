import 'package:edumesh_android/core/services/activity_tracker.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  group('ActivityStreakSummary', () {
    test('carries a long streak, tolerates overlap, and resets after a gap',
        () {
      final previous = ActivityStreakSummary.decode(
        '{"last_active_date":"2026-10-01","streak_days":8}',
      );
      final carried = previous.mergeDays([
        '2026-10-01',
        '2026-10-02',
        '2026-10-03',
        '2026-10-04',
        '2026-10-05',
        '2026-10-06',
        '2026-10-07',
        '2026-10-08',
        '2026-10-09',
        '2026-10-10',
        '2026-10-11',
      ], DateTime(2026, 10, 11));

      expect(carried.streakDays, 18);
      expect(carried.lastActiveDate, '2026-10-11');
      expect(carried.mergeDays([], DateTime(2026, 10, 12)).streakDays, 18);

      final afterGap = carried.mergeDays(
        ['2026-10-13'],
        DateTime(2026, 10, 13),
      );
      expect(afterGap.streakDays, 1);
      expect(afterGap.lastActiveDate, '2026-10-13');
      expect(afterGap.mergeDays([], DateTime(2026, 10, 15)).streakDays, 0);
    });

  });
}
