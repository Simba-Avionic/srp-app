import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:desktop/data/services_config.dart';
import 'package:desktop/widgets/method_widget.dart';

import '../helpers/test_reset.dart';

void main() {
  setUp(() {
    resetAllAppTestState();
  });

  tearDown(() {
    resetAllAppTestState();
  });

  Widget wrap(Widget child) {
    return MaterialApp(
      home: Scaffold(
        body: SizedBox(width: 400, child: child),
      ),
    );
  }

  group('MethodWidget', () {
    testWidgets(
      'ALL 7 rocket valve controls (5 ServoService + 2 SecServoService incl. SetEtanolMainValve) send exact POST URL, headers, and OPEN/CLOSE JSON payloads',
      (tester) async {
        final valveCases = <(String, String, int, String)>[];
        for (final service in serviceDefinitions) {
          final svcName = service['serviceName'] as String;
          final methods = service['methods'] as List?;
          if (methods == null) continue;
          for (final m in methods) {
            final method = m as Map<String, dynamic>;
            final methodName = method['name'] as String;
            if (methodName.contains('Valve')) {
              valveCases.add((
                svcName,
                methodName,
                method['id'] as int,
                method['in_type'] as String,
              ));
            }
          }
        }

        // Must cover ALL 7 valves across ServoService (5) and SecServoService (2)
        expect(valveCases.length, 7);
        expect(
          valveCases.any((v) =>
              v.$1 == 'SecServoService' && v.$2 == 'SetEtanolMainValve'),
          isTrue,
        );

        for (final (serviceName, methodName, methodId, inType) in valveCases) {
          final capturedRequests = <http.Request>[];
          final client = MockClient((request) async {
            capturedRequests.add(request);
            final body = json.decode(request.body) as Map<String, dynamic>;
            return http.Response(
              json.encode({'result': body[methodName.toLowerCase()]}),
              200,
            );
          });

          await tester.pumpWidget(wrap(
            MethodWidget(
              serviceName: serviceName,
              namespace: serviceName.toLowerCase(),
              methodName: methodName,
              methodId: methodId,
              inType: inType,
              httpClient: client,
            ),
          ));

          final resultFinder = find.byKey(Key('result-$serviceName-$methodName'));
          expect(
            find.byKey(Key('method-$serviceName-$methodName')),
            findsOneWidget,
          );
          expect(
            find.bySemanticsLabel('$serviceName $methodName OPEN'),
            findsOneWidget,
          );
          final openSemantics = tester.getSemantics(
            find.byKey(Key('btn-$serviceName-$methodName-open')),
          );
          expect(openSemantics.label, '$serviceName $methodName OPEN');
          expect(openSemantics.flagsCollection.isButton, isTrue);
          expect(
            find.bySemanticsLabel('$serviceName $methodName CLOSE'),
            findsOneWidget,
          );
          final closeSemantics = tester.getSemantics(
            find.byKey(Key('btn-$serviceName-$methodName-close')),
          );
          expect(closeSemantics.label, '$serviceName $methodName CLOSE');
          expect(closeSemantics.flagsCollection.isButton, isTrue);

          // Tap OPEN (1)
          await tester.tap(find.byKey(Key('btn-$serviceName-$methodName-open')));
          await tester.pumpAndSettle();

          expect(capturedRequests.last.method, 'POST');
          expect(
            capturedRequests.last.headers['Content-Type'],
            startsWith('application/json'),
          );
          expect(
            capturedRequests.last.url.path,
            '/${serviceName.toLowerCase()}/${methodName.toLowerCase()}',
          );
          expect(
            json.decode(capturedRequests.last.body),
            {methodName.toLowerCase(): '1'},
          );
          expect(tester.widget<Text>(resultFinder).data, '1');
          expect(
            find.bySemanticsLabel('$serviceName $methodName result: 1'),
            findsOneWidget,
          );

          // Tap CLOSE (0)
          await tester
              .tap(find.byKey(Key('btn-$serviceName-$methodName-close')));
          await tester.pumpAndSettle();

          expect(
            json.decode(capturedRequests.last.body),
            {methodName.toLowerCase(): '0'},
          );
          expect(tester.widget<Text>(resultFinder).data, '0');
        }
      },
    );

    testWidgets(
      'valve method shows Sending... while in-flight, formats float result, and shows Error on HTTP 500',
      (tester) async {
        Completer<http.Response>? pendingResponse;
        bool failNext = false;

        final client = MockClient((request) async {
          if (pendingResponse != null) {
            final resp = await pendingResponse!.future;
            pendingResponse = null;
            return resp;
          }
          if (failNext) {
            return http.Response('Internal Server Error', 500);
          }
          return http.Response(json.encode({'result': 0}), 200);
        });

        await tester.pumpWidget(wrap(
          MethodWidget(
            serviceName: 'ServoService',
            namespace: 'servoservice',
            methodName: 'SetOxidizerMainValve',
            methodId: 1,
            inType: 'uint8',
            httpClient: client,
          ),
        ));

        final resultFinder =
            find.byKey(const Key('result-ServoService-SetOxidizerMainValve'));

        pendingResponse = Completer<http.Response>();
        await tester.tap(find
            .byKey(const Key('btn-ServoService-SetOxidizerMainValve-open')));
        await tester.pump();
        expect(tester.widget<Text>(resultFinder).data, 'Sending...');

        pendingResponse!.complete(
          http.Response(json.encode({'result': 1.234}), 200),
        );
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, '1.23');

        // Error case (HTTP 500)
        failNext = true;
        await tester.tap(find
            .byKey(const Key('btn-ServoService-SetOxidizerMainValve-open')));
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, 'Error');
      },
    );

    testWidgets(
      'SetMode renders DISARM (1), ARM (2), LAUNCH (3), ABORT (64) and sends exact payloads',
      (tester) async {
        final sentPayloads = <Map<String, dynamic>>[];
        final client = MockClient((request) async {
          expect(request.url.path, '/engineservice/setmode');
          final body = json.decode(request.body) as Map<String, dynamic>;
          sentPayloads.add(body);
          return http.Response(json.encode({'result': body['setmode']}), 200);
        });

        await tester.pumpWidget(wrap(
          MethodWidget(
            serviceName: 'EngineService',
            namespace: 'engineservice',
            methodName: 'SetMode',
            methodId: 2,
            inType: 'uint8',
            httpClient: client,
          ),
        ));

        final resultFinder =
            find.byKey(const Key('result-EngineService-SetMode'));

        final expectedButtons = [
          ('disarm', 'DISARM', 'DISARM (1)', '1'),
          ('arm', 'ARM', 'ARM (2)', '2'),
          ('launch', 'LAUNCH', 'LAUNCH (3)', '3'),
          ('abort', 'ABORT', 'ABORT (64)', '64'),
        ];

        for (final (suffix, label, visibleText, expectedValue)
            in expectedButtons) {
          expect(find.text(visibleText), findsOneWidget);
          expect(
            find.bySemanticsLabel('EngineService SetMode $label'),
            findsOneWidget,
          );
          await tester
              .tap(find.byKey(Key('btn-EngineService-SetMode-$suffix')));
          await tester.pumpAndSettle();
          expect(sentPayloads.last, {'setmode': expectedValue});
          expect(tester.widget<Text>(resultFinder).data, expectedValue);
        }
      },
    );

    testWidgets(
      'out-of-order concurrent RPC guard: slow LAUNCH (3) response/error NEVER overwrites newer ABORT (64) result',
      (tester) async {
        final launchCompleter = Completer<http.Response>();
        final abortCompleter = Completer<http.Response>();
        final slowErrorCompleter = Completer<http.Response>();
        final finalAbortCompleter = Completer<http.Response>();
        int callIndex = 0;

        final client = MockClient((request) {
          callIndex++;
          if (callIndex == 1) return launchCompleter.future;
          if (callIndex == 2) return abortCompleter.future;
          if (callIndex == 3) return slowErrorCompleter.future;
          return finalAbortCompleter.future;
        });

        await tester.pumpWidget(wrap(
          MethodWidget(
            serviceName: 'EngineService',
            namespace: 'engineservice',
            methodName: 'SetMode',
            methodId: 2,
            inType: 'uint8',
            httpClient: client,
          ),
        ));

        final resultFinder =
            find.byKey(const Key('result-EngineService-SetMode'));

        // 1. Fire slow LAUNCH (3), then immediately fire ABORT (64)
        await tester.tap(find.byKey(const Key('btn-EngineService-SetMode-launch')));
        await tester.pump();
        await tester.tap(find.byKey(const Key('btn-EngineService-SetMode-abort')));
        await tester.pump();

        // 2. ABORT (64) completes FIRST -> UI shows '64'
        abortCompleter.complete(
          http.Response(json.encode({'result': 64}), 200),
        );
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, '64');

        // 3. Stale LAUNCH (3) completes LATER -> MUST be ignored, UI MUST STAY '64'!
        launchCompleter.complete(
          http.Response(json.encode({'result': 3}), 200),
        );
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, '64');

        // 4. Same test when stale earlier RPC throws a network error AFTER newer ABORT succeeds
        await tester.tap(find.byKey(const Key('btn-EngineService-SetMode-arm')));
        await tester.pump();
        await tester.tap(find.byKey(const Key('btn-EngineService-SetMode-abort')));
        await tester.pump();

        finalAbortCompleter.complete(
          http.Response(json.encode({'result': 64}), 200),
        );
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, '64');

        slowErrorCompleter.completeError(Exception('Delayed timeout'));
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, '64');
      },
    );

    testWidgets(
      'void methods (StartPrime, Start, Stop) omit TextField, render SEND, and send empty JSON {}',
      (tester) async {
        for (final (service, method) in [
          ('PrimerService', 'StartPrime'),
          ('FileLoggerApp', 'Start'),
          ('FileLoggerApp', 'Stop'),
        ]) {
          Map<String, dynamic>? capturedBody;
          String? capturedPath;
          final client = MockClient((request) async {
            capturedPath = request.url.path;
            capturedBody = json.decode(request.body) as Map<String, dynamic>;
            return http.Response(json.encode({'result': 'OK'}), 200);
          });

          await tester.pumpWidget(wrap(
            MethodWidget(
              serviceName: service,
              namespace: service.toLowerCase(),
              methodName: method,
              methodId: 1,
              inType: 'void',
              httpClient: client,
            ),
          ));

          expect(find.byType(TextField), findsNothing);
          expect(find.text('SEND'), findsOneWidget);
          expect(
            find.bySemanticsLabel('$service $method SEND'),
            findsOneWidget,
          );

          await tester.tap(find.byKey(Key('btn-$service-$method-send')));
          await tester.pumpAndSettle();

          expect(
            capturedPath,
            '/${service.toLowerCase()}/${method.toLowerCase()}',
          );
          expect(capturedBody, <String, dynamic>{});
          expect(
            tester
                .widget<Text>(find.byKey(Key('result-$service-$method')))
                .data,
            'OK',
          );
        }
      },
    );

    testWidgets(
      'generic non-void method renders TextField + SEND and sends typed input',
      (tester) async {
        Map<String, dynamic>? capturedBody;
        final client = MockClient((request) async {
          capturedBody = json.decode(request.body) as Map<String, dynamic>;
          return http.Response(json.encode({'result': 42}), 200);
        });

        await tester.pumpWidget(wrap(
          MethodWidget(
            serviceName: 'CustomService',
            namespace: 'customservice',
            methodName: 'SetGain',
            methodId: 10,
            inType: 'uint16',
            httpClient: client,
          ),
        ));

        expect(
          find.byKey(const Key('input-CustomService-SetGain')),
          findsOneWidget,
        );
        expect(
          find.bySemanticsLabel('CustomService SetGain input'),
          findsOneWidget,
        );
        final inputSemantics = tester.getSemantics(
          find.byKey(const Key('input-CustomService-SetGain')),
        );
        expect(inputSemantics.label, 'CustomService SetGain input');
        expect(inputSemantics.flagsCollection.isTextField, isTrue);

        await tester.enterText(
          find.byKey(const Key('input-CustomService-SetGain')),
          '123',
        );
        await tester.tap(find.byKey(const Key('btn-CustomService-SetGain-send')));
        await tester.pumpAndSettle();

        expect(capturedBody, {'setgain': '123'});
        expect(
          tester
              .widget<Text>(
                  find.byKey(const Key('result-CustomService-SetGain')))
              .data,
          '42',
        );
      },
    );

    testWidgets(
      'displays Error on network exception and on invalid 200 JSON, and "-" on missing result key',
      (tester) async {
        int step = 0;
        final client = MockClient((request) async {
          step++;
          if (step == 1) {
            throw Exception('Connection refused');
          }
          if (step == 2) {
            return http.Response('invalid-json{{{', 200);
          }
          return http.Response(json.encode({'other': 'value'}), 200);
        });

        await tester.pumpWidget(wrap(
          MethodWidget(
            serviceName: 'PrimerService',
            namespace: 'primerservice',
            methodName: 'StartPrime',
            methodId: 3,
            inType: 'void',
            httpClient: client,
          ),
        ));

        final resultFinder =
            find.byKey(const Key('result-PrimerService-StartPrime'));

        // 1. Network exception -> 'Error'
        await tester
            .tap(find.byKey(const Key('btn-PrimerService-StartPrime-send')));
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, 'Error');

        // 2. Invalid JSON on 200 -> 'Error'
        await tester
            .tap(find.byKey(const Key('btn-PrimerService-StartPrime-send')));
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, 'Error');

        // 3. Valid 200 JSON missing 'result' key -> '-'
        await tester
            .tap(find.byKey(const Key('btn-PrimerService-StartPrime-send')));
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, '-');
      },
    );

    testWidgets(
        'clean disposal mid-flight on BOTH success AND network-error does not throw setState after dispose',
        (tester) async {
      // Case A: unmount mid-flight, then request succeeds
      final successCompleter = Completer<http.Response>();
      final successClient = MockClient((request) => successCompleter.future);

      await tester.pumpWidget(wrap(
        MethodWidget(
          serviceName: 'PrimerService',
          namespace: 'primerservice',
          methodName: 'StartPrime',
          methodId: 3,
          inType: 'void',
          httpClient: successClient,
        ),
      ));

      await tester
          .tap(find.byKey(const Key('btn-PrimerService-StartPrime-send')));
      await tester.pump();
      expect(
        tester
            .widget<Text>(
                find.byKey(const Key('result-PrimerService-StartPrime')))
            .data,
        'Sending...',
      );

      await tester.pumpWidget(const MaterialApp(home: SizedBox.shrink()));
      successCompleter.complete(
        http.Response(json.encode({'result': 'DONE'}), 200),
      );
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);

      // Case B: unmount mid-flight, then request FAILS with network exception
      final errorCompleter = Completer<http.Response>();
      final errorClient = MockClient((request) => errorCompleter.future);

      await tester.pumpWidget(wrap(
        MethodWidget(
          serviceName: 'PrimerService',
          namespace: 'primerservice',
          methodName: 'StartPrime',
          methodId: 3,
          inType: 'void',
          httpClient: errorClient,
        ),
      ));

      await tester
          .tap(find.byKey(const Key('btn-PrimerService-StartPrime-send')));
      await tester.pump();

      await tester.pumpWidget(const MaterialApp(home: SizedBox.shrink()));
      errorCompleter.completeError(Exception('Network down mid-flight'));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
    });

    testWidgets(
      'ABORT tells the operator whether the command was not sent (503) or sent but not confirmed (504)',
      (tester) async {
        var status = 503;
        final client = MockClient((request) async {
          return http.Response(json.encode({'error': 'x'}), status);
        });

        await tester.pumpWidget(wrap(
          MethodWidget(
            serviceName: 'EngineService',
            namespace: 'engineservice',
            methodName: 'SetMode',
            methodId: 2,
            inType: 'uint8',
            httpClient: client,
          ),
        ));
        final resultFinder = find.byKey(const Key('result-EngineService-SetMode'));
        final abort = find.byKey(const Key('btn-EngineService-SetMode-abort'));
        final shown = <String?>[];

        for (final next in [503, 504, 500]) {
          status = next;
          await tester.tap(abort);
          await tester.pumpAndSettle();
          shown.add(tester.widget<Text>(resultFinder).data);
        }

        expect(shown, ['Not sent (ECU offline)', 'Sent, not confirmed', 'Error']);
      },
    );
  });
}
