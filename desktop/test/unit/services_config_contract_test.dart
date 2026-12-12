import 'dart:io';
import 'package:flutter_test/flutter_test.dart';
import 'package:desktop/data/services_config.dart';

void main() {
  group('serviceDefinitions contract', () {
    test('contains exactly 8 services with exact expected serviceIds and unique names',
        () {
      expect(serviceDefinitions.length, 8);

      final expectedServiceIds = <String, int>{
        'EngineService': 518,
        'EnvApp': 514,
        'ServoService': 515,
        'FileLoggerApp': 517,
        'SecServoService': 525,
        'SysStatService': 522,
        'SecEnvApp': 526,
        'PrimerService': 516,
      };

      final actualMap = <String, int>{
        for (final s in serviceDefinitions)
          s['serviceName'] as String: s['serviceId'] as int,
      };

      expect(actualMap, expectedServiceIds);
      expect(actualMap.values.toSet().length, 8);
    });

    test('all methods have valid name, integer id, and exact in_type contracts',
        () {
      const allowedInTypes = {
        'uint8',
        'void',
        'uint16',
        'uint32',
        'int32',
        'float',
        'string',
      };

      final byKey = <String, Map<String, dynamic>>{};
      for (final service in serviceDefinitions) {
        final svcName = service['serviceName'] as String;
        final methods = service['methods'] as List?;
        if (methods == null) continue;
        final methodNames = <String>{};
        for (final m in methods) {
          final method = m as Map<String, dynamic>;
          final mName = method['name'] as String;
          expect(mName.isNotEmpty, isTrue);
          expect(method['id'], isA<int>());
          expect(
            allowedInTypes.contains(method['in_type']),
            isTrue,
            reason: 'Unexpected in_type ${method['in_type']} on $svcName.$mName',
          );
          expect(
            methodNames.add(mName),
            isTrue,
            reason: 'Duplicate method name in $svcName',
          );
          byKey['$svcName.$mName'] = method;
        }
      }

      // Explicitly enforce void in_type for all 3 void commands
      expect(byKey['FileLoggerApp.Start']?['in_type'], 'void');
      expect(byKey['FileLoggerApp.Start']?['id'], 1);
      expect(byKey['FileLoggerApp.Stop']?['in_type'], 'void');
      expect(byKey['FileLoggerApp.Stop']?['id'], 2);
      expect(byKey['PrimerService.StartPrime']?['in_type'], 'void');
      expect(byKey['PrimerService.StartPrime']?['id'], 3);

      // Explicitly enforce EngineService.SetMode
      expect(byKey['EngineService.SetMode']?['in_type'], 'uint8');
      expect(byKey['EngineService.SetMode']?['id'], 2);

      // Explicitly enforce all 7 valves (5 ServoService + 2 SecServoService)
      final valveMethods = byKey.entries
          .where((e) => e.key.contains('Valve'))
          .toList();
      expect(valveMethods.length, 7);
      for (final entry in valveMethods) {
        expect(entry.value['in_type'], 'uint8');
        expect((entry.value['name'] as String).startsWith('Set'), isTrue);
      }

      // Intentional wire spelling without 'h' for SecServoService.SetEtanolMainValve
      expect(byKey['SecServoService.SetEtanolMainValve']?['id'], 1);
      expect(byKey['SecServoService.SetEtanolMainValve']?['in_type'], 'uint8');
      expect(byKey['SecServoService.SetEthanolVentValve']?['id'], 2);
    });

    test('all events have valid name, unique integer id per service, and exact total count 26',
        () {
      int totalEvents = 0;
      for (final service in serviceDefinitions) {
        final events = service['events'] as List?;
        expect(events, isNotNull,
            reason: '${service['serviceName']} should define events');
        expect(events!.isNotEmpty, isTrue);
        final eventIds = <int>{};
        final eventNames = <String>{};
        for (final e in events) {
          final event = e as Map<String, dynamic>;
          expect(event['name'], isA<String>());
          expect(event['id'], isA<int>());
          expect(eventIds.add(event['id'] as int), isTrue);
          expect(eventNames.add(event['name'] as String), isTrue);
          totalEvents++;
        }
      }
      expect(totalEvents, 26);
    });

    test(
        'cross-validates serviceDefinitions against backend FastAPI router.py, socketio.py, and proxy SOME/IP service_ids',
        () {
      final repoRoot = Directory.current.parent;
      final apiDir = Directory('${repoRoot.path}/api');
      final proxyServicesDir = Directory('${repoRoot.path}/proxy/app/services');

      expect(
        apiDir.existsSync(),
        isTrue,
        reason: 'Expected backend api/ directory at ${apiDir.path}',
      );
      expect(
        proxyServicesDir.existsSync(),
        isTrue,
        reason:
            'Expected backend proxy/app/services/ directory at ${proxyServicesDir.path}',
      );

      for (final service in serviceDefinitions) {
        final serviceName = service['serviceName'] as String;
        final serviceId = service['serviceId'] as int;
        final namespace = serviceName.toLowerCase().trim();

        // 1. Verify proxy/app/services/<namespace>.py uses the EXACT same SOME/IP service_id
        final proxyFile = File('${proxyServicesDir.path}/$namespace.py');
        expect(
          proxyFile.existsSync(),
          isTrue,
          reason: 'Missing proxy service file for $serviceName: ${proxyFile.path}',
        );
        final proxySource = proxyFile.readAsStringSync();
        expect(
          proxySource,
          contains('.with_service_id($serviceId)'),
          reason:
              'SOME/IP serviceId mismatch for $serviceName: Flutter has $serviceId',
        );

        // 2. Verify every Flutter method matches an exact @router.post("/<method>") route in api/<namespace>/router.py
        final methods = service['methods'] as List?;
        if (methods != null && methods.isNotEmpty) {
          final routerFile = File('${apiDir.path}/$namespace/router.py');
          expect(
            routerFile.existsSync(),
            isTrue,
            reason: 'Missing FastAPI router for $serviceName: ${routerFile.path}',
          );
          final routerSource = routerFile.readAsStringSync();
          expect(
            routerSource,
            contains('prefix="/$namespace"'),
            reason: 'Router prefix mismatch for $serviceName',
          );
          for (final m in methods) {
            final methodName =
                ((m as Map<String, dynamic>)['name'] as String).toLowerCase();
            expect(
              routerSource,
              contains('@router.post("/$methodName")'),
              reason:
                  'Flutter method $serviceName.$methodName missing from ${routerFile.path}',
            );
          }
        }

        // 3. Verify every Flutter event matches an exact @sio.on('<event>', namespace=namespace) in api/<namespace>/socketio.py
        final events = service['events'] as List?;
        if (events != null && events.isNotEmpty) {
          final sioFile = File('${apiDir.path}/$namespace/socketio.py');
          expect(
            sioFile.existsSync(),
            isTrue,
            reason:
                'Missing Socket.IO handler for $serviceName: ${sioFile.path}',
          );
          final sioSource = sioFile.readAsStringSync();
          expect(
            sioSource,
            contains("namespace = '/$namespace'"),
            reason: 'Socket.IO namespace mismatch for $serviceName',
          );
          for (final e in events) {
            final event = e as Map<String, dynamic>;
            final eventName = (event['name'] as String).toLowerCase();
            final eventId = event['id'] as int;
            expect(
              sioSource,
              contains("@sio.on('$eventName'"),
              reason:
                  'Flutter event $serviceName.$eventName missing from ${sioFile.path}',
            );
            expect(
              proxySource,
              contains('$eventId'),
              reason:
                  'Flutter event ID $eventId ($serviceName.$eventName) missing from ${proxyFile.path}',
            );
          }
        }
      }
    });
  });
}
