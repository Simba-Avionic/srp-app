import 'dart:async';
import 'dart:convert';
import 'package:flutter/gestures.dart' show kDoubleTapTimeout;
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:desktop/data/system_model.dart';
import 'package:desktop/widgets/method_widget.dart';

import '../helpers/model_fixtures.dart';
import '../helpers/test_reset.dart';

const _service = 'TankService';
const _slug = 'tankservice';
const _modeOptions = [
  OptionDef(label: 'DISARM', value: 1, confirm: false),
  OptionDef(label: 'ABORT', value: 64, confirm: false),
];
// Shorter than kDoubleTapTimeout, as a hurried double tap is.
const _withinDoubleTap = Duration(milliseconds: 80);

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

  /// The confirm dialog ignores taps for a double tap's time after it opens.
  Future<void> waitForConfirmButtons(WidgetTester tester) => tester.pump(kDoubleTapTimeout);

  Widget methodWidget(MethodDef method, http.Client client) {
    return wrap(MethodWidget(
      serviceName: _service,
      serviceSlug: _slug,
      method: method,
      httpClient: client,
    ));
  }

  /// Records request bodies and echoes the sent value back as the result.
  MockClient echoClient(List<http.Request> requests) {
    return MockClient((request) async {
      requests.add(request);
      final body = json.decode(request.body) as Map<String, dynamic>;
      return http.Response(
        json.encode({'result': body.isEmpty ? 'OK' : body.values.single}),
        200,
      );
    });
  }

  group('MethodWidget', () {
    testWidgets(
      'buttons control renders one button per option and sends its value as a string',
      (tester) async {
        final requests = <http.Request>[];
        final method = makeButtonsMethod(
          name: 'SetLevel',
          options: const [
            OptionDef(label: 'LOW', value: 1, confirm: false),
            OptionDef(label: 'FULL OPEN', value: 64, confirm: false),
          ],
        );

        await tester.pumpWidget(methodWidget(method, echoClient(requests)));

        expect(find.byKey(const Key('method-TankService-SetLevel')), findsOneWidget);
        expect(find.byType(TextField), findsNothing);
        expect(find.text('SEND'), findsNothing);
        expect(find.text('LOW (1)'), findsOneWidget);
        expect(find.text('FULL OPEN (64)'), findsOneWidget);

        final semantics = tester.getSemantics(
          find.byKey(const Key('btn-TankService-SetLevel-full-open')),
        );
        expect(semantics.label, 'TankService SetLevel FULL OPEN');
        expect(semantics.flagsCollection.isButton, isTrue);

        await tester.tap(find.byKey(const Key('btn-TankService-SetLevel-full-open')));
        await tester.pumpAndSettle();

        expect(requests.single.method, 'POST');
        expect(requests.single.headers['Content-Type'], startsWith('application/json'));
        expect(requests.single.url.path, '/tankservice/setlevel');
        expect(json.decode(requests.single.body), {'setlevel': '64'});
        expect(
          find.bySemanticsLabel('TankService SetLevel result: 64'),
          findsOneWidget,
        );

        await tester.tap(find.byKey(const Key('btn-TankService-SetLevel-low')));
        await tester.pumpAndSettle();
        expect(json.decode(requests.last.body), {'setlevel': '1'});
      },
    );

    testWidgets(
      'a confirm option asks first: the dialog names service, method and value, cancel sends nothing',
      (tester) async {
        final requests = <http.Request>[];
        final method = makeButtonsMethod(
          name: 'SetMode',
          options: const [
            OptionDef(label: 'SAFE', value: 1, confirm: false),
            OptionDef(label: 'GO', value: 3, confirm: true),
          ],
        );

        await tester.pumpWidget(methodWidget(method, echoClient(requests)));

        await tester.tap(find.byKey(const Key('btn-TankService-SetMode-go')));
        await tester.pumpAndSettle();

        expect(find.byType(AlertDialog), findsOneWidget);
        expect(find.text('Send GO (3) to TankService SetMode?'), findsOneWidget);

        await waitForConfirmButtons(tester);
        await tester.tap(find.byKey(const Key('confirm-cancel-TankService-SetMode')));
        await tester.pumpAndSettle();

        expect(find.byType(AlertDialog), findsNothing);
        expect(requests, isEmpty);
        expect(
          tester.widget<Text>(find.byKey(const Key('result-TankService-SetMode'))).data,
          '',
        );

        await tester.tap(find.byKey(const Key('btn-TankService-SetMode-go')));
        await tester.pumpAndSettle();
        await waitForConfirmButtons(tester);
        await tester.tap(find.byKey(const Key('confirm-send-TankService-SetMode')));
        await tester.pumpAndSettle();

        expect(requests.length, 1);
        expect(json.decode(requests.single.body), {'setmode': '3'});

        // An option without confirm sends straight away.
        await tester.tap(find.byKey(const Key('btn-TankService-SetMode-safe')));
        await tester.pumpAndSettle();
        expect(find.byType(AlertDialog), findsNothing);
        expect(json.decode(requests.last.body), {'setmode': '1'});
      },
    );

    testWidgets(
      'send control with void input has no input box and posts an empty body',
      (tester) async {
        final requests = <http.Request>[];

        await tester.pumpWidget(
          methodWidget(makeVoidMethod(name: 'Reset'), echoClient(requests)),
        );

        expect(find.byType(TextField), findsNothing);
        expect(find.text('SEND'), findsOneWidget);
        expect(find.bySemanticsLabel('TankService Reset SEND'), findsOneWidget);

        await tester.tap(find.byKey(const Key('btn-TankService-Reset-send')));
        await tester.pumpAndSettle();

        expect(requests.single.url.path, '/tankservice/reset');
        expect(json.decode(requests.single.body), <String, dynamic>{});
        expect(
          tester.widget<Text>(find.byKey(const Key('result-TankService-Reset'))).data,
          'OK',
        );
      },
    );

    testWidgets(
      'send control with confirm asks first and cancel sends nothing',
      (tester) async {
        final requests = <http.Request>[];

        await tester.pumpWidget(methodWidget(
          makeVoidMethod(name: 'Prime', confirm: true),
          echoClient(requests),
        ));

        await tester.tap(find.byKey(const Key('btn-TankService-Prime-send')));
        await tester.pumpAndSettle();
        expect(find.text('Send TankService Prime?'), findsOneWidget);

        await waitForConfirmButtons(tester);
        await tester.tap(find.byKey(const Key('confirm-cancel-TankService-Prime')));
        await tester.pumpAndSettle();
        expect(requests, isEmpty);

        await tester.tap(find.byKey(const Key('btn-TankService-Prime-send')));
        await tester.pumpAndSettle();
        await waitForConfirmButtons(tester);
        await tester.tap(find.byKey(const Key('confirm-send-TankService-Prime')));
        await tester.pumpAndSettle();
        expect(json.decode(requests.single.body), <String, dynamic>{});
      },
    );

    testWidgets(
      'text control renders an input hinted with the input type and sends the typed text',
      (tester) async {
        final requests = <http.Request>[];

        await tester.pumpWidget(methodWidget(
          makeMethod(name: 'SetGain', inType: 'uint16'),
          echoClient(requests),
        ));

        final input = find.byKey(const Key('input-TankService-SetGain'));
        final inputSemantics = tester.getSemantics(input);
        expect(inputSemantics.label, 'TankService SetGain input');
        expect(inputSemantics.flagsCollection.isTextField, isTrue);
        expect(find.text('uint16'), findsOneWidget);

        await tester.enterText(input, '123');
        await tester.tap(find.byKey(const Key('btn-TankService-SetGain-send')));
        await tester.pumpAndSettle();

        expect(json.decode(requests.single.body), {'setgain': '123'});
        expect(
          tester.widget<Text>(find.byKey(const Key('result-TankService-SetGain'))).data,
          '123',
        );
      },
    );

    testWidgets(
      'text control with confirm shows the typed value and cancel sends nothing',
      (tester) async {
        final requests = <http.Request>[];

        await tester.pumpWidget(methodWidget(
          makeMethod(name: 'SetMode', confirm: true),
          echoClient(requests),
        ));

        await tester.enterText(find.byKey(const Key('input-TankService-SetMode')), '7');
        await tester.tap(find.byKey(const Key('btn-TankService-SetMode-send')));
        await tester.pumpAndSettle();
        expect(find.text('Send 7 to TankService SetMode?'), findsOneWidget);

        await waitForConfirmButtons(tester);
        await tester.tap(find.byKey(const Key('confirm-cancel-TankService-SetMode')));
        await tester.pumpAndSettle();

        expect(requests, isEmpty);
      },
    );

    testWidgets(
      'shows Sending... while in flight, formats a float result, and shows Error on HTTP 500',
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

        await tester.pumpWidget(methodWidget(makeButtonsMethod(), client));

        final resultFinder = find.byKey(const Key('result-TankService-SetLevel'));
        final low = find.byKey(const Key('btn-TankService-SetLevel-low'));

        pendingResponse = Completer<http.Response>();
        await tester.tap(low);
        await tester.pump();
        expect(tester.widget<Text>(resultFinder).data, 'Sending...');

        pendingResponse!.complete(
          http.Response(json.encode({'result': 1.234}), 200),
        );
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, '1.23');

        failNext = true;
        await tester.tap(low);
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, 'Error');
      },
    );

    testWidgets(
      'a slow earlier response or error never overwrites a newer result',
      (tester) async {
        final firstCompleter = Completer<http.Response>();
        final secondCompleter = Completer<http.Response>();
        final slowErrorCompleter = Completer<http.Response>();
        final lastCompleter = Completer<http.Response>();
        int callIndex = 0;

        final client = MockClient((request) {
          callIndex++;
          if (callIndex == 1) return firstCompleter.future;
          if (callIndex == 2) return secondCompleter.future;
          if (callIndex == 3) return slowErrorCompleter.future;
          return lastCompleter.future;
        });

        await tester.pumpWidget(methodWidget(makeButtonsMethod(), client));

        final resultFinder = find.byKey(const Key('result-TankService-SetLevel'));
        final low = find.byKey(const Key('btn-TankService-SetLevel-low'));
        final high = find.byKey(const Key('btn-TankService-SetLevel-high'));

        await tester.tap(low);
        await tester.pump();
        await tester.tap(high);
        await tester.pump();

        secondCompleter.complete(http.Response(json.encode({'result': 2}), 200));
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, '2');

        firstCompleter.complete(http.Response(json.encode({'result': 1}), 200));
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, '2');

        await tester.tap(low);
        await tester.pump();
        await tester.tap(high);
        await tester.pump();

        lastCompleter.complete(http.Response(json.encode({'result': 2}), 200));
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, '2');

        slowErrorCompleter.completeError(Exception('Delayed timeout'));
        await tester.pumpAndSettle();
        expect(tester.widget<Text>(resultFinder).data, '2');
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

        await tester.pumpWidget(methodWidget(makeVoidMethod(), client));

        final resultFinder = find.byKey(const Key('result-TankService-Reset'));
        final send = find.byKey(const Key('btn-TankService-Reset-send'));
        final shown = <String?>[];

        for (var i = 0; i < 3; i++) {
          await tester.tap(send);
          await tester.pumpAndSettle();
          shown.add(tester.widget<Text>(resultFinder).data);
        }

        expect(shown, ['Error', 'Error', '-']);
      },
    );

    testWidgets(
        'unmounting mid-flight on success and on network error does not call setState after dispose',
        (tester) async {
      final successCompleter = Completer<http.Response>();
      await tester.pumpWidget(methodWidget(
        makeVoidMethod(),
        MockClient((request) => successCompleter.future),
      ));

      await tester.tap(find.byKey(const Key('btn-TankService-Reset-send')));
      await tester.pump();
      expect(
        tester.widget<Text>(find.byKey(const Key('result-TankService-Reset'))).data,
        'Sending...',
      );

      await tester.pumpWidget(const MaterialApp(home: SizedBox.shrink()));
      successCompleter.complete(http.Response(json.encode({'result': 'DONE'}), 200));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);

      final errorCompleter = Completer<http.Response>();
      await tester.pumpWidget(methodWidget(
        makeVoidMethod(),
        MockClient((request) => errorCompleter.future),
      ));

      await tester.tap(find.byKey(const Key('btn-TankService-Reset-send')));
      await tester.pump();

      await tester.pumpWidget(const MaterialApp(home: SizedBox.shrink()));
      errorCompleter.completeError(Exception('Network down mid-flight'));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
    });

    testWidgets(
      'should tell the operator what happened to the command when the backend answers an error status',
      (tester) async {
        // given
        final responses = [
          http.Response(json.encode({'error': 'x'}), 503),
          http.Response(json.encode({'error': 'x'}), 504),
          http.Response(json.encode({'error': 'x', 'sent': true, 'payload': '02'}), 502),
          http.Response(json.encode({'error': 'ECU answered with an error message', 'return_code': 'E_NOT_OK'}), 502),
          http.Response(json.encode({'error': 'setlevel: 7 is not one of the options [1, 2]'}), 422),
          http.Response(json.encode({'error': 'Error in method call', 'code': 'E_NOT_READY'}), 400),
          http.Response(json.encode({'error': 'Unexpected failure'}), 500),
          http.Response('Internal Server Error', 500),
        ];
        var call = 0;
        final client = MockClient((request) async => responses[call++]);
        await tester.pumpWidget(methodWidget(makeButtonsMethod(), client));
        final resultFinder = find.byKey(const Key('result-TankService-SetLevel'));
        final button = find.byKey(const Key('btn-TankService-SetLevel-high'));
        const expected = [
          'Not sent (ECU offline)',
          'Sent, not confirmed',
          'Sent, reply unreadable',
          'ECU error: E_NOT_OK',
          'Rejected: setlevel: 7 is not one of the options [1, 2]',
          'Rejected: Error in method call (E_NOT_READY)',
          'Error: Unexpected failure',
          'Error',
        ];

        // when
        final shown = <String?>[];
        for (var i = 0; i < responses.length; i++) {
          await tester.tap(button);
          await tester.pumpAndSettle();
          shown.add(tester.widget<Text>(resultFinder).data);
        }

        // then
        expect(shown, expected);
      },
    );

    testWidgets('should show Rejected (false) in red when the ECU answers false', (tester) async {
      // given
      final client = MockClient((request) async => http.Response(json.encode({'result': false}), 200));
      await tester.pumpWidget(methodWidget(makeVoidMethod(), client));
      final expected = ('Rejected (false)', Colors.red.shade700);

      // when
      await tester.tap(find.byKey(const Key('btn-TankService-Reset-send')));
      await tester.pumpAndSettle();

      // then
      final result = tester.widget<Text>(find.byKey(const Key('result-TankService-Reset')));
      expect((result.data, result.style?.color), expected);
    });

    testWidgets('should show Done when a method without a reply value is confirmed', (tester) async {
      // given
      final client = MockClient((request) async => http.Response(json.encode({'result': null}), 200));
      final method = makeMethod(name: 'Reset', inType: 'void', outType: 'void', control: MethodControl.send);
      await tester.pumpWidget(methodWidget(method, client));
      const expected = 'Done';

      // when
      await tester.tap(find.byKey(const Key('btn-TankService-Reset-send')));
      await tester.pumpAndSettle();

      // then
      expect(tester.widget<Text>(find.byKey(const Key('result-TankService-Reset'))).data, expected);
    });

    testWidgets('should name an empty value in the confirm dialog when the text input is blank', (tester) async {
      // given
      final requests = <http.Request>[];
      await tester.pumpWidget(methodWidget(makeMethod(name: 'SetMode', confirm: true), echoClient(requests)));
      await tester.enterText(find.byType(TextField), '  ');
      const expected = 'Send an empty value to TankService SetMode?';

      // when
      await tester.tap(find.byKey(const Key('btn-TankService-SetMode-send')));
      await tester.pumpAndSettle();

      // then
      expect(find.text(expected), findsOneWidget);
    });

    testWidgets(
      'should show that the SOME/IP client failed to start when 503 reports client_not_started',
      (tester) async {
        // given
        final client = MockClient((request) async => http.Response(
              json.encode({
                'error': 'EngineService: SOME/IP client did not start',
                'sent': false,
                'reason': 'client_not_started',
              }),
              503,
            ));
        await tester.pumpWidget(methodWidget(makeVoidMethod(), client));
        const expected = 'Not sent (SOME/IP client failed to start)';

        // when
        await tester.tap(find.byKey(const Key('btn-TankService-Reset-send')));
        await tester.pumpAndSettle();

        // then
        expect(find.text(expected), findsOneWidget);
      },
    );

    testWidgets(
      'should send the typed value when text confirm dialog SEND is tapped',
      (tester) async {
        // given
        final requests = <http.Request>[];
        await tester.pumpWidget(methodWidget(
          makeMethod(name: 'SetMode', confirm: true),
          echoClient(requests),
        ));
        await tester.enterText(find.byKey(const Key('input-TankService-SetMode')), '7');
        final expected = {'setmode': '7'};

        // when
        await tester.tap(find.byKey(const Key('btn-TankService-SetMode-send')));
        await tester.pumpAndSettle();
        await waitForConfirmButtons(tester);
        await tester.tap(find.byKey(const Key('confirm-send-TankService-SetMode')));
        await tester.pumpAndSettle();

        // then
        expect(json.decode(requests.single.body), expected);
      },
    );

    testWidgets(
      'should keep the confirm dialog open without sending when the option is tapped twice quickly',
      (tester) async {
        // given
        final requests = <http.Request>[];
        await tester.pumpWidget(methodWidget(
          makeButtonsMethod(
            name: 'Deploy',
            options: const [OptionDef(label: 'OPEN', value: 1, confirm: true)],
          ),
          echoClient(requests),
        ));
        final button = tester.getCenter(find.byKey(const Key('btn-TankService-Deploy-open')));
        const expected = (1, 0);

        // when
        await tester.tapAt(button);
        await tester.pump(_withinDoubleTap);
        await tester.tapAt(button);
        await tester.pumpAndSettle();

        // then
        expect((find.byType(AlertDialog).evaluate().length, requests.length), expected);
      },
    );

    testWidgets(
      'should neither send nor close the confirm dialog when SEND is tapped right after it opens',
      (tester) async {
        // given
        final requests = <http.Request>[];
        await tester.pumpWidget(methodWidget(
          makeButtonsMethod(
            name: 'Deploy',
            options: const [OptionDef(label: 'OPEN', value: 1, confirm: true)],
          ),
          echoClient(requests),
        ));
        const expected = (1, 0);

        // when
        await tester.tap(find.byKey(const Key('btn-TankService-Deploy-open')));
        await tester.pump(_withinDoubleTap);
        await tester.tapAt(tester.getCenter(find.byKey(const Key('confirm-send-TankService-Deploy'))));
        await tester.pumpAndSettle();

        // then
        expect((find.byType(AlertDialog).evaluate().length, requests.length), expected);
      },
    );

    testWidgets('should send once when an option is tapped twice quickly', (tester) async {
      // given
      final requests = <http.Request>[];
      await tester.pumpWidget(methodWidget(makeButtonsMethod(name: 'SetMode', options: _modeOptions), echoClient(requests)));
      final abort = find.byKey(const Key('btn-TankService-SetMode-abort'));
      final expected = [
        {'setmode': '64'},
      ];

      // when
      await tester.tap(abort);
      await tester.pump(_withinDoubleTap);
      await tester.tap(abort);
      await tester.pumpAndSettle();

      // then
      expect(requests.map((request) => json.decode(request.body)).toList(), expected);
    });

    testWidgets('should send another option at once when it is tapped right after the first', (tester) async {
      // given
      final requests = <http.Request>[];
      await tester.pumpWidget(methodWidget(makeButtonsMethod(name: 'SetMode', options: _modeOptions), echoClient(requests)));
      final expected = [
        {'setmode': '1'},
        {'setmode': '64'},
      ];

      // when
      await tester.tap(find.byKey(const Key('btn-TankService-SetMode-disarm')));
      await tester.pump(_withinDoubleTap);
      await tester.tap(find.byKey(const Key('btn-TankService-SetMode-abort')));
      await tester.pumpAndSettle();

      // then
      expect(requests.map((request) => json.decode(request.body)).toList(), expected);
    });

    testWidgets('should send the same option again when it is tapped after a double tap time', (tester) async {
      // given
      final requests = <http.Request>[];
      await tester.pumpWidget(methodWidget(makeButtonsMethod(name: 'SetMode', options: _modeOptions), echoClient(requests)));
      final abort = find.byKey(const Key('btn-TankService-SetMode-abort'));
      final expected = [
        {'setmode': '64'},
        {'setmode': '64'},
      ];

      // when
      await tester.tap(abort);
      await tester.pump(kDoubleTapTimeout);
      await tester.tap(abort);
      await tester.pumpAndSettle();

      // then
      expect(requests.map((request) => json.decode(request.body)).toList(), expected);
    });

    testWidgets('should send one JSON object with every member as text when the form is filled', (tester) async {
      // given
      final requests = <http.Request>[];
      await tester.pumpWidget(methodWidget(makeFormMethod(), echoClient(requests)));
      await tester.enterText(find.byKey(const Key('input-TankService-SetConfig-key')), '7');
      await tester.enterText(find.byKey(const Key('input-TankService-SetConfig-value')), '1, 2');
      final expected = {
        'setconfig': {
          'key': '7',
          'value': ['1', '2', '0', '0'],
        },
      };

      // when
      await tester.tap(find.byKey(const Key('btn-TankService-SetConfig-send')));
      await tester.pumpAndSettle();

      // then
      expect(json.decode(requests.single.body), expected);
    });

    testWidgets('should show the error at each bad field and send nothing when the form does not validate', (tester) async {
      // given
      final requests = <http.Request>[];
      await tester.pumpWidget(methodWidget(makeFormMethod(), echoClient(requests)));
      await tester.enterText(find.byKey(const Key('input-TankService-SetConfig-key')), '70000');
      await tester.enterText(find.byKey(const Key('input-TankService-SetConfig-value')), '1, 256');
      const expected = (true, true, 0);

      // when
      await tester.tap(find.byKey(const Key('btn-TankService-SetConfig-send')));
      await tester.pumpAndSettle();

      // then
      expect(
        (
          find.text('key: not a uint16 (0 to 65535)').evaluate().isNotEmpty,
          find.text('value[1]: not a uint8 (0 to 255)').evaluate().isNotEmpty,
          requests.length,
        ),
        expected,
      );
    });

    testWidgets('should name the struct value in the confirm dialog and send nothing on cancel when the form method asks first', (tester) async {
      // given
      final requests = <http.Request>[];
      await tester.pumpWidget(methodWidget(
        makeFormMethod(
          name: 'StartRefueling',
          confirm: true,
          fields: const [
            FieldDef(name: 'tank_id', type: 'uint8', length: null),
            FieldDef(name: 'target_value', type: 'uint16', length: null),
          ],
        ),
        echoClient(requests),
      ));
      await tester.enterText(find.byKey(const Key('input-TankService-StartRefueling-tank_id')), '1');
      await tester.enterText(find.byKey(const Key('input-TankService-StartRefueling-target_value')), '500');
      const expected = (true, 0);

      // when
      await tester.tap(find.byKey(const Key('btn-TankService-StartRefueling-send')));
      await tester.pumpAndSettle();
      final named = find.text('Send {tank_id: 1, target_value: 500} to TankService StartRefueling?').evaluate().isNotEmpty;
      await waitForConfirmButtons(tester);
      await tester.tap(find.byKey(const Key('confirm-cancel-TankService-StartRefueling')));
      await tester.pumpAndSettle();

      // then
      expect((named, requests.length), expected);
    });

    testWidgets('should send the struct once on confirm when the form method asks first', (tester) async {
      // given
      final requests = <http.Request>[];
      await tester.pumpWidget(methodWidget(
        makeFormMethod(
          name: 'StartRefueling',
          confirm: true,
          fields: const [
            FieldDef(name: 'tank_id', type: 'uint8', length: null),
            FieldDef(name: 'target_value', type: 'uint16', length: null),
          ],
        ),
        echoClient(requests),
      ));
      await tester.enterText(find.byKey(const Key('input-TankService-StartRefueling-tank_id')), '1');
      await tester.enterText(find.byKey(const Key('input-TankService-StartRefueling-target_value')), '500');
      final expected = [
        {
          'startrefueling': {'tank_id': '1', 'target_value': '500'},
        },
      ];

      // when
      await tester.tap(find.byKey(const Key('btn-TankService-StartRefueling-send')));
      await tester.pumpAndSettle();
      await waitForConfirmButtons(tester);
      await tester.tap(find.byKey(const Key('confirm-send-TankService-StartRefueling')));
      await tester.pumpAndSettle();

      // then
      expect([for (final request in requests) json.decode(request.body)], expected);
    });

    testWidgets('should show every array value in a dialog when ALL is pressed on a shortened struct result', (tester) async {
      // given
      final bytes = [for (var i = 0; i < 768; i++) i % 256];
      final client = MockClient((request) async => http.Response(json.encode({'result': [0, 7, bytes]}), 200));
      await tester.pumpWidget(methodWidget(
        makeMethod(name: 'GetConfig', inType: 'uint16', resultFields: ['status', 'key', 'value']),
        client,
      ));
      await tester.enterText(find.byKey(const Key('input-TankService-GetConfig')), '7');
      await tester.tap(find.byKey(const Key('btn-TankService-GetConfig-send')));
      await tester.pumpAndSettle();
      final expected = 'status: 0, key: 7, value: [${bytes.join(', ')}]';

      // when
      await tester.tap(find.byKey(const Key('result-all-TankService-GetConfig')));
      await tester.pumpAndSettle();

      // then
      expect(tester.widget<SelectableText>(find.byKey(const Key('result-full-TankService-GetConfig'))).data, expected);
    });

    testWidgets('should show a struct result as named fields with a long array shortened when the method returns a struct', (tester) async {
      // given
      final result = [0, 7, [for (var i = 0; i < 768; i++) i % 256]];
      final client = MockClient((request) async => http.Response(json.encode({'result': result}), 200));
      await tester.pumpWidget(methodWidget(
        makeMethod(name: 'GetConfig', inType: 'uint16', resultFields: ['status', 'key', 'value']),
        client,
      ));
      await tester.enterText(find.byKey(const Key('input-TankService-GetConfig')), '7');
      const expected = 'status: 0, key: 7, value: [0, 1, 2, 3, 4, 5, 6, 7, … (768 values)]';

      // when
      await tester.tap(find.byKey(const Key('btn-TankService-GetConfig-send')));
      await tester.pumpAndSettle();

      // then
      expect(tester.widget<Text>(find.byKey(const Key('result-TankService-GetConfig'))).data, expected);
    });

    testWidgets('should send the struct once when SEND of a form is tapped twice quickly', (tester) async {
      // given
      final requests = <http.Request>[];
      await tester.pumpWidget(methodWidget(makeFormMethod(), echoClient(requests)));
      await tester.enterText(find.byKey(const Key('input-TankService-SetConfig-key')), '7');
      await tester.enterText(find.byKey(const Key('input-TankService-SetConfig-value')), '1, 2');
      final send = find.byKey(const Key('btn-TankService-SetConfig-send'));
      const expected = 1;

      // when
      await tester.tap(send);
      await tester.pump(_withinDoubleTap);
      await tester.tap(send);
      await tester.pumpAndSettle();

      // then
      expect(requests.length, expected);
    });

    testWidgets('should send both structs when SEND is tapped again with another value within a double tap time', (tester) async {
      // given
      final requests = <http.Request>[];
      await tester.pumpWidget(methodWidget(makeFormMethod(), echoClient(requests)));
      await tester.enterText(find.byKey(const Key('input-TankService-SetConfig-key')), '7');
      await tester.enterText(find.byKey(const Key('input-TankService-SetConfig-value')), '1, 2');
      final send = find.byKey(const Key('btn-TankService-SetConfig-send'));
      final expected = [
        for (final key in ['7', '8'])
          {
            'setconfig': {
              'key': key,
              'value': ['1', '2', '0', '0'],
            },
          },
      ];

      // when
      await tester.tap(send);
      await tester.pump(_withinDoubleTap);
      await tester.enterText(find.byKey(const Key('input-TankService-SetConfig-key')), '8');
      await tester.tap(send);
      await tester.pumpAndSettle();

      // then
      expect([for (final request in requests) json.decode(request.body)], expected);
    });

    testWidgets('should neither send nor close the confirm dialog of a form when SEND is tapped right after it opens', (tester) async {
      // given
      final requests = <http.Request>[];
      await tester.pumpWidget(methodWidget(makeFormMethod(confirm: true), echoClient(requests)));
      await tester.enterText(find.byKey(const Key('input-TankService-SetConfig-key')), '7');
      await tester.enterText(find.byKey(const Key('input-TankService-SetConfig-value')), '1, 2');
      const expected = (1, 0);

      // when
      await tester.tap(find.byKey(const Key('btn-TankService-SetConfig-send')));
      await tester.pump(_withinDoubleTap);
      await tester.tapAt(tester.getCenter(find.byKey(const Key('confirm-send-TankService-SetConfig'))));
      await tester.pumpAndSettle();

      // then
      expect((find.byType(AlertDialog).evaluate().length, requests.length), expected);
    });
  });
}
