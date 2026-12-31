import 'package:flutter/material.dart';
import 'package:flutter_screenutil/flutter_screenutil.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:edumesh_android/core/models/flashcard_models.dart';
import 'package:edumesh_android/core/navigation/lumina_transitions.dart';
import 'package:edumesh_android/core/providers/animation_prefs.dart';
import 'package:edumesh_android/features/dashboard/presentation/flashcard_flip_card.dart';
import 'package:edumesh_android/l10n/app_localizations.dart';

FlashcardCard _card({String? front, String? back}) => FlashcardCard(
      id: 'c1',
      deckId: 'd1',
      front: front ?? 'What planet is known as the Red Planet?',
      back: back ?? 'Mars',
      ease: 2.5,
      intervalDays: 0,
      dueAt: 0,
    );

Widget _harness(
  WidgetTester tester,
  AnimationController controller, {
  FlashcardCard? card,
  bool disableAnimations = false,
}) {
  var harnessFlipped = false;
  return ScreenUtilInit(
    designSize: const Size(360, 800),
    minTextAdapt: true,
    splitScreenMode: true,
    child: MaterialApp(
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      supportedLocales: AppLocalizations.supportedLocales,
      locale: const Locale('en'),
      home: MediaQuery(
        data: MediaQueryData(disableAnimations: disableAnimations),
        child: Builder(
          builder: (context) => Scaffold(
            body: FlashcardFlipCard(
              flipController: controller,
              subject: 'Biology 101',
              card: card ?? _card(),
              onFlip: () {
                // Same gate the study page uses: global setting + reduced
                // motion.
                final animate = LuminaTransitions.enabled(context);
                harnessFlipped = !harnessFlipped;
                final target = harnessFlipped ? 1.0 : 0.0;
                if (!animate) {
                  controller.value = target;
                } else {
                  controller.animateTo(target, curve: Curves.easeOut);
                }
              },
            ),
          ),
        ),
      ),
    ),
  );
}

void main() {
  setUp(() {
    SharedPreferences.setMockInitialValues({});
    AnimationPrefs().resetForTest();
  });

  testWidgets('flip reveals the answer side with front content hidden',
      (tester) async {
    final controller = AnimationController(vsync: tester, duration: const Duration(milliseconds: 160));
    await tester.pumpWidget(_harness(tester, controller));

    expect(AnimationPrefs().enabled, false);
    expect(find.text('What planet is known as the Red Planet?'), findsOneWidget);
    expect(find.text('Mars'), findsNothing);

    await tester.tap(find.byType(FlashcardFlipCard));
    await tester.pump(); // single frame: instant when global setting is OFF
    expect(controller.value, 1.0);
    expect(find.text('Mars'), findsOneWidget);
    expect(find.text('Answer'), findsOneWidget);
    expect(find.text('What planet is known as the Red Planet?'), findsNothing);

    // Flip back restores the question side.
    await tester.tap(find.byType(FlashcardFlipCard));
    await tester.pumpAndSettle();
    expect(find.text('What planet is known as the Red Planet?'), findsOneWidget);
    controller.dispose();
  });

  testWidgets('rapid taps never corrupt state or throw', (tester) async {
    final controller = AnimationController(vsync: tester, duration: const Duration(milliseconds: 160));
    await tester.pumpWidget(_harness(tester, controller));

    for (var i = 0; i < 8; i++) {
      await tester.tap(find.byType(FlashcardFlipCard), warnIfMissed: false);
    }
    await tester.pumpAndSettle();

    // Even number of taps returns to the front; controller settled at 0.
    expect(controller.value, 0.0);
    expect(tester.takeException(), isNull);
    controller.dispose();
  });

}
