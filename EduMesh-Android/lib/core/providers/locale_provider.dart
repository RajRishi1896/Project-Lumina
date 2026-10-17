import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../utils/profile_scoped_prefs.dart';

/// The list of [Locale]s the app supports for translation lookups.
const List<Locale> appSupportedLocales = [
  Locale('en'),
  Locale('hi'),
  Locale('kn'),
  Locale('fr'),
  Locale('ta'),
  Locale('te'),
];

/// The locale language codes available for user selection.
const List<Map<String, String?>> appLanguageOptions = [
  {'code': 'en', 'label': 'English'},
  {'code': 'hi', 'label': 'हिन्दी'},
  {'code': 'kn', 'label': 'ಕನ್ನಡ'},
  {'code': 'fr', 'label': 'Français'},
  {'code': 'ta', 'label': 'தமிழ்'},
  {'code': 'te', 'label': 'తెలుగు'},
];

/// Reads the locale for the active profile, or the anonymous onboarding scope.
Future<Locale> loadProfileLocale({bool refreshPreferences = false}) async {
  try {
    final snapshot =
        await ProfileScopedPrefs.snapshot(reload: refreshPreferences);
    final code = snapshot.getString('app_locale');
    if (code != null &&
        appSupportedLocales.any((locale) => locale.languageCode == code)) {
      return Locale(code);
    }
  } catch (_) {
    // Keep background notifications usable if preferences are unavailable.
  }
  return const Locale('en');
}

/// Persists the choice through [ProfileScopedPrefs] so it survives restarts.
/// Defaults to `Locale('en')` if no preference is saved.
class LocaleNotifier extends Notifier<Locale> {
  bool _loaded = false;
  int _readGeneration = 0;

  /// Loads the persisted locale from profile-scoped preferences.
  ///
  /// Safe to call multiple times: only the first call reads storage.
  Future<void> load() async {
    if (_loaded) return;
    _loaded = true;
    await reload();
  }

  /// Reloads after an account switch without replacing the existing provider.
  Future<void> reload() async {
    final generation = ++_readGeneration;
    final locale = await loadProfileLocale();
    if (generation == _readGeneration) state = locale;
  }

  /// Sets the current locale and persists it.
  Future<void> setLocale(String code) async {
    if (!appSupportedLocales.any((locale) => locale.languageCode == code)) {
      return;
    }
    _readGeneration++;
    state = Locale(code);
    await ProfileScopedPrefs.setString('app_locale', code);
  }

  @override
  Locale build() => const Locale('en');
}

/// The Riverpod provider for the current app [Locale].
final localeProvider =
    NotifierProvider<LocaleNotifier, Locale>(LocaleNotifier.new);
