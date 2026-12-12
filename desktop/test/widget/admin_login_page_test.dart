import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:desktop/services/admin_session.dart';
import 'package:desktop/views/admin_login_page.dart';
import 'package:desktop/views/app_shell.dart';
import 'package:desktop/widgets/event_widget.dart';

import '../helpers/fake_event_service.dart';
import '../helpers/test_reset.dart';

void main() {
  setUp(() {
    resetAllAppTestState();
  });

  tearDown(() {
    resetAllAppTestState();
  });

  Widget buildTestApp({
    Key? appKey,
    required http.Client httpClient,
    WidgetBuilder? adminTargetBuilder,
  }) {
    return MaterialApp(
      key: appKey,
      initialRoute: '/login',
      onGenerateInitialRoutes: (initialRoute) => [
        MaterialPageRoute(
          settings: RouteSettings(name: initialRoute),
          builder: (_) => AdminLoginPage(httpClient: httpClient),
        ),
      ],
      routes: {
        '/login': (_) => AdminLoginPage(httpClient: httpClient),
        '/admin': adminTargetBuilder ??
            (_) => const Scaffold(body: Text('ADMIN_ROUTE_TARGET')),
        '/': (_) => const Scaffold(body: Text('SPECTATOR_ROUTE_TARGET')),
      },
    );
  }

  group('AdminLoginPage', () {
    testWidgets(
      'shows loading indicator until /config.json resolves, rejects wrong/empty passwords, and authenticates with real custom password',
      (tester) async {
        int configRequests = 0;
        final configCompleter = Completer<http.Response>();
        final client = MockClient((request) {
          expect(request.url.path, '/config.json');
          configRequests++;
          return configCompleter.future;
        });

        await tester.pumpWidget(buildTestApp(httpClient: client));
        await tester.pump();

        // While /config.json is in flight, spinner is shown and password input is hidden
        expect(configRequests, 1);
        expect(find.byType(CircularProgressIndicator), findsOneWidget);
        expect(find.byKey(const Key('admin-password-input')), findsNothing);

        // Resolve /config.json with custom password
        configCompleter.complete(
          http.Response(
            json.encode({'adminPassword': 'custom-launch-key'}),
            200,
          ),
        );
        await tester.pumpAndSettle();

        expect(find.byType(CircularProgressIndicator), findsNothing);
        expect(find.byKey(const Key('admin-password-input')), findsOneWidget);

        // Empty password rejected
        await tester.tap(find.byKey(const Key('admin-login-submit')));
        await tester.pumpAndSettle();
        expect(find.byKey(const Key('admin-login-error')), findsOneWidget);
        expect(find.text('Nieprawidłowe hasło'), findsOneWidget);
        expect(AdminSession.isAuthenticated, isFalse);

        // Default fallback password rejected when custom password was loaded
        await tester.enterText(
          find.byKey(const Key('admin-password-input')),
          'srp-admin',
        );
        await tester.tap(find.byKey(const Key('admin-login-submit')));
        await tester.pumpAndSettle();
        expect(find.byKey(const Key('admin-login-error')), findsOneWidget);
        expect(AdminSession.isAuthenticated, isFalse);

        // Real custom password authenticates and clears route stack
        await tester.enterText(
          find.byKey(const Key('admin-password-input')),
          'custom-launch-key',
        );
        await tester.tap(find.byKey(const Key('admin-login-submit')));
        await tester.pumpAndSettle();

        expect(configRequests, 1);
        expect(AdminSession.isAuthenticated, isTrue);
        expect(find.text('ADMIN_ROUTE_TARGET'), findsOneWidget);
        expect(
          Navigator.of(tester.element(find.text('ADMIN_ROUTE_TARGET')))
              .canPop(),
          isFalse,
        );
      },
    );

    testWidgets(
      'transient HTTP 500 on initial load recovers on _submit() retry when /config.json returns 200 with real password',
      (tester) async {
        int configRequests = 0;
        final client = MockClient((request) async {
          expect(request.url.path, '/config.json');
          configRequests++;
          if (configRequests == 1) {
            return http.Response('Service Unavailable', 500);
          }
          return http.Response(
            json.encode({'adminPassword': 'recovered-secret-pw'}),
            200,
          );
        });

        await tester.pumpWidget(buildTestApp(httpClient: client));
        await tester.pumpAndSettle();

        // Initial load saw 500 -> form unlocked without permanently latching fallback
        expect(configRequests, 1);
        expect(find.byKey(const Key('admin-password-input')), findsOneWidget);

        // Submit fallback 'srp-admin': _submit() retries /config.json (200),
        // loads 'recovered-secret-pw', and rejects 'srp-admin'!
        await tester.enterText(
          find.byKey(const Key('admin-password-input')),
          'srp-admin',
        );
        await tester.tap(find.byKey(const Key('admin-login-submit')));
        await tester.pumpAndSettle();

        expect(configRequests, 2);
        expect(find.byKey(const Key('admin-login-error')), findsOneWidget);
        expect(AdminSession.isAuthenticated, isFalse);

        // Submit recovered password -> succeeds without re-fetching /config.json
        await tester.enterText(
          find.byKey(const Key('admin-password-input')),
          'recovered-secret-pw',
        );
        await tester.tap(find.byKey(const Key('admin-login-submit')));
        await tester.pumpAndSettle();

        expect(configRequests, 2);
        expect(AdminSession.isAuthenticated, isTrue);
        expect(find.text('ADMIN_ROUTE_TARGET'), findsOneWidget);
        expect(
          Navigator.of(tester.element(find.text('ADMIN_ROUTE_TARGET')))
              .canPop(),
          isFalse,
        );
      },
    );

    testWidgets(
      'falls back to srp-admin during persistent HTTP 500 outage',
      (tester) async {
        int configRequests = 0;
        final client = MockClient((request) async {
          configRequests++;
          return http.Response('Backend unreachable', 500);
        });

        await tester.pumpWidget(buildTestApp(httpClient: client));
        await tester.pumpAndSettle();

        expect(configRequests, 1);

        await tester.enterText(
          find.byKey(const Key('admin-password-input')),
          'srp-admin',
        );
        await tester.tap(find.byKey(const Key('admin-login-submit')));
        await tester.pumpAndSettle();

        expect(configRequests, 2);
        expect(AdminSession.isAuthenticated, isTrue);
        expect(find.text('ADMIN_ROUTE_TARGET'), findsOneWidget);
      },
    );

    testWidgets(
      'supports Enter-key submission (TextInputAction.done)',
      (tester) async {
        final client = MockClient((request) async {
          return http.Response(
            json.encode({'adminPassword': 'enter-key-secret'}),
            200,
          );
        });

        await tester.pumpWidget(buildTestApp(httpClient: client));
        await tester.pumpAndSettle();

        await tester.enterText(
          find.byKey(const Key('admin-password-input')),
          'enter-key-secret',
        );
        await tester.testTextInput.receiveAction(TextInputAction.done);
        await tester.pumpAndSettle();

        expect(AdminSession.isAuthenticated, isTrue);
        expect(find.text('ADMIN_ROUTE_TARGET'), findsOneWidget);
        expect(
          Navigator.of(tester.element(find.text('ADMIN_ROUTE_TARGET')))
              .canPop(),
          isFalse,
        );
      },
    );

    testWidgets(
      'toggles password visibility between Icons.visibility and Icons.visibility_off',
      (tester) async {
        final client = MockClient((request) async {
          return http.Response(
            json.encode({'adminPassword': 'toggle-secret'}),
            200,
          );
        });

        await tester.pumpWidget(buildTestApp(httpClient: client));
        await tester.pumpAndSettle();

        final inputFinder = find.byKey(const Key('admin-password-input'));
        final toggleFinder =
            find.byKey(const Key('admin-password-visibility-toggle'));

        // Initially obscured with Icons.visibility
        expect(tester.widget<TextField>(inputFinder).obscureText, isTrue);
        expect(find.byIcon(Icons.visibility), findsOneWidget);
        expect(find.byIcon(Icons.visibility_off), findsNothing);

        // Tap toggle -> visible with Icons.visibility_off
        await tester.tap(toggleFinder);
        await tester.pump();
        expect(tester.widget<TextField>(inputFinder).obscureText, isFalse);
        expect(find.byIcon(Icons.visibility_off), findsOneWidget);
        expect(find.byIcon(Icons.visibility), findsNothing);

        // Tap toggle again -> obscured again
        await tester.tap(toggleFinder);
        await tester.pump();
        expect(tester.widget<TextField>(inputFinder).obscureText, isTrue);
        expect(find.byIcon(Icons.visibility), findsOneWidget);
        expect(find.byIcon(Icons.visibility_off), findsNothing);
      },
    );

    testWidgets(
      'AppBar back button and Wróć do podglądu button navigate to / with !canPop() and without authenticating',
      (tester) async {
        final client = MockClient((request) async {
          return http.Response(
            json.encode({'adminPassword': 'back-test-pw'}),
            200,
          );
        });

        // 1. AppBar back arrow
        await tester.pumpWidget(
          buildTestApp(appKey: const ValueKey('app-back-arrow'), httpClient: client),
        );
        await tester.pumpAndSettle();

        await tester.tap(find.byKey(const Key('admin-appbar-back')));
        await tester.pumpAndSettle();

        expect(AdminSession.isAuthenticated, isFalse);
        expect(find.text('SPECTATOR_ROUTE_TARGET'), findsOneWidget);
        expect(
          Navigator.of(tester.element(find.text('SPECTATOR_ROUTE_TARGET')))
              .canPop(),
          isFalse,
        );

        // 2. Bottom Wróć do podglądu button
        await tester.pumpWidget(
          buildTestApp(appKey: const ValueKey('app-back-button'), httpClient: client),
        );
        await tester.pumpAndSettle();

        await tester.tap(find.byKey(const Key('admin-back-to-spectator')));
        await tester.pumpAndSettle();

        expect(AdminSession.isAuthenticated, isFalse);
        expect(find.text('SPECTATOR_ROUTE_TARGET'), findsOneWidget);
        expect(
          Navigator.of(tester.element(find.text('SPECTATOR_ROUTE_TARGET')))
              .canPop(),
          isFalse,
        );
      },
    );

    testWidgets(
      'already-authenticated AdminSession auto-redirects immediately to Admin AppShell with !canPop()',
      (tester) async {
        tester.view.physicalSize = const Size(1440, 900);
        tester.view.devicePixelRatio = 1.0;
        addTearDown(() {
          tester.view.resetPhysicalSize();
          tester.view.resetDevicePixelRatio();
        });

        EventWidget.serviceFactory = () => FakeEventService();
        AdminSession.authenticate();

        final client = MockClient((request) async {
          if (request.url.path == '/config.json') {
            return http.Response(
              json.encode({'adminPassword': 'auto-redirect-pw'}),
              200,
            );
          }
          if (request.url.path == '/save/status') {
            return http.Response(
              json.encode({'collecting': false, 'task_running': false}),
              200,
            );
          }
          return http.Response('{}', 200);
        });

        await tester.pumpWidget(buildTestApp(
          httpClient: client,
          adminTargetBuilder: (_) => AppShell(
            readOnly: false,
            httpClient: client,
          ),
        ));
        await tester.pumpAndSettle();

        expect(find.byType(AdminLoginPage), findsNothing);
        expect(find.byType(AppShell), findsOneWidget);
        expect(find.text('SRP-APP (Admin)'), findsOneWidget);
        expect(find.byKey(const Key('csv-recording-fab')), findsOneWidget);
        expect(
          Navigator.of(tester.element(find.byType(AppShell))).canPop(),
          isFalse,
        );
      },
    );
  });
}
