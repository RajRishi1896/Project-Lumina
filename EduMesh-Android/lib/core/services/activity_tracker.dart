import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import '../network/api_client.dart';
import '../utils/profile_scoped_prefs.dart';
import '../../shared/services/connectivity_service.dart';

/// Retains one date and count after a profile's raw study events are pruned.
class ActivityStreakSummary {
  final String? lastActiveDate;
  final int streakDays;

  const ActivityStreakSummary({
    required this.lastActiveDate,
    required this.streakDays,
  });

  factory ActivityStreakSummary.decode(String? raw) {
    if (raw == null || raw.isEmpty) {
      return const ActivityStreakSummary(lastActiveDate: null, streakDays: 0);
    }
    try {
      final decoded = jsonDecode(raw);
      if (decoded is! Map<String, dynamic>) {
        return const ActivityStreakSummary(lastActiveDate: null, streakDays: 0);
      }
      final rawDateKey = decoded['last_active_date'];
      final dateKey = rawDateKey is String ? rawDateKey : null;
      final date = _parseDateKey(dateKey);
      final days = decoded['streak_days'];
      if (date == null || days is! int || days < 0) {
        return const ActivityStreakSummary(lastActiveDate: null, streakDays: 0);
      }
      return ActivityStreakSummary(
        lastActiveDate: _dateKey(date),
        streakDays: days,
      );
    } catch (_) {
      return const ActivityStreakSummary(lastActiveDate: null, streakDays: 0);
    }
  }

  ActivityStreakSummary mergeDays(
      Iterable<String> recentDayKeys, DateTime today) {
    final activeDays = <DateTime>{};
    for (final key in recentDayKeys) {
      final date = _parseDateKey(key);
      if (date != null) activeDays.add(date);
    }

    final previousLastDay = _parseDateKey(lastActiveDate);
    final todayDate = DateTime(today.year, today.month, today.day);
    final latest = activeDays.fold<DateTime?>(
      previousLastDay,
      (mostRecent, date) =>
          mostRecent == null || date.isAfter(mostRecent) ? date : mostRecent,
    );
    final start = activeDays.contains(todayDate) || previousLastDay == todayDate
        ? todayDate
        : _calendarDay(todayDate, -1);
    var recentStreak = 0;
    var day = start;
    while (activeDays.contains(day)) {
      recentStreak++;
      day = _calendarDay(day, -1);
    }

    var currentStreak = recentStreak;
    if (previousLastDay != null) {
      // Compare UTC calendar midnights so DST changes do not shift this offset.
      final priorOffset = DateTime.utc(start.year, start.month, start.day)
          .difference(DateTime.utc(
              previousLastDay.year, previousLastDay.month, previousLastDay.day))
          .inDays;
      if (priorOffset >= 0 && priorOffset <= recentStreak) {
        final carriedStreak = streakDays + priorOffset;
        if (carriedStreak > currentStreak) currentStreak = carriedStreak;
      }
    }
    return ActivityStreakSummary(
      lastActiveDate: latest == null ? null : _dateKey(latest),
      streakDays: currentStreak,
    );
  }

  String encode() => jsonEncode({
        'last_active_date': lastActiveDate,
        'streak_days': streakDays,
      });

  static DateTime? _parseDateKey(String? key) {
    if (key == null || !RegExp(r'^\d{4}-\d{2}-\d{2}$').hasMatch(key)) {
      return null;
    }
    final date = DateTime.tryParse(key);
    if (date == null || _dateKey(date) != key) return null;
    return DateTime(date.year, date.month, date.day);
  }

  static DateTime _calendarDay(DateTime date, int offset) =>
      DateTime(date.year, date.month, date.day + offset);

  static String _dateKey(DateTime date) =>
      DateTime(date.year, date.month, date.day)
          .toIso8601String()
          .substring(0, 10);
}

/// Tracks study sessions and user actions, persists them locally, and
/// auto-syncs to the hub via [ApiClient].
class ActivityTracker {
  static final ActivityTracker _instance = ActivityTracker._internal();
  factory ActivityTracker() => _instance;
  ActivityTracker._internal();

  static const String _localEventsKey = 'local_events';
  static const String _activeStudySessionKey = 'active_study_session';
  static const String _cachedAnalyticsKey = 'cached_analytics';
  static const String _streakSummaryKey = 'study_streak_summary';
  static const int _maxLocalEvents = 500;

  DateTime? _studyStartTime;
  Timer? _autoSyncTimer;

  /// Start the periodic auto-sync timer. Syncs every 60 seconds.
  void startAutoSync() {
    _autoSyncTimer?.cancel();
    _autoSyncTimer = Timer.periodic(const Duration(seconds: 60), (_) => sync());
  }

  /// Clears in-memory study-session state.
  ///
  /// Called on logout/profile switch so a stale session's duration is never
  /// recorded under another student's profile.
  void resetSessionState() {
    _studyStartTime = null;
  }

  /// Handle app lifecycle changes. Ends study session when app goes to
  /// background or is inactive, so time spent in PiP or with screen off
  /// is accounted for.
  void onLifecycleChange(AppLifecycleState state) {
    if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.inactive) {
      if (_studyStartTime != null) {
        unawaited(endStudySession());
      }
    }
  }

  /// Record the start of a focused study session.
  ///
  /// Flushes any active session first: overlapping viewers (PDF open under
  /// a mini-player video) must both earn their time, not lose the first.
  Future<void> startStudySession({String? subject}) async {
    final generation = ApiClient.sessionGeneration;
    await endStudySession();
    if (generation != ApiClient.sessionGeneration) return;
    final subj = subject?.trim();
    final start = DateTime.now();
    final scope = await ProfileScopedPrefs.snapshot();
    if (generation != ApiClient.sessionGeneration) return;
    _studyStartTime = start;
    await scope.setString(
        _activeStudySessionKey,
        jsonEncode({
          'start_time': start.toIso8601String(),
          'subject': (subj != null && subj.isNotEmpty) ? subj : null,
        }));
  }

  /// Record the end of a focused study session and log the duration.
  Future<void> endStudySession() async {
    final start = _studyStartTime;
    if (start == null) return;
    final duration = DateTime.now().difference(start);
    final generation = ApiClient.sessionGeneration;
    final scope = await ProfileScopedPrefs.snapshot();
    final activeRaw = scope.getString(_activeStudySessionKey);
    String? subject;
    if (activeRaw != null) {
      try {
        final activeData = jsonDecode(activeRaw);
        subject = activeData['subject'] as String?;
      } catch (_) {}
    }
    if (generation != ApiClient.sessionGeneration || _studyStartTime != start) {
      return;
    }
    _studyStartTime = null;
    await scope.remove(_activeStudySessionKey);
    final meta = <String, dynamic>{'duration_seconds': duration.inSeconds};
    if (subject != null && subject.isNotEmpty) {
      meta['subject'] = subject;
    }
    if (generation != ApiClient.sessionGeneration) return;
    await _storeLocal(scope, generation, {
      'action': 'study_session',
      'resource_id': null,
      'metadata': jsonEncode(meta),
      'timestamp': DateTime.now().toIso8601String(),
    });
    await sync();
  }

  /// Logs a general user action to local storage for later sync.
  Future<void> logAction(String action,
      {String? resourceId, String? metadata, int? sessionGeneration}) async {
    final generation = sessionGeneration ?? ApiClient.sessionGeneration;
    if (generation != ApiClient.sessionGeneration) return;
    final scope = await ProfileScopedPrefs.snapshot();
    if (generation != ApiClient.sessionGeneration) return;
    await _storeLocal(scope, generation, {
      'action': action,
      'resource_id': resourceId,
      'metadata': metadata,
      'timestamp': DateTime.now().toIso8601String(),
    });
  }

  Future<void> _storeLocal(ProfileScopedPrefsSnapshot scope, int generation,
      Map<String, dynamic> event) async {
    final list = _decodeLocalEvents(scope.getString(_localEventsKey));
    list.add(event);
    while (list.length > _maxLocalEvents) {
      list.removeAt(0);
    }
    if (generation != ApiClient.sessionGeneration) return;
    await scope.setString(_localEventsKey, jsonEncode(list));
    if (generation != ApiClient.sessionGeneration) return;
    final timestamp = DateTime.tryParse(event['timestamp'] as String? ?? '');
    if (timestamp != null) {
      final day = timestamp.toIso8601String().split('T')[0];
      final summary = ActivityStreakSummary.decode(
        scope.getString(_streakSummaryKey),
      ).mergeDays([day], DateTime.now());
      if (generation != ApiClient.sessionGeneration) return;
      final encodedSummary = summary.encode();
      if (scope.getString(_streakSummaryKey) != encodedSummary) {
        await scope.setString(_streakSummaryKey, encodedSummary);
      }
    }
  }

  List<Map<String, dynamic>> _decodeLocalEvents(String? raw) {
    if (raw == null || raw.isEmpty) return [];
    try {
      return (jsonDecode(raw) as List).cast<Map<String, dynamic>>();
    } catch (_) {
      return [];
    }
  }

  /// All buffered local events, oldest first.
  Future<List<Map<String, dynamic>>> getLocalEvents() async {
    final generation = ApiClient.sessionGeneration;
    final scope = await ProfileScopedPrefs.snapshot();
    if (generation != ApiClient.sessionGeneration) return [];
    return _decodeLocalEvents(scope.getString(_localEventsKey));
  }

  /// Study seconds logged locally today (device midnight boundary).
  ///
  /// The server only tracks weekly totals, so "today" is computed from
  /// local study_session events. Returns 0 when there are none.
  Future<int> studySecondsToday() async {
    final now = DateTime.now();
    final startOfDay = DateTime(now.year, now.month, now.day);
    var total = 0;
    for (final event in await getLocalEvents()) {
      if (event['action'] != 'study_session') continue;
      final ts = DateTime.tryParse(event['timestamp'] as String? ?? '');
      if (ts == null || ts.isBefore(startOfDay)) continue;
      final meta = event['metadata'] as String?;
      if (meta == null) continue;
      try {
        final decoded = jsonDecode(meta);
        total += (decoded['duration_seconds'] as num?)?.toInt() ?? 0;
      } catch (_) {}
    }
    return total;
  }

  /// Get the recorded activity history for the current session.
  Future<List<Map<String, dynamic>>> getActivityHistory(
      {int limit = 25}) async {
    final generation = ApiClient.sessionGeneration;
    final scope = await ProfileScopedPrefs.snapshot();
    if (generation != ApiClient.sessionGeneration) return [];
    final list = _decodeLocalEvents(scope.getString(_localEventsKey));
    if (list.isEmpty) return [];
    final all = list;
    all.sort((a, b) => (b['timestamp'] as String? ?? '')
        .compareTo(a['timestamp'] as String? ?? ''));
    final end = limit > all.length ? all.length : limit;
    return all.sublist(0, end);
  }

  /// Get analytics data including study time and streak info.
  ///
  /// Fetches fresh analytics from the hub when online and caches the result
  /// on success; the cached copy is only used as an offline/failure fallback.
  Future<Map<String, dynamic>> getAnalytics() async {
    final generation = ApiClient.sessionGeneration;
    final scope = await ProfileScopedPrefs.snapshot();
    if (generation != ApiClient.sessionGeneration) return _emptyAnalytics();
    if (ConnectivityService().isOnline) {
      try {
        final response = await ApiClient.get('/student/analytics',
            sessionGeneration: generation);
        if (response.statusCode == 200 &&
            response.data is Map<String, dynamic>) {
          if (generation != ApiClient.sessionGeneration) {
            return _emptyAnalytics();
          }
          await scope.setString(_cachedAnalyticsKey, jsonEncode(response.data));
          return generation == ApiClient.sessionGeneration
              ? response.data
              : _emptyAnalytics();
        }
      } catch (_) {}
    }
    if (generation != ApiClient.sessionGeneration) return _emptyAnalytics();

    // Offline (or fetch failed): fall back to the cached copy.
    final cached = scope.getString(_cachedAnalyticsKey);
    if (cached != null) {
      try {
        final decoded = jsonDecode(cached);
        if (decoded is Map<String, dynamic> &&
            generation == ApiClient.sessionGeneration) {
          return decoded;
        }
      } catch (_) {}
    }

    return _emptyAnalytics();
  }

  Map<String, dynamic> _emptyAnalytics() => {
        'study_minutes_this_week': 0,
        'streak_days': 0,
        'resources_saved': 0,
      };

  bool _inFlight = false;

  /// Force an immediate sync of pending activity data to the hub.
  Future<void> sync() async {
    if (!ConnectivityService().isOnline) return;
    if (_inFlight) return;
    _inFlight = true;
    try {
      await _sync();
    } finally {
      _inFlight = false;
    }
  }

  static String _eventKey(Map<String, dynamic> event) =>
      '${event['timestamp']}|${event['action']}|${event['resource_id']}|${event['metadata']}';

  Future<void> _sync() async {
    // Snapshot before reading events: if the profile switches mid-sync,
    // everything we read/post/write belongs to the previous student.
    final gen = ApiClient.sessionGeneration;
    final scope = await ProfileScopedPrefs.snapshot();
    if (gen != ApiClient.sessionGeneration) return;
    final original = _decodeLocalEvents(scope.getString(_localEventsKey));
    if (original.isEmpty) return;
    final list = [...original];

    final cutoff = DateTime.now().subtract(const Duration(days: 7));
    final before = list.length;
    list.removeWhere((e) {
      final ts = DateTime.tryParse(e['timestamp'] as String? ?? '');
      return ts != null && ts.isBefore(cutoff);
    });
    final pruned = before - list.length;
    if (pruned > 0) {
      debugPrint('ActivityTracker: pruned $pruned old events');
    }

    // Compute total study seconds for the last 7 days
    int totalSeconds = 0;
    for (final event in list) {
      if (event['action'] == 'study_session') {
        final meta = event['metadata'] as String?;
        if (meta != null) {
          try {
            final decoded = jsonDecode(meta);
            totalSeconds += (decoded['duration_seconds'] as num?)?.toInt() ?? 0;
          } catch (_) {}
        }
      }
    }

    // Carry a bounded streak summary across successful syncs so pruning the
    // raw event queue does not cap a long streak at the 7-day sync window.
    final activeDates = <String>{};
    for (final event in original) {
      final ts = DateTime.tryParse(event['timestamp'] as String? ?? '');
      if (ts != null) activeDates.add(ts.toIso8601String().split('T')[0]);
    }
    final today = DateTime.now();
    final streakSummary = ActivityStreakSummary.decode(
      scope.getString(_streakSummaryKey),
    ).mergeDays(activeDates, today);

    try {
      await ApiClient.post('/student/sync-study-time',
          data: {
            'total_seconds': totalSeconds,
            'streak_days': streakSummary.streakDays,
          },
          sessionGeneration: gen);
    } catch (_) {
      return;
    }
    // Profile switched mid-sync: everything from here on belongs to
    // another student. Abort silently; nothing is written back.
    if (ApiClient.sessionGeneration != gen) return;
    final persistedSummary = ActivityStreakSummary.decode(
      scope.getString(_streakSummaryKey),
    ).mergeDays(activeDates, today);
    final encodedSummary = persistedSummary.encode();
    if (scope.getString(_streakSummaryKey) != encodedSummary) {
      await scope.setString(_streakSummaryKey, encodedSummary);
    }
    if (ApiClient.sessionGeneration != gen) return;

    // Compute and sync per-subject minutes
    final subjectMinutes = <String, int>{};
    for (final event in list) {
      if (event['action'] == 'study_session') {
        final meta = event['metadata'] as String?;
        if (meta != null) {
          try {
            final decoded = jsonDecode(meta);
            final subj = decoded['subject'] as String?;
            final secs = (decoded['duration_seconds'] as num?)?.toInt() ?? 0;
            if (subj != null && subj.isNotEmpty && secs > 0) {
              subjectMinutes[subj] = (subjectMinutes[subj] ?? 0) + secs;
            }
          } catch (_) {}
        }
      }
    }
    if (subjectMinutes.isNotEmpty) {
      final subjects = subjectMinutes.entries
          .map((e) => {
                'name': e.key,
                'minutes': (e.value / 60).round().clamp(0, 10080),
                'seconds': e.value.clamp(0, 604800),
              })
          .toList();
      try {
        await ApiClient.post('/student/sync-subject-time',
            data: {'subjects': subjects}, sessionGeneration: gen);
      } catch (_) {}
    }

    /// Save pruned list, merging any events appended while this sync was in
    /// flight so concurrent logAction calls are not silently lost.
    if (ApiClient.sessionGeneration != gen) return;
    final current = _decodeLocalEvents(scope.getString(_localEventsKey));
    final known = original.map(_eventKey).toSet();
    for (final event in current) {
      if (!known.contains(_eventKey(event))) {
        list.add(event);
      }
    }
    while (list.length > _maxLocalEvents) {
      list.removeAt(0);
    }
    if (ApiClient.sessionGeneration != gen) return;
    await scope.setString(_localEventsKey, jsonEncode(list));
    if (ApiClient.sessionGeneration != gen) return;
    try {
      final response =
          await ApiClient.get('/student/analytics', sessionGeneration: gen);
      if (response.statusCode == 200) {
        if (ApiClient.sessionGeneration == gen) {
          await scope.setString(_cachedAnalyticsKey, jsonEncode(response.data));
        }
      }
    } catch (_) {}
  }
}
