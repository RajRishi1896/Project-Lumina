import 'dart:async';
import 'dart:convert';
import 'package:dio/dio.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import '../../../core/network/api_client.dart';
import '../../../core/storage/db_helper.dart';
import '../../../core/utils/profile_scoped_prefs.dart';
import '../../../core/services/activity_tracker.dart';
import '../../../core/services/catalog_service.dart';
import '../../../shared/services/download_queue.dart';
import '../../../shared/services/download_service.dart';
import '../../../shared/services/share_server.dart';
import '../../../shared/services/connectivity_service.dart';
import '../../../shared/widgets/mini_player_controller.dart';

/// A singleton service managing student authentication and secure credential storage.
///
/// Wraps [FlutterSecureStorage] to persist user id, username, session token,
/// grade, and a local user database. Performs hub-verified login with offline
/// fallback using the stored session token.
class AuthService {
  static final AuthService _instance = AuthService._internal();
  factory AuthService() => _instance;
  AuthService._internal();

  /// Monotonic counter bumped whenever the active profile is suspended
  /// (logout or profile switch). Background operations snapshot it at start
  /// and re-check before writing across an identity transition.
  static int _sessionGeneration = 0;
  static Future<void> _credentialWriteTail = Future<void>.value();

  /// The current session generation (see [_sessionGeneration]).
  static int get sessionGeneration => _sessionGeneration;

  final _secureStorage = const FlutterSecureStorage();

  static const String _userIdKey = 'lumina_unique_user_id';
  static const String _usernameKey = 'lumina_username';
  static const String _usersListKey = 'lumina_users_list_secure';
  static const String _sessionTokenKey = 'session_token';
  static const String _refreshTokenKey = 'lumina_refresh_token';
  static const String _persistentKeyKey = 'lumina_persistent_key';
  static const String _gradeKey = 'lumina_grade';
  static const String _displayNameKey = 'lumina_display_name';

  Future<void> _writeCredential(
      String key, String? value, int expectedGeneration) {
    final previous = _credentialWriteTail;
    final operation = previous.catchError((Object _) {}).then((_) async {
      if (_sessionGeneration != expectedGeneration) return;
      if (value == null) {
        await _secureStorage.delete(key: key);
      } else {
        await _secureStorage.write(key: key, value: value);
      }
    });
    _credentialWriteTail = operation.catchError((Object _) {});
    return operation;
  }

  Future<void> _waitForCredentialWrites() async {
    await _credentialWriteTail;
  }

  /// The locally persisted unique user identifier, or `null` if no user is logged in.
  Future<String?> getUniqueUserId() async {
    return _secureStorage.read(key: _userIdKey);
  }

  /// The locally persisted username of the logged-in user, or `null` if not set.
  Future<String?> getLoggedUsername() async {
    return _secureStorage.read(key: _usernameKey);
  }

  /// The current session token used for authenticated API requests, or `null`.
  Future<String?> getSessionToken() async {
    return _secureStorage.read(key: _sessionTokenKey);
  }

  /// The grade level, defaulting to "General" if not set.
  Future<String> getGradeOrDefault() async {
    final g = await _secureStorage.read(key: _gradeKey);
    return (g != null && g.isNotEmpty) ? g : 'General';
  }

  /// Registers a new student account with the hub and persists credentials locally.
  ///
  /// Sends [username] and [password] to the `/register` endpoint. On success,
  /// stores the returned user id, session token, and username in secure
  /// storage for offline recognition. Returns `null` on success, or an error
  /// message string on failure.
  Future<String?> register({
    required String username,
    required String password,
    String? name,
  }) async {
    final requestGeneration = _sessionGeneration;
    try {
      final response = await ApiClient.post('/register',
          data: {
            'username': username,
            'name': name ?? username,
            'password': password,
          },
          sessionGeneration: requestGeneration);

      if (response.statusCode == null ||
          response.statusCode! < 200 ||
          response.statusCode! >= 300) {
        if (response.statusCode == 409) return 'username_taken';
        return 'registration_failed';
      }
      if (response.data == null || response.data is! Map) {
        return 'registration_failed';
      }
      final Map data = response.data;
      final String hubGeneratedId = data['id']?.toString() ?? '';
      final String? token = data['token']?.toString();
      final String? refreshToken = data['refresh_token']?.toString();
      final String? persistentKey = data['persistent_key']?.toString();
      if (_sessionGeneration != requestGeneration) return 'registration_failed';

      // Registration from the picker's "Add Profile" flow switches accounts:
      // suspend the outgoing student's producers before activating the new
      // one, or it could flush under the new profile's token.
      final generation = await _suspendIfSwitching(username,
          expectedGeneration: requestGeneration);
      if (generation == null) return 'registration_failed';

      await _rememberUser(
        username,
        hubGeneratedId,
        token: token,
        refreshToken: refreshToken,
        persistentKey: persistentKey,
        displayName: name,
        expectedGeneration: generation,
      );
      if (_sessionGeneration != generation) return 'registration_failed';

      await _writeCredential(_userIdKey, hubGeneratedId, generation);
      if (_sessionGeneration != generation) return 'registration_failed';
      await _writeCredential(_usernameKey, username, generation);
      if (_sessionGeneration != generation) return 'registration_failed';
      await ProfileScopedPrefs.setUserId(hubGeneratedId);
      if (_sessionGeneration != generation) return 'registration_failed';
      if (token != null) {
        await _writeCredential(_sessionTokenKey, token, generation);
        if (_sessionGeneration != generation) return 'registration_failed';
        ApiClient.setAuth(token);
      }

      if (refreshToken != null) {
        await _writeCredential(_refreshTokenKey, refreshToken, generation);
        if (_sessionGeneration != generation) return 'registration_failed';
      }
      if (persistentKey != null) {
        await _writeCredential(_persistentKeyKey, persistentKey, generation);
        if (_sessionGeneration != generation) return 'registration_failed';
      }

      await DBHelper().switchProfile(hubGeneratedId);
      if (_sessionGeneration != generation) return 'registration_failed';
      CatalogService.resetSyncCooldown();
      unawaited(ApiClient.autoConfigureRemote(deviceName: username));
      return null;
    } catch (e) {
      if (e is DioException && e.response != null) {
        if (e.response!.statusCode == 409) return 'username_taken';
        return 'registration_failed';
      }
      return 'registration_failed';
    }
  }

  /// Authenticates the student against the hub with offline fallback support.
  ///
  /// First attempts hub-verified login via `/student/token`. When the hub is
  /// unreachable and the username is known to this device, falls back to the
  /// stored session token (offline login). Returns `'ok'` on full success,
  /// `'local_only'` when the server is unreachable but the stored token is
  /// available, `'reset_required'` when the server indicates a password reset
  /// is needed, or `null` on failure.
  Future<String?> login({
    required String username,
    required String password,
  }) async {
    final requestGeneration = _sessionGeneration;
    try {
      // 1. Try hub-verified login first
      try {
        final loginResp = await ApiClient.post('/student/token',
            data: {
              'username': username,
              'password': password,
            },
            sessionGeneration: requestGeneration);
        if (loginResp.statusCode == 200 && loginResp.data is Map) {
          final respData = loginResp.data as Map;
          final String? token = respData['token']?.toString();
          final String? scholarId = respData['scholar_id']?.toString();
          final String? name = respData['name']?.toString();
          final bool resetReq = respData['reset_required'] == true;
          final String? grade = respData['grade']?.toString();
          if (token != null && scholarId != null) {
            if (_sessionGeneration != requestGeneration) return null;
            // Login after "Add Profile" switches accounts: suspend the
            // outgoing student's producers before the incoming profile is
            // activated.
            final generation = await _suspendIfSwitching(username,
                expectedGeneration: requestGeneration);
            if (generation == null) return null;
            await _writeCredential(_sessionTokenKey, token, generation);
            if (_sessionGeneration != generation) return null;
            await _writeCredential(_userIdKey, scholarId, generation);
            if (_sessionGeneration != generation) return null;
            await _writeCredential(_usernameKey, username, generation);
            if (_sessionGeneration != generation) return null;
            await ProfileScopedPrefs.setUserId(scholarId);
            if (_sessionGeneration != generation) return null;
            final refreshToken = respData['refresh_token']?.toString();
            final persistentKey = respData['persistent_key']?.toString();
            if (refreshToken != null && refreshToken.isNotEmpty) {
              await _writeCredential(
                  _refreshTokenKey, refreshToken, generation);
              if (_sessionGeneration != generation) return null;
            }
            if (persistentKey != null && persistentKey.isNotEmpty) {
              await _writeCredential(
                  _persistentKeyKey, persistentKey, generation);
              if (_sessionGeneration != generation) return null;
            }
            if (name != null && name.isNotEmpty) {
              await _writeCredential(_displayNameKey, name, generation);
              if (_sessionGeneration != generation) return null;
            }
            if (grade != null && grade.isNotEmpty) {
              await _writeCredential(_gradeKey, grade, generation);
              if (_sessionGeneration != generation) return null;
            }
            ApiClient.setAuth(token);
            await _rememberUser(username, scholarId,
                token: token,
                refreshToken: refreshToken,
                persistentKey: persistentKey,
                displayName: name,
                grade: grade,
                expectedGeneration: generation);
            if (_sessionGeneration != generation) return null;
            await DBHelper().switchProfile(scholarId);
            if (_sessionGeneration != generation) return null;
            CatalogService.resetSyncCooldown();
            if (!resetReq) {
              unawaited(ApiClient.autoConfigureRemote(deviceName: username));
            }
            return resetReq ? 'reset_required' : 'ok';
          }
        }
      } on DioException catch (e) {
        // Server unreachable (no status code): try offline login below.
        if (e.response?.statusCode != null) return null;
      } catch (_) {
        // Non-Dio failure (e.g. timeout): try offline login below.
      }
      if (_sessionGeneration != requestGeneration) return null;

      // 2. Offline fallback: the MATCHED profile's own stored token. Never
      // reuse the active session token here: it may belong to a different
      // profile, which would authenticate the entered user with another
      // child's credentials (split-brain).
      final users = await _getUsers();
      final profile = users.firstWhere(
        (u) => u['username'] == username,
        orElse: () => <String, dynamic>{},
      );
      final storedToken = profile['token']?.toString() ?? '';
      final userId = profile['userId']?.toString() ?? '';
      if (storedToken.isNotEmpty && userId.isNotEmpty) {
        final generation = await _suspendIfSwitching(username,
            expectedGeneration: requestGeneration);
        if (generation == null) return null;
        ApiClient.setAuth(storedToken);
        await _writeCredential(_sessionTokenKey, storedToken, generation);
        if (_sessionGeneration != generation) return null;
        await _saveSession(userId, username, expectedGeneration: generation);
        if (_sessionGeneration != generation) return null;
        await DBHelper().switchProfile(userId);
        if (_sessionGeneration != generation) return null;
        CatalogService.resetSyncCooldown();
        return 'local_only';
      }

      return null;
    } catch (e) {
      return null;
    }
  }

  /// Records a successfully verified username/userId pair in the local user
  /// list so offline login can recognise this device. Merges into an existing
  /// entry so previously stored tokens and metadata are preserved.
  Future<void> _rememberUser(
    String username,
    String userId, {
    String? token,
    String? refreshToken,
    String? persistentKey,
    String? displayName,
    String? grade,
    required int expectedGeneration,
  }) async {
    try {
      if (_sessionGeneration != expectedGeneration) return;
      final users = await _getUsers();
      if (_sessionGeneration != expectedGeneration) return;
      _upsertProfile(users, {
        'username': username,
        'userId': userId,
        if (token != null && token.isNotEmpty) 'token': token,
        if (refreshToken != null && refreshToken.isNotEmpty)
          'refreshToken': refreshToken,
        if (persistentKey != null && persistentKey.isNotEmpty)
          'persistentKey': persistentKey,
        if (displayName != null && displayName.isNotEmpty)
          'displayName': displayName,
        if (grade != null && grade.isNotEmpty) 'grade': grade,
      });
      await _saveUsers(users, expectedGeneration: expectedGeneration);
    } catch (_) {}
  }

  /// Inserts [entry] into [users], merging into an existing entry with the
  /// same `userId` (falling back to `username` when the id is missing).
  void _upsertProfile(
      List<Map<String, dynamic>> users, Map<String, dynamic> entry) {
    final userId = entry['userId']?.toString() ?? '';
    final username = entry['username']?.toString() ?? '';
    final index = users.indexWhere((u) {
      final id = u['userId']?.toString() ?? '';
      return (userId.isNotEmpty && id == userId) ||
          (userId.isEmpty && u['username'] == username);
    });
    if (index >= 0) {
      users[index] = {...users[index], ...entry};
    } else {
      users.add({...entry});
    }
  }

  /// Persists the known-profiles list to secure storage.
  Future<void> _saveUsers(List<Map<String, dynamic>> users,
      {int? expectedGeneration}) async {
    final generation = expectedGeneration ?? _sessionGeneration;
    await _writeCredential(_usersListKey, jsonEncode(users), generation);
  }

  /// The locally known student profiles (identity fields only, never tokens).
  ///
  /// Each entry contains `username`, `userId`, and optionally `displayName`.
  /// Used by the profile picker so children can switch without a password.
  Future<List<Map<String, dynamic>>> getKnownProfiles() async {
    final users = await _getUsers();
    final result = <Map<String, dynamic>>[];
    for (final u in users) {
      final userId = u['userId']?.toString() ?? '';
      final username = u['username']?.toString() ?? '';
      if (userId.isEmpty && username.isEmpty) continue;
      final displayName = u['displayName']?.toString() ?? '';
      result.add({
        'username': username,
        'userId': userId,
        if (displayName.isNotEmpty) 'displayName': displayName,
      });
    }
    return result;
  }

  /// Switches the active profile to the student identified by [userId].
  ///
  /// Works fully offline: restores that profile's identity and credentials
  /// from secure storage and re-arms the API auth header. Returns `false`
  /// when [userId] is not a known profile on this device.
  Future<bool> switchToProfile(String userId) async {
    final users = await _getUsers();
    Map<String, dynamic>? profile;
    for (final u in users) {
      if (u['userId']?.toString() == userId) {
        profile = u;
        break;
      }
    }
    if (profile == null || profile['username'] == null) return false;

    // Suspend producers before changing identity. The outgoing profile's DB
    // remains intact so its queued work and local history can resume when it
    // is selected again.
    final generation = await _suspendActiveProfile();
    if (generation == null) return false;
    await DBHelper().switchProfile(userId);
    if (_sessionGeneration != generation) return false;
    CatalogService.resetSyncCooldown();

    await _writeCredential(_userIdKey, userId, generation);
    if (_sessionGeneration != generation) return false;
    await _writeCredential(
        _usernameKey, profile['username'].toString(), generation);
    if (_sessionGeneration != generation) return false;
    await ProfileScopedPrefs.setUserId(userId);
    if (_sessionGeneration != generation) return false;
    final token = profile['token']?.toString() ?? '';
    final fields = <String, String>{
      _sessionTokenKey: token,
      _refreshTokenKey: profile['refreshToken']?.toString() ?? '',
      _persistentKeyKey: profile['persistentKey']?.toString() ?? '',
      _gradeKey: profile['grade']?.toString() ?? '',
      _displayNameKey: profile['displayName']?.toString() ?? '',
    };
    for (final entry in fields.entries) {
      if (_sessionGeneration != generation) return false;
      if (entry.value.isNotEmpty) {
        await _writeCredential(entry.key, entry.value, generation);
      } else {
        await _writeCredential(entry.key, null, generation);
      }
      if (_sessionGeneration != generation) return false;
    }
    if (token.isNotEmpty) {
      ApiClient.setAuth(token);
    } else {
      ApiClient.clearAuth();
    }
    await ShareServer().reconcileForActiveProfile();
    if (_sessionGeneration != generation) return false;
    await ConnectivityService().refreshProfile();
    return _sessionGeneration == generation;
  }

  /// Removes the active profile (tokens and its list entry) from the device,
  /// keeping all other known profiles switchable. Called by [logout].
  Future<bool> _removeActiveProfile({int? expectedGeneration}) async {
    final generation =
        await _suspendActiveProfile(expectedGeneration: expectedGeneration);
    if (generation == null) return false;
    try {
      final activeId = await _secureStorage.read(key: _userIdKey);
      if (_sessionGeneration != generation) return false;
      final activeUsername = await _secureStorage.read(key: _usernameKey);
      if (_sessionGeneration != generation) return false;
      final users = await _getUsers();
      if (_sessionGeneration != generation) return false;
      users.removeWhere((u) {
        final id = u['userId']?.toString() ?? '';
        return (activeId != null && activeId.isNotEmpty && id == activeId) ||
            (activeId == null && u['username'] == activeUsername);
      });
      await _saveUsers(users, expectedGeneration: generation);
    } catch (_) {}
    for (final key in [
      _userIdKey,
      _usernameKey,
      _sessionTokenKey,
      _refreshTokenKey,
      _persistentKeyKey,
      _gradeKey,
      _displayNameKey,
    ]) {
      if (_sessionGeneration != generation) return false;
      try {
        await _writeCredential(key, null, generation);
      } catch (_) {}
    }
    if (_sessionGeneration != generation) return false;
    await ProfileScopedPrefs.clearUserId();
    if (_sessionGeneration != generation) return false;
    ApiClient.clearAuth();
    await DBHelper().switchProfile(null);
    return _sessionGeneration == generation;
  }

  /// Stops background producers before a profile switch or logout. Durable
  /// rows stay in the outgoing profile's database and are never exposed to a
  /// different identity.
  Future<int?> _suspendActiveProfile({int? expectedGeneration}) async {
    if (expectedGeneration != null &&
        _sessionGeneration != expectedGeneration) {
      return null;
    }
    // Bump FIRST so in-flight operations stop before the database identity
    // changes.
    final generation = ++_sessionGeneration;
    await DownloadService.cancelTrackedDownloads();
    if (_sessionGeneration != generation) return null;
    await ShareServer().stop();
    if (_sessionGeneration != generation) return null;
    ActivityTracker().resetSessionState();
    await DownloadQueue().clearAndWait();
    if (_sessionGeneration != generation) return null;
    MiniPlayerController().stop();
    await _waitForCredentialWrites();
    if (_sessionGeneration != generation) return null;
    return generation;
  }

  /// Suspends producers only when [username] differs from the currently
  /// active profile, so re-authenticating as the same student keeps work live.
  Future<int?> _suspendIfSwitching(String username,
      {required int expectedGeneration}) async {
    if (_sessionGeneration != expectedGeneration) return null;
    try {
      final active = await _secureStorage.read(key: _usernameKey);
      if (_sessionGeneration != expectedGeneration) return null;
      if (active != null && active == username) return expectedGeneration;
    } catch (_) {}
    return _suspendActiveProfile(expectedGeneration: expectedGeneration);
  }

  /// Clears credentials and active identity without a network call.
  ///
  /// Profile-owned databases and downloaded files remain on the device.
  ///
  /// Used by [ApiClient]'s 401 terminal path, where a networked logout could
  /// 401 again and re-enter the interceptor (circular await / app freeze).
  Future<bool> logoutLocal({int? expectedGeneration}) async {
    return _removeActiveProfile(expectedGeneration: expectedGeneration);
  }

  /// Logs the student out of the hub and removes only the active profile
  /// from this device. Other known profiles stay switchable.
  Future<void> logout() async {
    final generation = _sessionGeneration;
    try {
      final refreshToken = await _secureStorage.read(key: _refreshTokenKey);
      if (_sessionGeneration != generation) return;
      final persistentKey = await _secureStorage.read(key: _persistentKeyKey);
      if (_sessionGeneration != generation) return;
      await ApiClient.post('/logout',
          data: {'refresh_token': refreshToken, 'persistent_key': persistentKey},
          sessionGeneration: generation);
    } catch (_) {}
    if (_sessionGeneration == generation) {
      await _removeActiveProfile(expectedGeneration: generation);
    }
  }

  /// The stored display name for the logged-in student, or `null` if not set.
  Future<String?> getDisplayName() async {
    return _secureStorage.read(key: _displayNameKey);
  }

  /// Caches the username locally without hitting the server.
  Future<void> cacheUsername(String username) async {
    final generation = _sessionGeneration;
    await _writeCredential(_usernameKey, username, generation);
  }

  /// Caches the display name locally without hitting the server.
  Future<void> cacheDisplayName(String name) async {
    final generation = _sessionGeneration;
    await _writeCredential(_displayNameKey, name, generation);
    if (_sessionGeneration != generation) return;
    await _patchActiveProfile({'displayName': name},
        expectedGeneration: generation);
  }

  /// Updates the student's display name on the hub and persists it locally.
  Future<bool> setDisplayName(String name) async {
    final generation = _sessionGeneration;
    await _writeCredential(_displayNameKey, name, generation);
    if (_sessionGeneration != generation) return false;
    await _patchActiveProfile({'displayName': name},
        expectedGeneration: generation);
    if (_sessionGeneration != generation) return false;
    try {
      await ApiClient.post('/student/profile/update',
          data: {'name': name}, sessionGeneration: generation);
      return true;
    } catch (_) {
      return false;
    }
  }

  Future<void> _saveSession(String id, String username,
      {required int expectedGeneration}) async {
    await _writeCredential(_userIdKey, id, expectedGeneration);
    if (_sessionGeneration != expectedGeneration) return;
    await _writeCredential(_usernameKey, username, expectedGeneration);
    if (_sessionGeneration != expectedGeneration) return;
    await ProfileScopedPrefs.setUserId(id);
  }

  /// Consecutive [_getUsers] failures; 2 in a row means the users-list entry
  /// is genuinely corrupted (e.g. Android Keystore broken after lock-screen
  /// removal), not a transient read error.
  static int _usersListReadFailures = 0;

  Future<List<Map<String, dynamic>>> _getUsers() async {
    final generation = _sessionGeneration;
    try {
      final String? usersJson = await _secureStorage.read(key: _usersListKey);
      if (usersJson == null) {
        _usersListReadFailures = 0;
        return [];
      }
      final users = List<Map<String, dynamic>>.from(jsonDecode(usersJson));
      _usersListReadFailures = 0;
      return users;
    } catch (e) {
      _usersListReadFailures++;
      // EDGE CASE: If Android Keystore is corrupted (e.g. user removed lock
      // screen PIN), read() throws on every call. Remove ONLY the users list,
      // and only after repeated failures: a single transient error must not
      // discard every profile, and deleteAll() would nuke the active session.
      if (_usersListReadFailures >= 2) {
        _usersListReadFailures = 0;
        try {
          await _writeCredential(_usersListKey, null, generation);
        } catch (_) {}
      }
      return [];
    }
  }

  /// Refreshes the session token using the stored refresh token.
  ///
  /// POSTs the refresh_token to `/student/refresh-token`. On success, stores
  /// the new token chain (session, refresh, persistent, encryption). Falls
  /// back to [renewSession] if the refresh token is expired or invalid.
  /// Returns `true` if the session was successfully refreshed.
  Future<bool> refreshSession() async {
    // Snapshot BEFORE the network round-trip: if a profile switch lands
    // while the refresh is in flight, these derived tokens belong to the
    // previous student and must not be written into the new profile's
    // record or pushed into the shared auth header.
    final gen = _sessionGeneration;
    try {
      final refreshToken = await _secureStorage.read(key: _refreshTokenKey);
      if (_sessionGeneration != gen) return false;
      if (refreshToken == null || refreshToken.isEmpty) {
        return await renewSession(expectedGeneration: gen);
      }
      final userId = await _secureStorage.read(key: _userIdKey);
      if (_sessionGeneration != gen) return false;
      final response = await ApiClient.post('/student/refresh-token',
          data: {
            'refresh_token': refreshToken,
          },
          sessionGeneration: gen);
      if (response.statusCode == 200 && response.data is Map) {
        final data = response.data as Map;
        final token = data['token']?.toString() ?? '';
        if (token.isNotEmpty) {
          if (_sessionGeneration != gen) return false;
          await _writeCredential(_sessionTokenKey, token, gen);
          if (_sessionGeneration != gen) return false;
          final newRefreshToken = data['refresh_token']?.toString();
          final persistentKey = data['persistent_key']?.toString();
          if (newRefreshToken != null && newRefreshToken.isNotEmpty) {
            await _writeCredential(_refreshTokenKey, newRefreshToken, gen);
            if (_sessionGeneration != gen) return false;
          }
          if (persistentKey != null && persistentKey.isNotEmpty) {
            await _writeCredential(_persistentKeyKey, persistentKey, gen);
            if (_sessionGeneration != gen) return false;
          }
          if (_sessionGeneration != gen) return false;
          ApiClient.setAuth(token);
          await _patchActiveProfile({
            'token': token,
            'refreshToken': newRefreshToken ?? '',
            'persistentKey': persistentKey ?? ''
          }, expectedUserId: userId, expectedGeneration: gen);
          return true;
        }
      }
      if (_sessionGeneration != gen) return false;
      return await renewSession(expectedGeneration: gen);
    } catch (_) {
      if (_sessionGeneration != gen) return false;
      return await renewSession(expectedGeneration: gen);
    }
  }

  /// Renews the session using the persistent key.
  ///
  /// POSTs the persistent_key to `/student/renew-session`. On success, stores
  /// the new token chain. Returns `true` on success, `false` if the persistent
  /// key is expired or the hub is unreachable (user must re-login).
  Future<bool> renewSession({int? expectedGeneration}) async {
    // Same guard as [refreshSession]: the persistent-key round-trip can
    // outlive a profile switch, and its derived tokens are then stale.
    final gen = expectedGeneration ?? _sessionGeneration;
    if (_sessionGeneration != gen) return false;
    try {
      final persistentKey = await _secureStorage.read(key: _persistentKeyKey);
      if (_sessionGeneration != gen) return false;
      if (persistentKey == null || persistentKey.isEmpty) return false;
      final response = await ApiClient.post('/student/renew-session',
          data: {
            'persistent_key': persistentKey,
          },
          sessionGeneration: gen);
      if (response.statusCode == 200 && response.data is Map) {
        final data = response.data as Map;
        final token = data['token']?.toString() ?? '';
        if (token.isNotEmpty) {
          if (_sessionGeneration != gen) return false;
          await _writeCredential(_sessionTokenKey, token, gen);
          if (_sessionGeneration != gen) return false;
          final newRefreshToken = data['refresh_token']?.toString();
          final newPersistentKey = data['persistent_key']?.toString();
          if (newRefreshToken != null && newRefreshToken.isNotEmpty) {
            await _writeCredential(_refreshTokenKey, newRefreshToken, gen);
            if (_sessionGeneration != gen) return false;
          }
          if (newPersistentKey != null && newPersistentKey.isNotEmpty) {
            await _writeCredential(_persistentKeyKey, newPersistentKey, gen);
            if (_sessionGeneration != gen) return false;
          }
          if (_sessionGeneration != gen) return false;
          ApiClient.setAuth(token);
          await _patchActiveProfile({
            'token': token,
            'refreshToken': newRefreshToken ?? '',
            'persistentKey': newPersistentKey ?? ''
          }, expectedGeneration: gen);
          return true;
        }
      }
      return false;
    } catch (_) {
      return false;
    }
  }

  /// Persists the student's grade level to secure storage.
  ///
  /// Used by [StudentProfilePage] when the user edits their grade so the value
  /// survives app restarts and is available offline.
  Future<void> saveGrade(String grade) async {
    final generation = _sessionGeneration;
    final userId = await _secureStorage.read(key: _userIdKey);
    if (_sessionGeneration != generation) return;
    await _writeCredential(_gradeKey, grade, generation);
    if (_sessionGeneration != generation) return;
    await _patchActiveProfile({'grade': grade},
        expectedUserId: userId, expectedGeneration: generation);
  }

  /// Mirrors refreshed credentials or edited metadata ([patch]) into the
  /// active profile's list entry so [switchToProfile] and the profile picker
  /// see fresh values. Empty values are skipped.
  Future<void> _patchActiveProfile(Map<String, String> patch,
      {String? expectedUserId, int? expectedGeneration}) async {
    try {
      final generation = expectedGeneration ?? _sessionGeneration;
      if (_sessionGeneration != generation) return;
      final activeId =
          expectedUserId ?? await _secureStorage.read(key: _userIdKey);
      if (_sessionGeneration != generation) return;
      if (activeId == null || activeId.isEmpty) return;
      final users = await _getUsers();
      if (_sessionGeneration != generation) return;
      final index =
          users.indexWhere((u) => u['userId']?.toString() == activeId);
      if (index < 0) return;
      patch.forEach((key, value) {
        if (value.isNotEmpty) users[index][key] = value;
      });
      if (_sessionGeneration == generation) {
        await _saveUsers(users, expectedGeneration: generation);
      }
    } catch (_) {}
  }
}
