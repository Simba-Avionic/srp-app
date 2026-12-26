import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:desktop/data/system_model.dart';
import 'package:desktop/generated/system.g.dart';
import 'package:desktop/main.dart';
import 'package:desktop/services/admin_session.dart';
import 'package:desktop/services/method_service.dart';
import 'package:desktop/views/admin_login_page.dart';
import 'package:desktop/views/app_shell.dart';
import 'package:desktop/widgets/event_widget.dart';
import 'package:desktop/widgets/sidebar_widget.dart';

import 'helpers/fake_event_service.dart';
import 'helpers/test_reset.dart';

void main() {
  final fakeEventServices = <FakeEventService>[];
  final eventCount = serviceDefinitions.fold<int>(
    0,
    (count, service) => count + service.events.length,
  );

  void setDesktopViewport(WidgetTester tester) {
    tester.view.physicalSize = const Size(1440, 900);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });
  }

  setUp(() {
    resetAllAppTestState(adminPassword: 'srp-admin');
    fakeEventServices.clear();

    final mockClient = MockClient((request) async {
      if (request.url.path == '/save/status') {
        return http.Response(
          json.encode({'collecting': false, 'task_running': false}),
          200,
        );
      }
      return http.Response(json.encode({'result': 'OK'}), 200);
    });

    AppShell.defaultHttpClient = mockClient;
    Sidebar.defaultHttpClient = mockClient;
    MethodService.httpClient = mockClient;
    EventWidget.serviceFactory = () {
      final svc = FakeEventService();
      fakeEventServices.add(svc);
      return svc;
    };
  });

  tearDown(() {
    resetAllAppTestState();
  });

  testWidgets(
    'MyApp renders every service card and disposes every EventService socket across / -> /admin -> cancel -> /admin -> login -> logout with zero route-stack leaks',
    (WidgetTester tester) async {
      setDesktopViewport(tester);

      await tester.pumpWidget(const MyApp());
      await tester.pumpAndSettle();

      // 1. Boots in Spectator mode with every service card and one active socket per event
      expect(find.text('SRP-APP (Podgląd)'), findsOneWidget);
      for (final svc in serviceDefinitions) {
        final name = svc.name;
        expect(
          find.byKey(Key('service-card-$name')),
          findsOneWidget,
          reason: 'Expected service card for $name to be rendered',
        );
      }

      expect(fakeEventServices.length, eventCount);
      expect(fakeEventServices.every((s) => s.connected), isTrue);
      expect(fakeEventServices.every((s) => !s.disposed), isTrue);
      expect(
        Navigator.of(tester.element(find.byType(AppShell))).canPop(),
        isFalse,
      );

      final initialSpectatorSockets =
          List<FakeEventService>.from(fakeEventServices);

      // 2. Navigate to /admin -> all Spectator sockets MUST be disposed & route stack cleared
      await tester.tap(find.byKey(const Key('auth-toggle-button')));
      await tester.pumpAndSettle();

      expect(find.byType(AdminLoginPage), findsOneWidget);
      expect(find.byKey(const Key('admin-password-input')), findsOneWidget);
      expect(initialSpectatorSockets.every((s) => s.disposed), isTrue);
      expect(fakeEventServices.where((s) => !s.disposed), isEmpty);
      expect(
        Navigator.of(tester.element(find.byType(AdminLoginPage))).canPop(),
        isFalse,
      );

      // 3. Cancel back to / -> fresh Spectator sockets created, previous ones remain disposed
      await tester.tap(find.byKey(const Key('admin-back-to-spectator')));
      await tester.pumpAndSettle();

      expect(find.text('SRP-APP (Podgląd)'), findsOneWidget);
      expect(fakeEventServices.length, eventCount * 2);
      expect(initialSpectatorSockets.every((s) => s.disposed), isTrue);
      final resumedSpectatorSockets = fakeEventServices.sublist(eventCount);
      expect(resumedSpectatorSockets.length, eventCount);
      expect(resumedSpectatorSockets.every((s) => s.connected), isTrue);
      expect(resumedSpectatorSockets.every((s) => !s.disposed), isTrue);
      expect(fakeEventServices.where((s) => !s.disposed).length, eventCount);
      expect(
        Navigator.of(tester.element(find.byType(AppShell))).canPop(),
        isFalse,
      );

      // 4. Navigate to /admin again -> second batch of Spectator sockets disposed
      await tester.tap(find.byKey(const Key('auth-toggle-button')));
      await tester.pumpAndSettle();

      expect(find.byType(AdminLoginPage), findsOneWidget);
      expect(resumedSpectatorSockets.every((s) => s.disposed), isTrue);
      expect(fakeEventServices.where((s) => !s.disposed), isEmpty);
      expect(
        Navigator.of(tester.element(find.byType(AdminLoginPage))).canPop(),
        isFalse,
      );

      // 5. Authenticate into Admin -> all previous Spectator sockets disposed, one active Admin socket per event
      await tester.enterText(
        find.byKey(const Key('admin-password-input')),
        'srp-admin',
      );
      await tester.tap(find.byKey(const Key('admin-login-submit')));
      await tester.pumpAndSettle();

      expect(AdminSession.isAuthenticated, isTrue);
      expect(find.text('SRP-APP (Admin)'), findsOneWidget);
      expect(find.byKey(const Key('csv-recording-fab')), findsOneWidget);
      for (final service in serviceDefinitions) {
        for (final method in service.methods) {
          final suffixes = method.control == MethodControl.buttons
              ? method.options.map((option) => option.keySuffix)
              : ['send'];
          for (final suffix in suffixes) {
            expect(
              find.byKey(Key('btn-${service.name}-${method.name}-$suffix')),
              findsOneWidget,
            );
          }
        }
      }
      expect(fakeEventServices.length, eventCount * 3);
      expect(
        fakeEventServices.sublist(0, eventCount * 2).every((s) => s.disposed),
        isTrue,
      );
      final adminSockets = fakeEventServices.sublist(eventCount * 2);
      expect(adminSockets.length, eventCount);
      expect(adminSockets.every((s) => s.connected), isTrue);
      expect(adminSockets.every((s) => !s.disposed), isTrue);
      expect(fakeEventServices.where((s) => !s.disposed).length, eventCount);
      expect(
        Navigator.of(tester.element(find.byType(AppShell))).canPop(),
        isFalse,
      );

      // 6. Log out -> all Admin sockets disposed, fresh Spectator sockets active, !canPop()
      await tester.tap(find.byKey(const Key('auth-toggle-button')));
      await tester.pumpAndSettle();

      expect(AdminSession.isAuthenticated, isFalse);
      expect(find.text('SRP-APP (Podgląd)'), findsOneWidget);
      expect(find.byKey(const Key('csv-recording-fab')), findsNothing);
      expect(adminSockets.every((s) => s.disposed), isTrue);
      expect(
        fakeEventServices.sublist(0, eventCount * 3).every((s) => s.disposed),
        isTrue,
      );
      expect(fakeEventServices.length, eventCount * 4);
      final postLogoutSpectatorSockets = fakeEventServices.sublist(eventCount * 3);
      expect(postLogoutSpectatorSockets.length, eventCount);
      expect(postLogoutSpectatorSockets.every((s) => s.connected), isTrue);
      expect(postLogoutSpectatorSockets.every((s) => !s.disposed), isTrue);
      expect(fakeEventServices.where((s) => !s.disposed).length, eventCount);
      expect(
        Navigator.of(tester.element(find.byType(AppShell))).canPop(),
        isFalse,
      );
    },
  );

  testWidgets(
    'MyApp(initialRouteOverride: "/admin") deep-links directly to AdminLoginPage with 0 Spectator sockets booted underneath',
    (WidgetTester tester) async {
      setDesktopViewport(tester);

      await tester.pumpWidget(const MyApp(initialRouteOverride: '/admin'));
      await tester.pumpAndSettle();

      // Single login route mounted; ZERO Spectator AppShell or EventService sockets created
      expect(find.byType(AdminLoginPage), findsOneWidget);
      expect(find.byType(AppShell), findsNothing);
      expect(find.byKey(const Key('admin-password-input')), findsOneWidget);
      expect(fakeEventServices, isEmpty);
      expect(
        Navigator.of(tester.element(find.byType(AdminLoginPage))).canPop(),
        isFalse,
      );

      // Logging in boots one Admin socket per event with a clean single-route stack
      await tester.enterText(
        find.byKey(const Key('admin-password-input')),
        'srp-admin',
      );
      await tester.tap(find.byKey(const Key('admin-login-submit')));
      await tester.pumpAndSettle();

      expect(AdminSession.isAuthenticated, isTrue);
      expect(find.text('SRP-APP (Admin)'), findsOneWidget);
      expect(fakeEventServices.length, eventCount);
      expect(fakeEventServices.every((s) => s.connected), isTrue);
      expect(fakeEventServices.every((s) => !s.disposed), isTrue);
      expect(
        Navigator.of(tester.element(find.byType(AppShell))).canPop(),
        isFalse,
      );
    },
  );
}
