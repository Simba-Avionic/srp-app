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
        'sends to the slug URL with JSON content-type and the method payload',
        () async {
      late http.Request captured;
      final client = MockClient((request) async {
        captured = request;
        return http.Response(json.encode({'result': 1}), 200);
      });

      final res = await MethodService.sendRequest(
        serviceSlug: 'servoservice',
        methodSlug: 'setoxidizermainvalve',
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

    test('sends empty JSON object {} when there is no input', () async {
      late http.Request captured;
      final client = MockClient((request) async {
        captured = request;
        return http.Response(json.encode({'result': 'OK'}), 200);
      });

      final res = await MethodService.sendRequest(
        serviceSlug: 'primerservice',
        methodSlug: 'startprime',
        client: client,
      );

      expect(
        captured.url.toString(),
        'http://localhost:5000/primerservice/startprime',
      );
      expect(json.decode(captured.body), <String, dynamic>{});
      expect(res, {'result': 'OK'});
    });

    test('should send the empty text when the input is an empty string', () async {
      // given
      final bodies = <Object?>[];
      final client = MockClient((request) async {
        bodies.add(json.decode(request.body));
        return http.Response(json.encode({'result': true}), 200);
      });
      final expected = [
        {'setgain': ''},
      ];

      // when
      await MethodService.sendRequest(
        serviceSlug: 'customservice',
        methodSlug: 'setgain',
        input: '',
        client: client,
      );

      // then
      expect(bodies, expected);
    });

    test('uses static MethodService.httpClient when client param is omitted',
        () async {
      MethodService.httpClient = MockClient((request) async {
        expect(request.url.path, '/engineservice/setmode');
        expect(json.decode(request.body), {'setmode': '64'});
        return http.Response(json.encode({'result': 64}), 200);
      });

      final res = await MethodService.sendRequest(
        serviceSlug: 'engineservice',
        methodSlug: 'setmode',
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
            serviceSlug: 'engineservice',
            methodSlug: 'setmode',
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
          serviceSlug: 'engineservice',
          methodSlug: 'setmode',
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
          serviceSlug: 'engineservice',
          methodSlug: 'setmode',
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
          serviceSlug: 'fileloggerapp',
          methodSlug: 'start',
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
        'defaultTimeout is null so UI defers timeout classification to the backend',
        () {
      expect(MethodService.defaultTimeout, isNull);
    });

    test('enforces explicit timeout when caller passes timeout duration', () async {
      final hangingCompleter = Completer<http.Response>();
      final client = MockClient((request) => hangingCompleter.future);

      await expectLater(
        () => MethodService.sendRequest(
          serviceSlug: 'engineservice',
          methodSlug: 'setmode',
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

  group('MethodRequestException parsing', () {
    Future<MethodRequestException> captureError(http.Response response) async {
      final client = MockClient((request) async => response);
      try {
        await MethodService.sendRequest(
          serviceSlug: 'engineservice',
          methodSlug: 'setmode',
          input: '2',
          client: client,
        );
      } on MethodRequestException catch (e) {
        return e;
      }
      fail('Expected MethodRequestException for HTTP ${response.statusCode}');
    }

    test('should mark clientNotStarted when backend returns 503 with reason client_not_started', () async {
      // given
      final response = http.Response(
        json.encode({
          'error': 'EngineService: SOME/IP client did not start on 192.168.10.100:10323: Address already in use',
          'sent': false,
          'reason': 'client_not_started',
        }),
        503,
      );
      const expected = (
        503,
        true,
        true,
        'client_not_started',
        'EngineService: SOME/IP client did not start on 192.168.10.100:10323: Address already in use',
      );

      // when
      final err = await captureError(response);

      // then
      expect(
        (err.statusCode, err.notSent, err.clientNotStarted, err.reason, err.error),
        expected,
      );
    });
  });
}
