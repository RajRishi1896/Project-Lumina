import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:edumesh_android/core/navigation/lumina_transitions.dart';
import 'package:edumesh_android/core/providers/animation_prefs.dart';

/// Records every route the navigator pushes so tests can inspect its
/// transition durations.
class RecordingObserver extends NavigatorObserver {
  final List<Route<dynamic>> pushed = [];

  @override
  void didPush(Route<dynamic> route, Route<dynamic>? previousRoute) {
    pushed.add(route);
  }
}

void main() {
  setUp(() {
    SharedPreferences.setMockInitialValues({});
    AnimationPrefs().resetForTest();
  });

  Future<void> enableAnimations() async {
    AnimationPrefs().resetForTest();
    SharedPreferences.setMockInitialValues({AnimationPrefs.prefKey: true});
    await AnimationPrefs().load();
  }

  testWidgets('reduced motion overrides an ON setting', (tester) async {
    await enableAnimations();

    late bool gate;
    await tester.pumpWidget(
      MediaQuery(
        data: const MediaQueryData(disableAnimations: true),
        child: Builder(
          builder: (context) {
            gate = LuminaTransitions.enabled(context);
            return const SizedBox();
          },
        ),
      ),
    );
    expect(gate, false);
  });

  testWidgets('forward + back navigation respect the setting', (tester) async {
    final observer = RecordingObserver();

    Future<void> pumpHome() async {
      await tester.pumpWidget(MaterialApp(
        navigatorObservers: [observer],
        home: Builder(
          builder: (context) => TextButton(
            onPressed: () => Navigator.of(context).push(luminaRoute<void>(
                builder: (_) => const Scaffold(body: Text('target')))),
            child: const Text('go'),
          ),
        ),
      ));
    }

    // OFF: instant both ways.
    await pumpHome();
    await tester.tap(find.text('go'));
    await tester.pump();
    expect(
        (observer.pushed.last as PageRoute).transitionDuration, Duration.zero);
    expect((observer.pushed.last as PageRoute).reverseTransitionDuration,
        Duration.zero);
    expect(find.text('target'), findsOneWidget);
    Navigator.of(tester.element(find.text('target'))).pop();
    await tester.pumpAndSettle();

    // ON: ~100 ms slide+fade forward and reverse.
    await enableAnimations();
    await pumpHome();
    await tester.pumpAndSettle();
    await tester.tap(find.text('go'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect((observer.pushed.last as PageRoute).transitionDuration,
        LuminaTransitions.duration);
    expect((observer.pushed.last as PageRoute).reverseTransitionDuration,
        LuminaTransitions.duration);
    expect(find.text('target'), findsOneWidget);
  });

}
