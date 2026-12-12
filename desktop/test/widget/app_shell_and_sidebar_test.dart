import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:desktop/services/admin_session.dart';
import 'package:desktop/views/app_shell.dart';
import 'package:desktop/widgets/csv_data_screen.dart';
import 'package:desktop/widgets/event_widget.dart';
import 'package:desktop/widgets/method_widget.dart';

import '../helpers/fake_event_service.dart';
import '../helpers/test_reset.dart';

void main() {
  setUp(() {
    resetAllAppTestState();
    EventWidget.serviceFactory = () => FakeEventService();
  });

  tearDown(() {
    resetAllAppTestState();
  });

  void setDesktopViewport(WidgetTester tester) {
    tester.view.physicalSize = const Size(1440, 900);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });
  }

  group('AppShell and Sidebar', () {
    testWidgets(
      'spectator mode (readOnly: true) makes ZERO /save/status requests, hides admin controls, and clears route stack on /admin navigation',
      (tester) async {
        setDesktopViewport(tester);

        final requests = <String>[];
        final recordingClient = MockClient((request) async {
          requests.add('${request.method} ${request.url.path}');
          return http.Response('{}', 200);
        });

        bool navigatedToAdmin = false;
        await tester.pumpWidget(MaterialApp(
          onGenerateRoute: (settings) {
            if (settings.name == '/admin') {
              navigatedToAdmin = true;
              return MaterialPageRoute(
                settings: settings,
                builder: (_) => const Scaffold(body: Text('LOGIN_SCREEN')),
              );
            }
            return MaterialPageRoute(
              settings: settings,
              builder: (_) => AppShell(
                readOnly: true,
                httpClient: recordingClient,
              ),
            );
          },
        ));
        await tester.pumpAndSettle();

        expect(requests, isEmpty);
        expect(find.byKey(const Key('app-bar-title')), findsOneWidget);
        expect(find.text('SRP-APP (Podgląd)'), findsOneWidget);
        expect(find.byKey(const Key('csv-recording-fab')), findsNothing);
        expect(find.byType(MethodWidget), findsNothing);
        expect(find.byKey(const Key('sidebar-role')), findsOneWidget);
        expect(find.text('Podgląd'), findsOneWidget);

        final authButton = find.byKey(const Key('auth-toggle-button'));
        expect(authButton, findsOneWidget);
        expect(find.byTooltip('Zaloguj jako Admin'), findsOneWidget);

        await tester.tap(authButton);
        await tester.pumpAndSettle();
        expect(navigatedToAdmin, isTrue);
        expect(find.text('LOGIN_SCREEN'), findsOneWidget);
        expect(
          Navigator.of(tester.element(find.text('LOGIN_SCREEN'))).canPop(),
          isFalse,
        );
      },
    );

    testWidgets(
      'admin mode syncs /save/status, starts/stops recording with confirmation dialog, and clears route stack on logout',
      (tester) async {
        setDesktopViewport(tester);
        AdminSession.authenticate();

        final requests = <String>[];
        final client = MockClient((request) async {
          requests.add('${request.method} ${request.url.path}');
          if (request.url.path == '/save/status') {
            return http.Response(
              json.encode({'collecting': false, 'task_running': false}),
              200,
            );
          }
          if (request.url.path == '/save/start') {
            return http.Response(
              json.encode({'status': 'Started collecting data'}),
              200,
            );
          }
          if (request.url.path == '/save/stop') {
            return http.Response(
              json.encode({'status': 'Stopped collecting data'}),
              200,
            );
          }
          return http.Response('{}', 404);
        });

        await tester.pumpWidget(MaterialApp(
          initialRoute: '/admin',
          onGenerateInitialRoutes: (initialRoute) => [
            MaterialPageRoute(
              settings: RouteSettings(name: initialRoute),
              builder: (_) => AppShell(readOnly: false, httpClient: client),
            ),
          ],
          routes: {
            '/admin': (_) => AppShell(readOnly: false, httpClient: client),
            '/': (_) => const Scaffold(body: Text('LOGGED_OUT_HOME')),
          },
        ));
        await tester.pumpAndSettle();

        expect(find.text('SRP-APP (Admin)'), findsOneWidget);
        expect(find.text('Admin'), findsOneWidget);
        expect(find.byType(MethodWidget), findsWidgets);
        expect(requests, contains('GET /save/status'));
        expect(
          Navigator.of(tester.element(find.byType(AppShell))).canPop(),
          isFalse,
        );

        final fab = find.byKey(const Key('csv-recording-fab'));
        expect(fab, findsOneWidget);
        expect(find.text('Zapisz dane'), findsOneWidget);

        // Tap Start -> POST /save/start
        await tester.tap(fab);
        await tester.pumpAndSettle();
        expect(requests, contains('POST /save/start'));
        expect(find.text('Zatrzymaj zapis'), findsOneWidget);

        // Tap Stop -> opens confirmation dialog -> tap Cancel keeps recording
        await tester.tap(fab);
        await tester.pumpAndSettle();
        expect(find.text('Zatrzymać zapis danych?'), findsOneWidget);
        await tester.tap(find.byKey(const Key('csv-stop-cancel')));
        await tester.pumpAndSettle();

        expect(requests, isNot(contains('POST /save/stop')));
        expect(find.text('Zatrzymaj zapis'), findsOneWidget);

        // Tap Stop again -> tap Confirm -> POST /save/stop
        await tester.tap(fab);
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(const Key('csv-stop-confirm')));
        await tester.pumpAndSettle();

        expect(requests, contains('POST /save/stop'));
        expect(find.text('Zapisz dane'), findsOneWidget);

        // Tap logout button -> clears session AND route stack
        expect(find.byTooltip('Wyloguj z trybu Admin'), findsOneWidget);
        await tester.tap(find.byKey(const Key('auth-toggle-button')));
        await tester.pumpAndSettle();

        expect(AdminSession.isAuthenticated, isFalse);
        expect(find.text('LOGGED_OUT_HOME'), findsOneWidget);
        expect(
          Navigator.of(tester.element(find.text('LOGGED_OUT_HOME'))).canPop(),
          isFalse,
        );
      },
    );

    testWidgets(
      'admin mode initializes FAB from /save/status when collecting: true, when task_running: true, and stays idle when /save/status fails',
      (tester) async {
        setDesktopViewport(tester);

        // Case 1: collecting: true, task_running: true
        final collectingClient = MockClient((request) async {
          if (request.url.path == '/save/status') {
            return http.Response(
              json.encode({'collecting': true, 'task_running': true}),
              200,
            );
          }
          return http.Response('{}', 200);
        });

        await tester.pumpWidget(MaterialApp(
          home: AppShell(
            key: const ValueKey('case-collecting'),
            readOnly: false,
            httpClient: collectingClient,
          ),
        ));
        await tester.pumpAndSettle();
        expect(find.text('Zatrzymaj zapis'), findsOneWidget);

        // Case 2: collecting: false, task_running: true
        final taskRunningClient = MockClient((request) async {
          if (request.url.path == '/save/status') {
            return http.Response(
              json.encode({'collecting': false, 'task_running': true}),
              200,
            );
          }
          return http.Response('{}', 200);
        });

        await tester.pumpWidget(MaterialApp(
          home: AppShell(
            key: const ValueKey('case-task-running'),
            readOnly: false,
            httpClient: taskRunningClient,
          ),
        ));
        await tester.pumpAndSettle();
        expect(find.text('Zatrzymaj zapis'), findsOneWidget);

        // Case 3: /save/status throws network exception -> gracefully remains idle
        final failingClient = MockClient((request) async {
          throw Exception('Backend offline');
        });

        await tester.pumpWidget(MaterialApp(
          home: AppShell(
            key: const ValueKey('case-status-error'),
            readOnly: false,
            httpClient: failingClient,
          ),
        ));
        await tester.pumpAndSettle();
        expect(tester.takeException(), isNull);
        expect(find.text('Zapisz dane'), findsOneWidget);
      },
    );

    testWidgets(
      '_isTogglingSave double-tap guard sends only 1 POST /save/start on rapid taps',
      (tester) async {
        setDesktopViewport(tester);

        int startCalls = 0;
        final startCompleter = Completer<http.Response>();
        final client = MockClient((request) {
          if (request.url.path == '/save/status') {
            return Future.value(
              http.Response(
                json.encode({'collecting': false, 'task_running': false}),
                200,
              ),
            );
          }
          if (request.url.path == '/save/start') {
            startCalls++;
            return startCompleter.future;
          }
          return Future.value(http.Response('{}', 200));
        });

        await tester.pumpWidget(MaterialApp(
          home: AppShell(readOnly: false, httpClient: client),
        ));
        await tester.pumpAndSettle();

        final fab = find.byKey(const Key('csv-recording-fab'));

        // Rapid double-tap while POST /save/start is still in flight
        await tester.tap(fab);
        await tester.pump();
        await tester.tap(fab);
        await tester.pump();

        expect(startCalls, 1);

        startCompleter.complete(
          http.Response(
            json.encode({'status': 'Started collecting data'}),
            200,
          ),
        );
        await tester.pumpAndSettle();

        expect(startCalls, 1);
        expect(find.text('Zatrzymaj zapis'), findsOneWidget);
      },
    );

    testWidgets(
      'POST /save/start HTTP 500 and network error show SnackBar and keep isSaving false; Already collecting data shows info SnackBar and sets isSaving true',
      (tester) async {
        setDesktopViewport(tester);

        int startAttempt = 0;
        final client = MockClient((request) async {
          if (request.url.path == '/save/status') {
            return http.Response(
              json.encode({'collecting': false, 'task_running': false}),
              200,
            );
          }
          if (request.url.path == '/save/start') {
            startAttempt++;
            if (startAttempt == 1) {
              return http.Response('Disk error', 500);
            }
            if (startAttempt == 2) {
              throw Exception('Socket timeout');
            }
            return http.Response(
              json.encode({'status': 'Already collecting data'}),
              200,
            );
          }
          return http.Response('{}', 200);
        });

        await tester.pumpWidget(MaterialApp(
          home: AppShell(readOnly: false, httpClient: client),
        ));
        await tester.pumpAndSettle();

        final fab = find.byKey(const Key('csv-recording-fab'));
        expect(find.text('Zapisz dane'), findsOneWidget);

        // 1. HTTP 500 -> SnackBar error and isSaving stays false
        await tester.tap(fab);
        await tester.pumpAndSettle();
        expect(
          find.textContaining('Błąd uruchamiania zapisu (500): Disk error'),
          findsOneWidget,
        );
        expect(find.text('Zapisz dane'), findsOneWidget);

        ScaffoldMessenger.of(tester.element(fab)).clearSnackBars();
        await tester.pumpAndSettle();

        // 2. Network exception -> SnackBar error and isSaving stays false
        await tester.tap(fab);
        await tester.pumpAndSettle();
        expect(
          find.textContaining('Błąd uruchamiania zapisu:'),
          findsOneWidget,
        );
        expect(find.textContaining('Socket timeout'), findsOneWidget);
        expect(find.text('Zapisz dane'), findsOneWidget);

        ScaffoldMessenger.of(tester.element(fab)).clearSnackBars();
        await tester.pumpAndSettle();

        // 3. Already collecting data -> info SnackBar and isSaving becomes true
        await tester.tap(fab);
        await tester.pumpAndSettle();
        expect(find.text('Zapis już trwa w tle'), findsOneWidget);
        expect(find.text('Zatrzymaj zapis'), findsOneWidget);
      },
    );

    testWidgets(
      'POST /save/stop HTTP 500 and network exception show SnackBar error and keep isSaving true',
      (tester) async {
        setDesktopViewport(tester);

        int stopAttempt = 0;
        final client = MockClient((request) async {
          if (request.url.path == '/save/status') {
            return http.Response(
              json.encode({'collecting': true, 'task_running': true}),
              200,
            );
          }
          if (request.url.path == '/save/stop') {
            stopAttempt++;
            if (stopAttempt == 1) {
              return http.Response('Flush failed', 500);
            }
            throw Exception('Connection reset');
          }
          return http.Response('{}', 200);
        });

        await tester.pumpWidget(MaterialApp(
          home: AppShell(readOnly: false, httpClient: client),
        ));
        await tester.pumpAndSettle();

        final fab = find.byKey(const Key('csv-recording-fab'));
        expect(find.text('Zatrzymaj zapis'), findsOneWidget);

        // 1. Confirm stop -> HTTP 500 -> SnackBar error and isSaving remains true!
        await tester.tap(fab);
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(const Key('csv-stop-confirm')));
        await tester.pumpAndSettle();

        expect(
          find.textContaining('Błąd zatrzymywania zapisu (500): Flush failed'),
          findsOneWidget,
        );
        expect(find.text('Zatrzymaj zapis'), findsOneWidget);

        ScaffoldMessenger.of(tester.element(fab)).clearSnackBars();
        await tester.pumpAndSettle();

        // 2. Confirm stop -> network exception -> SnackBar error and isSaving remains true!
        await tester.tap(fab);
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(const Key('csv-stop-confirm')));
        await tester.pumpAndSettle();

        expect(
          find.textContaining('Błąd zatrzymywania zapisu:'),
          findsOneWidget,
        );
        expect(find.textContaining('Connection reset'), findsOneWidget);
        expect(find.text('Zatrzymaj zapis'), findsOneWidget);
      },
    );

    testWidgets(
      'Sidebar Podgląd CSV fetches GET /save/data and navigates to CsvDataScreen; Pobierz CSV calls download callback',
      (tester) async {
        setDesktopViewport(tester);

        bool fetchedCsvData = false;
        int downloadCalls = 0;

        final client = MockClient((request) async {
          if (request.url.path == '/save/data') {
            fetchedCsvData = true;
            return http.Response(
              json.encode({
                'rows': [
                  ['timestamp', 'pressure'],
                  ['1000', 42.567],
                ],
              }),
              200,
            );
          }
          return http.Response('{}', 200);
        });

        await tester.pumpWidget(MaterialApp(
          home: AppShell(
            readOnly: true,
            httpClient: client,
            onDownloadCsv: () => downloadCalls++,
          ),
        ));
        await tester.pumpAndSettle();

        // Tap Pobierz CSV
        await tester.tap(find.byKey(const Key('btn-download-csv')));
        await tester.pump();
        expect(downloadCalls, 1);

        // Tap Podgląd CSV -> navigates to CsvDataScreen
        await tester.tap(find.byKey(const Key('btn-preview-csv')));
        await tester.pumpAndSettle();

        expect(fetchedCsvData, isTrue);
        expect(find.byType(CsvDataScreen), findsOneWidget);
        expect(find.byKey(const Key('csv-data-table')), findsOneWidget);
        expect(find.text('timestamp'), findsOneWidget);
        expect(find.text('42.57'), findsOneWidget);
      },
    );

    testWidgets(
      'Sidebar handles /save/data HTTP 500 & network error with SnackBar (no CsvDataScreen), guards double-tap with _isLoadingCsv, and catches download errors',
      (tester) async {
        setDesktopViewport(tester);

        int dataCalls = 0;
        final pendingCsvCompleter = Completer<http.Response>();

        final client = MockClient((request) {
          if (request.url.path == '/save/data') {
            dataCalls++;
            if (dataCalls == 1) {
              return Future.value(http.Response('CSV corrupt', 500));
            }
            if (dataCalls == 2) {
              return Future.error(Exception('Network unreachable'));
            }
            return pendingCsvCompleter.future;
          }
          return Future.value(http.Response('{}', 200));
        });

        await tester.pumpWidget(MaterialApp(
          home: AppShell(
            readOnly: true,
            httpClient: client,
            onDownloadCsv: () => throw Exception('Download blocked'),
          ),
        ));
        await tester.pumpAndSettle();

        final previewBtn = find.byKey(const Key('btn-preview-csv'));
        final downloadBtn = find.byKey(const Key('btn-download-csv'));

        // 1. GET /save/data HTTP 500 -> SnackBar error, NO CsvDataScreen pushed
        await tester.tap(previewBtn);
        await tester.pumpAndSettle();
        expect(find.textContaining('Błąd wczytywania CSV:'), findsOneWidget);
        expect(find.textContaining('HTTP 500'), findsOneWidget);
        expect(find.byType(CsvDataScreen), findsNothing);

        ScaffoldMessenger.of(tester.element(previewBtn)).clearSnackBars();
        await tester.pumpAndSettle();

        // 2. GET /save/data network exception -> SnackBar error, NO CsvDataScreen pushed
        await tester.tap(previewBtn);
        await tester.pumpAndSettle();
        expect(find.textContaining('Błąd wczytywania CSV:'), findsOneWidget);
        expect(find.textContaining('Network unreachable'), findsOneWidget);
        expect(find.byType(CsvDataScreen), findsNothing);

        ScaffoldMessenger.of(tester.element(previewBtn)).clearSnackBars();
        await tester.pumpAndSettle();

        // 3. Pobierz CSV callback throws -> SnackBar error
        await tester.tap(downloadBtn);
        await tester.pumpAndSettle();
        expect(find.textContaining('Błąd pobierania:'), findsOneWidget);
        expect(find.textContaining('Download blocked'), findsOneWidget);

        ScaffoldMessenger.of(tester.element(downloadBtn)).clearSnackBars();
        await tester.pumpAndSettle();

        // 4. _isLoadingCsv double-tap guard -> two rapid taps send only 1 GET /save/data
        expect(dataCalls, 2);
        await tester.tap(previewBtn);
        await tester.pump();
        await tester.tap(previewBtn);
        await tester.pump();
        expect(dataCalls, 3);

        pendingCsvCompleter.complete(
          http.Response(
            json.encode({
              'rows': [
                ['col'],
                ['val'],
              ],
            }),
            200,
          ),
        );
        await tester.pumpAndSettle();

        expect(dataCalls, 3);
        expect(find.byType(CsvDataScreen), findsOneWidget);
      },
    );
  });
}
