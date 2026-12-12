import 'dart:async';
import 'dart:convert';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:desktop/services/method_service.dart';

import '../helpers/test_reset.dart';

void main() {
  setUp(() {
    resetAllAppTestState();
  });

  tearDown(() {
    resetAllAppTestState();
  });

  group('MethodService.sendRequest', () {
    test(
        'sends lowercased URL, JSON content-type, and method payload for non-void methods',
        () async {
      late http.Request captured;
      final client = MockClient((request) async {
        captured = request;
        return http.Response(json.encode({'result': 1}), 200);
      });

      final res = await MethodService.sendRequest(
        namespace: 'ServoService',
        methodName: 'SetOxidizerMainValve',
        inType: 'uint8',
        input: '1',
        client: client,
      );

      expect(captured.method, 'POST');
      expect(
        captured.url.toString(),
        'http://localhost:5000/servoservice/setoxidizermainvalve',
      );
      expect(captured.headers['Content-Type'], startsWith('application/json'));
      expect(
        json.decode(captured.body),
        {'setoxidizermainvalve': '1'},
      );
      expect(res, {'result': 1});
    });

    test('sends empty JSON object {} for void methods', () async {
      late http.Request captured;
      final client = MockClient((request) async {
        captured = request;
        return http.Response(json.encode({'result': 'OK'}), 200);
      });

      final res = await MethodService.sendRequest(
        namespace: 'PrimerService',
        methodName: 'StartPrime',
        inType: 'void',
        input: 'ignored-input',
        client: client,
      );

      expect(
        captured.url.toString(),
        'http://localhost:5000/primerservice/startprime',
      );
      expect(json.decode(captured.body), <String, dynamic>{});
      expect(res, {'result': 'OK'});
    });

    test('sends null/empty input cleanly for non-void methods', () async {
      final bodies = <Map<String, dynamic>>[];
      final client = MockClient((request) async {
        bodies.add(json.decode(request.body) as Map<String, dynamic>);
        return http.Response(json.encode({'result': true}), 200);
      });

      await MethodService.sendRequest(
        namespace: 'CustomService',
        methodName: 'SetGain',
        inType: 'uint16',
        input: null,
        client: client,
      );
      await MethodService.sendRequest(
        namespace: 'CustomService',
        methodName: 'SetGain',
        inType: 'uint16',
        input: '',
        client: client,
      );

      expect(bodies[0], {'setgain': null});
      expect(bodies[1], {'setgain': ''});
    });

    test('uses static MethodService.httpClient when client param is omitted',
        () async {
      MethodService.httpClient = MockClient((request) async {
        expect(request.url.path, '/engineservice/setmode');
        expect(json.decode(request.body), {'setmode': '64'});
        return http.Response(json.encode({'result': 64}), 200);
      });

      final res = await MethodService.sendRequest(
        namespace: 'EngineService',
        methodName: 'SetMode',
        inType: 'uint8',
        input: '64',
      );
      expect(res, {'result': 64});
    });

    test('throws exception on non-200 HTTP status (400 and 500) without double wrapping',
        () async {
      for (final status in [400, 500]) {
        final client = MockClient((request) async {
          return http.Response('Error body', status);
        });

        await expectLater(
          () => MethodService.sendRequest(
            namespace: 'EngineService',
            methodName: 'SetMode',
            inType: 'uint8',
            input: '2',
            client: client,
          ),
          throwsA(
            isA<Exception>().having(
              (e) => e.toString(),
              'message',
              allOf(
                contains('Error: $status'),
                isNot(contains('Request failed:')),
              ),
            ),
          ),
        );
      }
    });

    test('throws exception on malformed JSON or non-Map JSON on HTTP 200',
        () async {
      final malformedClient = MockClient((request) async {
        return http.Response('not-valid-json{{{', 200);
      });
      await expectLater(
        () => MethodService.sendRequest(
          namespace: 'EngineService',
          methodName: 'SetMode',
          inType: 'uint8',
          input: '1',
          client: malformedClient,
        ),
        throwsA(
          isA<Exception>().having(
            (e) => e.toString(),
            'message',
            contains('Invalid response:'),
          ),
        ),
      );

      final arrayClient = MockClient((request) async {
        return http.Response('[1, 2, 3]', 200);
      });
      await expectLater(
        () => MethodService.sendRequest(
          namespace: 'EngineService',
          methodName: 'SetMode',
          inType: 'uint8',
          input: '1',
          client: arrayClient,
        ),
        throwsA(
          isA<Exception>().having(
            (e) => e.toString(),
            'message',
            contains('Expected JSON object'),
          ),
        ),
      );
    });

    test('throws exception on network failure', () async {
      final client = MockClient((request) async {
        throw Exception('SocketException');
      });

      await expectLater(
        () => MethodService.sendRequest(
          namespace: 'FileLoggerApp',
          methodName: 'Start',
          inType: 'void',
          client: client,
        ),
        throwsA(
          isA<Exception>().having(
            (e) => e.toString(),
            'message',
            contains('Request failed:'),
          ),
        ),
      );
    });

    test(
        'defaultTimeout is null so UI does not prematurely abort while backend find_service() is unbounded',
        () {
      expect(MethodService.defaultTimeout, isNull);
    });

    test('enforces explicit timeout when caller passes timeout duration', () async {
      final hangingCompleter = Completer<http.Response>();
      final client = MockClient((request) => hangingCompleter.future);

      await expectLater(
        () => MethodService.sendRequest(
          namespace: 'EngineService',
          methodName: 'SetMode',
          inType: 'uint8',
          input: '64',
          client: client,
          timeout: const Duration(milliseconds: 25),
        ),
        throwsA(
          isA<Exception>().having(
            (e) => e.toString(),
            'message',
            contains('TimeoutException'),
          ),
        ),
      );
    });
  });
}
