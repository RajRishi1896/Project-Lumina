import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:shared_preferences_platform_interface/shared_preferences_platform_interface.dart';

import 'package:edumesh_android/core/providers/locale_provider.dart';
import 'package:edumesh_android/core/utils/profile_scoped_prefs.dart';

void main() {
  setUp(() {
    SharedPreferences.setMockInitialValues({});
  });

  test('first profile inherits the anonymous onboarding locale', () async {
    final container = ProviderContainer();
    addTearDown(container.dispose);
    final notifier = container.read(localeProvider.notifier);
    await notifier.setLocale('ta');

    await ProfileScopedPrefs.setUserId('first-profile');

    expect(await ProfileScopedPrefs.getString('app_locale'), 'ta');
    final prefs = await SharedPreferences.getInstance();
    expect(prefs.getString('first-profile_app_locale'), 'ta');
    expect(prefs.getString('app_locale'), isNull);
  });

  test('anonymous locale migration preserves a returning profile choice',
      () async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('app_locale', 'ta');
    await prefs.setString('returning-profile_app_locale', 'hi');

    await ProfileScopedPrefs.setUserId('returning-profile');

    expect(await ProfileScopedPrefs.getString('app_locale'), 'hi');
    expect(prefs.getString('app_locale'), isNull);
  });

  test('locale notifier reloads the selected profile in its existing scope',
      () async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('profile_scope_user_id', 'profile-a');
    await prefs.setString('profile-a_app_locale', 'ta');
    await prefs.setString('profile-b_app_locale', 'hi');
    final container = ProviderContainer();
    addTearDown(container.dispose);
    final notifier = container.read(localeProvider.notifier);

    await notifier.load();
    expect(container.read(localeProvider), const Locale('ta'));

    await ProfileScopedPrefs.setUserId('profile-b');
    await notifier.reload();

    expect(container.read(localeProvider), const Locale('hi'));
  });

  test('background locale lookup uses the active profile namespace', () async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('profile_scope_user_id', 'profile-b');
    await prefs.setString('app_locale', 'ta');
    await prefs.setString('profile-b_app_locale', 'hi');

    expect(await loadProfileLocale(), const Locale('hi'));
  });

  test(
      'background locale lookup refreshes preferences changed by another isolate',
      () async {
    SharedPreferences.setMockInitialValues({
      'profile_scope_user_id': 'profile-a',
      'profile-a_app_locale': 'ta',
      'profile-b_app_locale': 'hi',
    });
    final prefs = await SharedPreferences.getInstance();
    expect(await loadProfileLocale(), const Locale('ta'));

    await SharedPreferencesStorePlatform.instance.setValue(
      'String',
      'flutter.profile_scope_user_id',
      'profile-b',
    );

    expect(await loadProfileLocale(), const Locale('ta'));
    expect(
      await loadProfileLocale(refreshPreferences: true),
      const Locale('hi'),
    );
    expect(prefs.getString('profile_scope_user_id'), 'profile-b');
  });
}
