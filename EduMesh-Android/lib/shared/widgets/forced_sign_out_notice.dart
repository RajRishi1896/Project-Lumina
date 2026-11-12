import 'package:edumesh_android/l10n/app_localizations.dart';
import 'package:flutter/material.dart';
import 'package:flutter_screenutil/flutter_screenutil.dart';

import '../../core/constants/app_spacing.dart';

/// Inline notice explaining that the hub ended the stored session.
///
/// Shown by the welcome and profile picker screens after a forced sign-out so
/// the student knows why they must sign in again.
class ForcedSignOutNotice extends StatelessWidget {
  const ForcedSignOutNotice({super.key});

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final l10n = AppLocalizations.of(context)!;

    return Semantics(
      liveRegion: true,
      container: true,
      child: Container(
        padding: const EdgeInsets.all(AppSpacing.md),
        decoration: BoxDecoration(
          color: cs.errorContainer,
          borderRadius: BorderRadius.circular(AppSpacing.radiusMd),
        ),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Icon(
              Icons.info_outline_rounded,
              color: cs.onErrorContainer,
              size: 20.sp,
            ),
            SizedBox(width: AppSpacing.sm.w),
            Expanded(
              child: Text(
                l10n.sessionEndedNotice,
                style: tt.bodyMedium?.copyWith(color: cs.onErrorContainer),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
