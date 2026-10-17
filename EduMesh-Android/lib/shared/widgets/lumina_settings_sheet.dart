import 'dart:async';
import 'package:edumesh_android/core/navigation/lumina_transitions.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_screenutil/flutter_screenutil.dart';
import 'package:app_settings/app_settings.dart';
import '../../../core/theme/theme_provider.dart';
import '../../../core/providers/locale_provider.dart';
import '../../../core/providers/animation_prefs.dart';
import '../../../core/constants/app_spacing.dart';
import '../../../core/constants/password_strength.dart';
import '../../../core/network/api_client.dart';
import '../../../core/utils/profile_scoped_prefs.dart';
import '../../../shared/services/connectivity_service.dart';
import '../../../shared/services/share_server.dart';
import '../../../features/auth/data/auth_service.dart';
import 'package:edumesh_android/l10n/app_localizations.dart';
import '../../../features/auth/presentation/profile_picker_page.dart';
import '../../../shared/widgets/offline_library_page.dart';

/// A bottom-sheet settings panel displayed inside the app.
///
/// Contains a dark-mode toggle, navigation to the offline library,
/// network settings, language selection, account settings with password
/// change, and a log-out action that returns the user to the [WelcomePage].
class LuminaSettingsSheet extends ConsumerWidget {
  const LuminaSettingsSheet({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final cs = Theme.of(context).colorScheme;

    final items = _settingsItems(context, ref);
    return Container(
      padding: EdgeInsets.only(top: AppSpacing.sm.h),
      decoration: BoxDecoration(
        color: cs.surface,
        borderRadius:
            BorderRadius.vertical(top: Radius.circular(AppSpacing.radiusXl.r)),
      ),
      child: Align(
        alignment: Alignment.topCenter,
        child: ConstrainedBox(
          constraints:
              const BoxConstraints(maxWidth: AppSpacing.maxContentWidth),
          child: ListView(
            padding: EdgeInsets.only(bottom: AppSpacing.section.h),
            children: items,
          ),
        ),
      ),
    );
  }

  List<Widget> _settingsItems(BuildContext context, WidgetRef ref) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    return [
      Center(
        child: Container(
          width: AppSpacing.sectionLg.w,
          height: AppSpacing.xs.h,
          decoration: BoxDecoration(
            color: cs.outlineVariant,
            borderRadius: BorderRadius.circular(AppSpacing.radiusSm),
          ),
        ),
      ),
      SizedBox(height: AppSpacing.lg.h),

      Padding(
        padding: EdgeInsetsDirectional.only(
            start: AppSpacing.lg.w,
            end: AppSpacing.sm.w,
            bottom: AppSpacing.sm.h),
        child: Row(
          children: [
            Expanded(
              child: Text(AppLocalizations.of(context)!.settingsSheetTitle,
                  style: tt.titleLarge?.copyWith(color: cs.onSurface)),
            ),
            IconButton(
              icon: const Icon(Icons.close),
              tooltip: AppLocalizations.of(context)!.settingsSheetClose,
              onPressed: () => Navigator.pop(context),
            ),
          ],
        ),
      ),

      Consumer(builder: (context, ref, child) {
        final themeMode = ref.watch(themeModeProvider);
        final isDark = themeMode == ThemeMode.dark;
        final l10n = AppLocalizations.of(context)!;
        return SwitchListTile(
          secondary: Icon(isDark ? Icons.dark_mode : Icons.light_mode,
              color: cs.primary),
          title: Text(isDark ? l10n.darkModeLabel : l10n.lightModeLabel),
          subtitle: Text(isDark
              ? l10n.switchToLightThemeSubtitle
              : l10n.switchToDarkThemeSubtitle),
          value: isDark,
          onChanged: (val) {
            ref
                .read(themeModeProvider.notifier)
                .setMode(val ? ThemeMode.dark : ThemeMode.light);
          },
        );
      }),

      // App icon toggle
      Consumer(builder: (context, ref, child) {
        final useDarkIcon = ref.watch(appIconProvider);
        final l10n = AppLocalizations.of(context)!;
        return SwitchListTile(
          secondary: Icon(Icons.grid_view, color: cs.primary),
          title: Text(useDarkIcon ? l10n.appIconLabel : l10n.appIconLightLabel),
          subtitle: Text(useDarkIcon
              ? l10n.appIconDarkSubtitle
              : l10n.appIconLightSubtitle),
          value: useDarkIcon,
          onChanged: (val) {
            ref.read(appIconProvider.notifier).setDarkIcon(val);
          },
        );
      }),

      // Animations toggle (global, OFF by default)
      ListenableBuilder(
        listenable: AnimationPrefs(),
        builder: (context, _) {
          final l10n = AppLocalizations.of(context)!;
          return SwitchListTile(
            secondary: Icon(Icons.animation, color: cs.primary),
            title: Text(l10n.settingsAnimationsTitle),
            subtitle: Text(l10n.settingsAnimationsSubtitle),
            value: AnimationPrefs().enabled,
            onChanged: (val) => AnimationPrefs().setEnabled(val),
          );
        },
      ),

      // Share files toggle
      const _ShareToggleTile(),

      // Storage
      ListTile(
        leading: Icon(Icons.storage, color: cs.primary),
        title: Text(AppLocalizations.of(context)!.storageOfflineLibraryTitle),
        subtitle:
            Text(AppLocalizations.of(context)!.storageOfflineLibrarySubtitle),
        onTap: () {
          final nav = Navigator.of(context);
          nav.pop();
          nav.push(luminaRoute(builder: (_) => const OfflineLibraryPage()));
        },
      ),

      // Network
      ListTile(
        leading: Icon(Icons.wifi, color: cs.primary),
        title: Text(AppLocalizations.of(context)!.networkSettingsTitle),
        subtitle: Text(AppLocalizations.of(context)!.networkSettingsSubtitle),
        onTap: () {
          Navigator.pop(context);
          AppSettings.openAppSettings(type: AppSettingsType.wifi);
        },
      ),

      // Language
      Consumer(builder: (context, ref, child) {
        final locale = ref.watch(localeProvider);
        final l10n = AppLocalizations.of(context)!;
        final currentLabel = _languageLabel(locale.languageCode);
        return ListTile(
          leading: Icon(Icons.language, color: cs.primary),
          title: Text(l10n.settingsLanguageTitle),
          subtitle: Text(currentLabel),
          onTap: () {
            showLuminaDialog(
              context: context,
              builder: (ctx) => SimpleDialog(
                title: Text(l10n.settingsLanguagePickerTitle),
                children: appLanguageOptions
                    .map((o) => ListTile(
                          leading: o['code'] == locale.languageCode
                              ? Icon(Icons.check, color: cs.primary)
                              : const SizedBox(width: AppSpacing.xxl),
                          title: Text(_languageLabel(o['code']!)),
                          onTap: () async {
                            final navigator = Navigator.of(ctx);
                            await ref
                                .read(localeProvider.notifier)
                                .setLocale(o['code']!);
                            if (navigator.mounted) navigator.pop();
                          },
                        ))
                    .toList(),
              ),
            );
          },
        );
      }),

      // Account Settings
      ListenableBuilder(
        listenable: ConnectivityService(),
        builder: (context, _) {
          final connected = ConnectivityService().isOnline;
          final l10n = AppLocalizations.of(context)!;
          return ListTile(
            leading: connected
                ? Icon(Icons.person, color: cs.primary)
                : Icon(Icons.person_outline, color: cs.outline),
            title: Text(l10n.settingsAccountTitle,
                style: tt.bodyMedium
                    ?.copyWith(color: connected ? cs.onSurface : cs.outline)),
            subtitle: Text(
                connected
                    ? l10n.settingsAccountSubtitleOnline
                    : l10n.settingsAccountSubtitleOffline,
                style: tt.bodySmall?.copyWith(
                    color: connected ? cs.onSurfaceVariant : cs.outline)),
            onTap: connected ? () => _showChangePasswordDialog(context) : null,
          );
        },
      ),

      const Divider(),

      ListTile(
        leading: Icon(Icons.logout, color: Theme.of(context).colorScheme.error),
        title: Text(AppLocalizations.of(context)!.logOutButtonLabel,
            style: tt.titleSmall
                ?.copyWith(color: Theme.of(context).colorScheme.error)),
        onTap: () async {
          await AuthService().logout();
          if (context.mounted) {
            unawaited(routeAfterLogout(Navigator.of(context)));
          }
        },
      ),
      SizedBox(height: AppSpacing.sm.h),
    ];
  }
}

/// A settings toggle that controls whether nearby students may download
/// files saved on this phone. When switched ON the [ShareServer] starts
/// serving; when OFF it stops.
class _ShareToggleTile extends StatefulWidget {
  const _ShareToggleTile();

  @override
  State<_ShareToggleTile> createState() => _ShareToggleTileState();
}

class _ShareToggleTileState extends State<_ShareToggleTile> {
  bool _enabled = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      // Show the real serving state, not the pref: a failed bind must not
      // read as ON while nothing serves.
      if (mounted) setState(() => _enabled = ShareServer().isServing);
    });
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final l10n = AppLocalizations.of(context)!;
    return SwitchListTile(
      secondary: Icon(Icons.share, color: cs.primary),
      title: Text(l10n.shareSettingsTitle),
      subtitle: Text(l10n.shareSettingsDescription),
      value: _enabled,
      onChanged: (val) async {
        await ProfileScopedPrefs.setBool(ShareServer.enabledPrefKey, val);
        // start() is idempotent and swallows its own bind errors, so
        // tapping ON again after a failure retries cleanly.
        if (val) {
          await ShareServer().start();
        } else {
          await ShareServer().stop();
        }
        if (mounted) setState(() => _enabled = ShareServer().isServing);
      },
    );
  }
}

/// Displays a dialog for changing the student's password.
///
/// Requires the user to enter their current password and a new one
/// (min 8 chars, uppercase, lowercase, digit). On success, sends a
/// `POST /student/change-password` request and shows a snackbar.
/// The [context] must be within a widget tree that has [ApiClient] available.
void _showChangePasswordDialog(BuildContext context) {
  final cs = Theme.of(context).colorScheme;
  final tt = Theme.of(context).textTheme;
  final l10n = AppLocalizations.of(context)!;
  final oldPwdCtrl = TextEditingController();
  final newPwdCtrl = TextEditingController();
  final confirmPwdCtrl = TextEditingController();

  showLuminaDialog(
    context: context,
    builder: (ctx) {
      bool obscureOld = true;
      bool obscureNew = true;
      bool obscureConfirm = true;
      String? error;
      bool loading = false;
      return StatefulBuilder(
        builder: (context, setState) {
          return ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 440),
            child: AlertDialog(
              shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(24.r)),
              scrollable: true,
              title: Text(l10n.dialogChangePasswordTitle,
                  style: tt.titleLarge
                      ?.copyWith(fontWeight: AppSpacing.weightDisplay)),
              content: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Text(l10n.dialogChangePasswordBody,
                      style:
                          tt.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
                  SizedBox(height: AppSpacing.lg.h),
                  TextField(
                    controller: oldPwdCtrl,
                    obscureText: obscureOld,
                    decoration: InputDecoration(
                      labelText: l10n.labelCurrentPassword,
                      border: const OutlineInputBorder(),
                      suffixIcon: IconButton(
                        icon: Icon(obscureOld
                            ? Icons.visibility_off_outlined
                            : Icons.visibility_outlined),
                        onPressed: () =>
                            setState(() => obscureOld = !obscureOld),
                      ),
                    ),
                  ),
                  SizedBox(height: AppSpacing.md.h),
                  TextField(
                    controller: newPwdCtrl,
                    obscureText: obscureNew,
                    decoration: InputDecoration(
                      labelText: l10n.labelNewPassword,
                      border: const OutlineInputBorder(),
                      suffixIcon: IconButton(
                        icon: Icon(obscureNew
                            ? Icons.visibility_off_outlined
                            : Icons.visibility_outlined),
                        onPressed: () =>
                            setState(() => obscureNew = !obscureNew),
                      ),
                    ),
                  ),
                  Padding(
                    padding: EdgeInsets.only(top: AppSpacing.xs.h),
                    child: Text(l10n.hintPasswordRequirements,
                        style: tt.labelSmall?.copyWith(color: cs.outline)),
                  ),
                  SizedBox(height: AppSpacing.md.h),
                  TextField(
                    controller: confirmPwdCtrl,
                    obscureText: obscureConfirm,
                    decoration: InputDecoration(
                      labelText: l10n.labelConfirmPassword,
                      border: const OutlineInputBorder(),
                      suffixIcon: IconButton(
                        icon: Icon(obscureConfirm
                            ? Icons.visibility_off_outlined
                            : Icons.visibility_outlined),
                        onPressed: () =>
                            setState(() => obscureConfirm = !obscureConfirm),
                      ),
                    ),
                  ),
                  if (error != null)
                    Padding(
                      padding: EdgeInsets.only(top: AppSpacing.sm.h),
                      child: Text(error!,
                          style: tt.bodySmall?.copyWith(color: cs.error)),
                    ),
                  if (loading)
                    Padding(
                      padding: EdgeInsets.only(top: AppSpacing.md.h),
                      child: CircularProgressIndicator(color: cs.tertiary),
                    ),
                ],
              ),
              actions: [
                Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    SizedBox(
                      width: double.infinity,
                      child: ElevatedButton(
                        onPressed: loading
                            ? null
                            : () async {
                                final old = oldPwdCtrl.text;
                                final pwd = newPwdCtrl.text;
                                if (old.isEmpty) {
                                  setState(() => error =
                                      l10n.errorCurrentPasswordRequired);
                                  return;
                                }
                                if (pwd.length < 8) {
                                  setState(() =>
                                      error = l10n.errorPasswordMinLength);
                                  return;
                                }
                                if (pwd != confirmPwdCtrl.text) {
                                  setState(() =>
                                      error = l10n.errorPasswordsDoNotMatch);
                                  return;
                                }
                                if (!pwd.contains(upperCaseRegExp) ||
                                    !pwd.contains(lowerCaseRegExp) ||
                                    !pwd.contains(digitRegExp)) {
                                  setState(() =>
                                      error = l10n.errorPasswordComplexity);
                                  return;
                                }
                                setState(() {
                                  error = null;
                                  loading = true;
                                });
                                try {
                                  await ApiClient.post(
                                      '/student/change-password',
                                      data: {
                                        'old_password': old,
                                        'new_password': pwd,
                                      });
                                  if (context.mounted) {
                                    Navigator.of(ctx).pop();
                                    ScaffoldMessenger.of(context).showSnackBar(
                                      SnackBar(
                                          content: Text(
                                              l10n.snackbarPasswordChanged),
                                          backgroundColor: cs.tertiary,
                                          behavior: SnackBarBehavior.floating),
                                    );
                                  }
                                } catch (_) {
                                  setState(() {
                                    loading = false;
                                    error = l10n.errorPasswordChangeFailed;
                                  });
                                }
                              },
                        child: Text(l10n.buttonUpdatePassword),
                      ),
                    ),
                    SizedBox(height: AppSpacing.sm.h),
                    SizedBox(
                      width: double.infinity,
                      child: TextButton(
                        onPressed:
                            loading ? null : () => Navigator.of(ctx).pop(),
                        child: Text(l10n.buttonCancel),
                      ),
                    ),
                  ],
                ),
              ],
            ),
          );
        },
      );
    },
  ).then((_) {
    oldPwdCtrl.dispose();
    newPwdCtrl.dispose();
    confirmPwdCtrl.dispose();
  });
}

String _languageLabel(String code) {
  for (final option in appLanguageOptions) {
    if (option['code'] == code) return option['label'] ?? code;
  }
  return code;
}
