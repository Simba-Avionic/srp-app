import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:desktop/widgets/event_widget.dart';
import 'package:desktop/widgets/method_widget.dart';
import 'package:desktop/widgets/service_widget.dart';

import '../helpers/fake_event_service.dart';
import '../helpers/test_reset.dart';

void main() {
  final createdServices = <FakeEventService>[];

  setUp(() {
    resetAllAppTestState();
    createdServices.clear();
    EventWidget.serviceFactory = () {
      final svc = FakeEventService();
      createdServices.add(svc);
      return svc;
    };
  });

  tearDown(() {
    resetAllAppTestState();
  });

  const sampleMethods = [
    {'name': 'SetOxidizerMainValve', 'id': 1, 'in_type': 'uint8'},
    {'name': 'SetOxidizerVentValve', 'id': 3, 'in_type': 'uint8'},
  ];

  const sampleEvents = [
    {'name': 'newOxidizerMainValveEvent', 'id': 32769},
    {'name': 'newOxidizerVentValveEvent', 'id': 32770},
  ];

  Widget buildService({
    required bool readOnly,
    List<Map<String, dynamic>>? methods = sampleMethods,
    List<Map<String, dynamic>>? events = sampleEvents,
  }) {
    return MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: ServiceWidget(
            serviceName: 'ServoService',
            serviceId: 515,
            readOnly: readOnly,
            methods: methods,
            events: events,
          ),
        ),
      ),
    );
  }

  group('ServiceWidget', () {
    testWidgets(
        'readOnly: true hides MethodWidgets, connects EventWidgets to exact lowercased namespace/events, and disposes on unmount',
        (tester) async {
      await tester.pumpWidget(buildService(readOnly: true));

      expect(find.byKey(const Key('service-card-ServoService')), findsOneWidget);
      expect(find.bySemanticsLabel('Service ServoService'), findsOneWidget);
      expect(find.text('ServoService'), findsOneWidget);
      expect(find.text('ID: 515'), findsOneWidget);

      expect(find.byType(MethodWidget), findsNothing);
      expect(find.text('OPEN (1)'), findsNothing);
      expect(find.byType(EventWidget), findsNWidgets(2));
      expect(
        find.byKey(const Key('event-ServoService-newOxidizerMainValveEvent')),
        findsOneWidget,
      );
      expect(
        find.byKey(const Key('event-ServoService-newOxidizerVentValveEvent')),
        findsOneWidget,
      );

      // Verify created FakeEventServices directly
      expect(createdServices.length, 2);
      expect(
        createdServices.map((s) => s.initializedNamespace).toList(),
        ['servoservice', 'servoservice'],
      );
      expect(
        createdServices.map((s) => s.initializedEvent).toList(),
        ['newoxidizermainvalveevent', 'newoxidizerventvalveevent'],
      );
      expect(createdServices.every((s) => s.connected), isTrue);
      expect(createdServices.every((s) => !s.disposed), isTrue);

      // Unmount disposes all EventServices
      await tester.pumpWidget(const MaterialApp(home: SizedBox.shrink()));
      expect(createdServices.every((s) => s.disposed), isTrue);
    });

    testWidgets('readOnly: false displays both MethodWidgets and EventWidgets',
        (tester) async {
      await tester.pumpWidget(buildService(readOnly: false));

      expect(find.byKey(const Key('service-card-ServoService')), findsOneWidget);
      expect(find.byType(MethodWidget), findsNWidgets(2));
      expect(find.byType(EventWidget), findsNWidgets(2));
      expect(createdServices.length, 2);
      expect(
        find.byKey(const Key('btn-ServoService-SetOxidizerMainValve-open')),
        findsOneWidget,
      );
      expect(
        find.byKey(const Key('btn-ServoService-SetOxidizerVentValve-close')),
        findsOneWidget,
      );
    });

    testWidgets('handles null/empty methods and null/empty events gracefully',
        (tester) async {
      await tester.pumpWidget(buildService(
        readOnly: false,
        methods: null,
        events: const [],
      ));

      expect(find.byKey(const Key('service-card-ServoService')), findsOneWidget);
      expect(find.byType(MethodWidget), findsNothing);
      expect(find.byType(EventWidget), findsNothing);
      expect(createdServices, isEmpty);

      await tester.pumpWidget(buildService(
        readOnly: false,
        methods: const [],
        events: null,
      ));
      expect(find.byType(MethodWidget), findsNothing);
      expect(find.byType(EventWidget), findsNothing);
    });
  });
}
