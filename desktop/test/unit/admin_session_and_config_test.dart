import 'dart:async';
import 'dart:convert';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:desktop/config/admin_config.dart';
import 'package:desktop/services/admin_session.dart';

import '../helpers/test_reset.dart';

void main() {
  setUp(() {
    resetAllAppTestState();
  });

  tearDown(() {
    resetAllAppTestState();
  });

  group('AdminSession', () {
    test('starts unauthenticated by default', () {
      expect(AdminSession.isAuthenticated, isFalse);
    });

    test('authenticate sets authenticated to true and logout resets to false',
        () {
      AdminSession.authenticate();
      expect(AdminSession.isAuthenticated, isTrue);

      AdminSession.logout();
      expect(AdminSession.isAuthenticated, isFalse);
    });

    test('multiple transitions and resetForTest remain consistent', () {
      AdminSession.logout();
      expect(AdminSession.isAuthenticated, isFalse);

      AdminSession.authenticate();
      expect(AdminSession.isAuthenticated, isTrue);

      AdminSession.resetForTest();
      expect(AdminSession.isAuthenticated, isFalse);
    });
  });

  group('AdminConfig', () {
    test('loads password from 200 valid JSON', () async {
      final client = MockClient((request) async {
        expect(request.url.path, '/config.json');
        return http.Response(
          json.encode({'adminPassword': 'rocket-secret-123'}),
          200,
        );
      });

      await AdminConfig.load(client: client);
      expect(AdminConfig.password, 'rocket-secret-123');
    });

    test('caches loaded password across subsequent load() calls', () async {
      int calls = 0;
      final client = MockClient((request) async {
        calls++;
        return http.Response(json.encode({'adminPassword': 'first-pw'}), 200);
      });

      await AdminConfig.load(client: client);
      await AdminConfig.load(client: client);
      expect(calls, 1);
      expect(AdminConfig.password, 'first-pw');
    });

    test('deduplicates concurrent load() calls and waits for real password',
        () async {
      int calls = 0;
      final completer = Completer<http.Response>();
      final client = MockClient((request) {
        calls++;
        return completer.future;
      });

      final first = AdminConfig.load(client: client);
      final second = AdminConfig.load(client: client);

      // Neither caller should resolve prematurely before the network response
      bool secondDone = false;
      unawaited(second.then((_) => secondDone = true));
      await Future<void>.delayed(Duration.zero);
      expect(secondDone, isFalse);
      expect(calls, 1);

      completer.complete(
        http.Response(json.encode({'adminPassword': 'concurrent-secret'}), 200),
      );
      await Future.wait([first, second]);

      expect(calls, 1);
      expect(AdminConfig.password, 'concurrent-secret');
    });

    test('falls back to srp-admin when 200 JSON is missing adminPassword key',
        () async {
      int calls = 0;
      final client = MockClient((request) async {
        calls++;
        return http.Response(json.encode({'otherKey': 'value'}), 200);
      });

      await AdminConfig.load(client: client);
      expect(AdminConfig.password, 'srp-admin');
      // Valid 200 JSON response is cached
      await AdminConfig.load(client: client);
      expect(calls, 1);
    });

    test('falls back to srp-admin when 200 JSON has empty adminPassword',
        () async {
      final client = MockClient((request) async {
        return http.Response(json.encode({'adminPassword': ''}), 200);
      });

      await AdminConfig.load(client: client);
      expect(AdminConfig.password, 'srp-admin');
    });

    test(
        'falls back to srp-admin on transient errors (invalid JSON, 500, network) and recovers when /config.json succeeds',
        () async {
      // 1. Network exception -> fallback, NOT permanently latched
      int attempt = 0;
      final recoveringClient = MockClient((request) async {
        attempt++;
        if (attempt == 1) {
          throw Exception('Connection refused');
        }
        if (attempt == 2) {
          return http.Response('Internal Server Error', 500);
        }
        if (attempt == 3) {
          return http.Response('not-valid-json{{{', 200);
        }
        return http.Response(
          json.encode({'adminPassword': 'recovered-launch-pw'}),
          200,
        );
      });

      await AdminConfig.load(client: recoveringClient);
      expect(AdminConfig.password, 'srp-admin');

      await AdminConfig.load(client: recoveringClient);
      expect(AdminConfig.password, 'srp-admin');

      await AdminConfig.load(client: recoveringClient);
      expect(AdminConfig.password, 'srp-admin');

      // 4th attempt succeeds and locks in the real configured password
      await AdminConfig.load(client: recoveringClient);
      expect(AdminConfig.password, 'recovered-launch-pw');
      expect(attempt, 4);

      // 5th attempt uses cache without hitting network again
      await AdminConfig.load(client: recoveringClient);
      expect(attempt, 4);
      expect(AdminConfig.password, 'recovered-launch-pw');
    });

    test(
        'clears _pendingLoad before concurrent callers resume on transient failure (no microtask race)',
        () async {
      int calls = 0;
      final firstCompleter = Completer<http.Response>();
      final client = MockClient((request) {
        calls++;
        if (calls == 1) {
          return firstCompleter.future;
        }
        return Future.value(
          http.Response(
            json.encode({'adminPassword': 'same-microtask-recovered'}),
            200,
          ),
        );
      });

      final first = AdminConfig.load(client: client);
      final second = AdminConfig.load(client: client);
      await Future<void>.delayed(Duration.zero);
      expect(calls, 1);

      // Immediately retry inside the second caller's continuation microtask.
      final retryFuture = second.then((_) => AdminConfig.load(client: client));

      firstCompleter.complete(http.Response('Service Unavailable', 503));
      await Future.wait([first, retryFuture]);

      expect(calls, 2);
      expect(AdminConfig.password, 'same-microtask-recovered');
    });
  });
}
