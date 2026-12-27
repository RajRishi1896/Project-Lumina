import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_screenutil/flutter_screenutil.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:edumesh_android/core/models/resource_model.dart';
import 'package:edumesh_android/core/network/api_client.dart';
import 'package:edumesh_android/l10n/app_localizations.dart';
import 'package:edumesh_android/shared/widgets/resource_thumbnail.dart';

/// 1x1 transparent PNG: enough for Image.memory to decode in a widget test.
final Uint8List _png = base64Decode(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
);

class _CountingThumbnailAdapter implements HttpClientAdapter {
  _CountingThumbnailAdapter({this.gate});

  final Completer<void>? gate;
  int fetches = 0;

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    fetches++;
    if (gate != null && !gate!.isCompleted) await gate!.future;
    return ResponseBody.fromBytes(
      _png,
      200,
      headers: {
        Headers.contentTypeHeader: ['image/png'],
      },
    );
  }

  @override
  void close({bool force = false}) {}
}

Widget _wrap(Widget child) {
  return ScreenUtilInit(
    designSize: const Size(360, 800),
    builder: (_, __) => MaterialApp(
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      supportedLocales: AppLocalizations.supportedLocales,
      home: Scaffold(body: Center(child: child)),
    ),
  );
}

void main() {
  late HttpClientAdapter originalAdapter;

  setUp(() {
    originalAdapter = ApiClient.dio.httpClientAdapter;
    SharedPreferences.setMockInitialValues({});
    FlutterSecureStorage.setMockInitialValues({});
    ApiClient.resetResolutionForTesting('http://unit-hub.invalid');
  });

  tearDown(() {
    ApiClient.dio.httpClientAdapter = originalAdapter;
  });

  testWidgets('pending thumbnail shows a static fallback, not a spinner',
      (tester) async {
    final adapter = _CountingThumbnailAdapter(gate: Completer<void>());
    ApiClient.dio.httpClientAdapter = adapter;

    await tester.pumpWidget(_wrap(ResourceThumbnail.forCard(
      id: 'video-pending',
      title: 'Lesson video',
      type: ResourceType.videos,
    )));
    await tester.pump(const Duration(milliseconds: 50));

    // A feed with many cards must not run one animation ticker per thumbnail.
    expect(find.byType(CircularProgressIndicator), findsNothing);
    expect(find.byType(ResourceThumbnail), findsOneWidget);
    expect(adapter.fetches, 1);
    // Drain the request timeout timer started by _ThumbnailCache._fetch.
    await tester.pump(const Duration(seconds: 9));
  });

  testWidgets('thumbnail is cached across remounts', (tester) async {
    final adapter = _CountingThumbnailAdapter();
    ApiClient.dio.httpClientAdapter = adapter;

    final tile = ResourceThumbnail.forCard(
      id: 'video-1',
      title: 'Lesson video',
      type: ResourceType.videos,
    );

    await tester.pumpWidget(_wrap(tile));
    await tester.pump(const Duration(milliseconds: 100));
    await tester.pump();
    await tester.pump();
    expect(find.byType(Image), findsOneWidget);
    expect(adapter.fetches, 1);

    // Simulate scrolling the card off-screen and back. The cached bytes must
    // be reused without another HTTP request.
    await tester.pumpWidget(_wrap(const SizedBox.shrink()));
    await tester.pump();
    await tester.pumpWidget(_wrap(tile));
    await tester.pumpAndSettle();

    expect(adapter.fetches, 1);
    expect(find.byType(Image), findsOneWidget);
  });

  testWidgets('same in-flight thumbnail is shared by concurrent cards',
      (tester) async {
    final adapter = _CountingThumbnailAdapter(gate: Completer<void>());
    ApiClient.dio.httpClientAdapter = adapter;

    await tester.pumpWidget(_wrap(Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        ResourceThumbnail.forCard(
          id: 'video-2',
          title: 'Lesson video',
          type: ResourceType.videos,
        ),
        ResourceThumbnail.forCard(
          id: 'video-2',
          title: 'Lesson video',
          type: ResourceType.videos,
        ),
      ],
    )));
    await tester.pump(const Duration(milliseconds: 50));

    expect(find.byType(ResourceThumbnail), findsNWidgets(2));
    expect(adapter.fetches, 1);
    await tester.pump(const Duration(seconds: 9));
  });
}
