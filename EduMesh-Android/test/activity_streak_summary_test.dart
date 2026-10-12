import 'package:edumesh_android/core/services/activity_tracker.dart';
import 'package:edumesh_android/core/utils/profile_scoped_prefs.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  group('ActivityStreakSummary', () {
    test('malformed persisted date type resets safely', () {
      final decoded = ActivityStreakSummary.decode(
        '{"last_active_date":12,"streak_days":4}',
      );

      expect(decoded.lastActiveDate, isNull);
      expect(decoded.streakDays, 0);
    });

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

    test('extends a stored streak beyond one year', () {
      final previous = ActivityStreakSummary.decode(
        '{"last_active_date":"2026-01-01","streak_days":400}',
      );
      final recentDays = List.generate(
        10,
        (offset) =>
            DateTime(2026, 1, offset + 1).toIso8601String().substring(0, 10),
      );

      final extended = previous.mergeDays(recentDays, DateTime(2026, 1, 10));

      expect(extended.streakDays, 409);
      expect(extended.lastActiveDate, '2026-01-10');
      final shortSummary = const ActivityStreakSummary(
        lastActiveDate: '2026-01-10', streakDays: 1,
      );
      expect(shortSummary.mergeDays(recentDays, DateTime(2026, 1, 10)).streakDays, 10);
    });

    test('summary storage stays bound to the profile snapshot', () async {
      SharedPreferences.setMockInitialValues({});
      await ProfileScopedPrefs.setUserId('student-a');
      final studentA = await ProfileScopedPrefs.snapshot();
      await studentA.setString(
        'study_streak_summary',
        const ActivityStreakSummary(
          lastActiveDate: '2026-10-11',
          streakDays: 18,
        ).encode(),
      );

      await ProfileScopedPrefs.setUserId('student-b');
      final studentB = await ProfileScopedPrefs.snapshot();
      expect(studentB.getString('study_streak_summary'), isNull);
      expect(studentA.getString('study_streak_summary'), contains('18'));
    });
  });
}
