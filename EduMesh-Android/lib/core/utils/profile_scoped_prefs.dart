import 'package:shared_preferences/shared_preferences.dart';

/// Prefixes SharedPreferences keys with the current user ID so each
/// profile gets its own namespace. Falls back to unprefixed keys
/// when no user is logged in (e.g., during initial setup).
///
/// The user ID is read from SharedPreferences (not secure storage) to
/// avoid platform-channel hangs in the test runner.
class ProfileScopedPrefs {
  static const _userIdPrefKey = 'profile_scope_user_id';

  /// Captures the current profile namespace and its SharedPreferences handle.
  ///
  /// Use one snapshot for a read/modify/write sequence so a profile switch
  /// cannot make the read use one namespace and the write another.
  static Future<ProfileScopedPrefsSnapshot> snapshot(
      {bool reload = false}) async {
    final prefs = await SharedPreferences.getInstance();
    if (reload) await prefs.reload();
    final userId = prefs.getString(_userIdPrefKey);
    return ProfileScopedPrefsSnapshot(
        prefs, userId == null ? '' : '${userId}_');
  }

  static Future<String> _prefix() async {
    final prefs = await SharedPreferences.getInstance();
    final userId = prefs.getString(_userIdPrefKey);
    return userId != null ? '${userId}_' : '';
  }

  /// Stores the user ID used for key prefixing. Call this after login
  /// so subsequent reads scope to the correct profile. When there is no
  /// active profile, carries an onboarding locale into the first profile
  /// without replacing a preference already saved for that profile.
  static Future<void> setUserId(String userId) async {
    final prefs = await SharedPreferences.getInstance();
    final activeUserId = prefs.getString(_userIdPrefKey);
    if (activeUserId == null) {
      final anonymousLocale = prefs.getString('app_locale');
      final profileLocaleKey = '${userId}_app_locale';
      if (anonymousLocale != null) {
        if (prefs.getString(profileLocaleKey) == null) {
          await prefs.setString(profileLocaleKey, anonymousLocale);
        }
        await prefs.remove('app_locale');
      }
    }
    await prefs.setString(_userIdPrefKey, userId);
  }

  /// Clears the scoped user ID. Call this on logout.
  static Future<void> clearUserId() async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_userIdPrefKey);
  }

  static Future<bool> getBool(String key) async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getBool('${await _prefix()}$key') ?? false;
  }

  static Future<void> setBool(String key, bool value) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool('${await _prefix()}$key', value);
  }

  static Future<String?> getString(String key) async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getString('${await _prefix()}$key');
  }

  static Future<void> setString(String key, String value) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('${await _prefix()}$key', value);
  }

  static Future<int> getInt(String key) async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getInt('${await _prefix()}$key') ?? 0;
  }

  static Future<void> setInt(String key, int value) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setInt('${await _prefix()}$key', value);
  }

  static Future<List<String>> getStringList(String key) async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getStringList('${await _prefix()}$key') ?? const [];
  }

  static Future<void> setStringList(String key, List<String> value) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setStringList('${await _prefix()}$key', value);
  }

  static Future<void> remove(String key) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove('${await _prefix()}$key');
  }
}

/// A preference view bound to the profile captured before an async operation.
class ProfileScopedPrefsSnapshot {
  final SharedPreferences _prefs;
  final String _prefix;

  const ProfileScopedPrefsSnapshot(this._prefs, this._prefix);

  /// Whether the captured profile's [key] is true; false when absent.
  bool getBool(String key) => _prefs.getBool('$_prefix$key') ?? false;

  /// The captured profile's string for [key], or null when absent.
  String? getString(String key) => _prefs.getString('$_prefix$key');

  /// The captured profile's integer for [key], or zero when absent.
  int getInt(String key) => _prefs.getInt('$_prefix$key') ?? 0;

  /// The captured profile's string list for [key], or an empty list.
  List<String> getStringList(String key) =>
      _prefs.getStringList('$_prefix$key') ?? const [];

  Future<bool> setBool(String key, bool value) =>
      _prefs.setBool('$_prefix$key', value);
  Future<bool> setString(String key, String value) =>
      _prefs.setString('$_prefix$key', value);
  Future<bool> setInt(String key, int value) =>
      _prefs.setInt('$_prefix$key', value);
  Future<bool> setStringList(String key, List<String> value) =>
      _prefs.setStringList('$_prefix$key', value);
  Future<bool> remove(String key) => _prefs.remove('$_prefix$key');
}
