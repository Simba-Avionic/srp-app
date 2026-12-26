import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:desktop/data/system_model.dart';
import 'package:desktop/widgets/event_widget.dart';
import 'package:desktop/widgets/method_widget.dart';
import 'package:desktop/widgets/service_widget.dart';

import '../helpers/fake_event_service.dart';
import '../helpers/model_fixtures.dart';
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

  final sampleService = makeService(
    name: 'TankService',
    id: 600,
    methods: [
      makeButtonsMethod(name: 'SetLevel'),
      makeMethod(name: 'SetGain'),
      makeVoidMethod(name: 'Reset'),
    ],
    events: [makeEvent(name: 'levelEvent'), makeEvent(name: 'gainEvent')],
  );

  Widget buildService(ServiceDef service, {required bool readOnly}) {
    return MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: ServiceWidget(service: service, readOnly: readOnly),
        ),
      ),
    );
  }

  group('ServiceWidget', () {
    testWidgets(
      'read-only hides every method control, still connects every event, and disposes on unmount',
      (tester) async {
        await tester.pumpWidget(buildService(sampleService, readOnly: true));

        expect(find.byKey(const Key('service-card-TankService')), findsOneWidget);
        expect(find.bySemanticsLabel('Service TankService'), findsOneWidget);
        expect(find.text('ID: 600'), findsOneWidget);

        expect(find.byType(MethodWidget), findsNothing);
        expect(find.byType(TextButton), findsNothing);
        expect(find.byType(TextField), findsNothing);
        expect(find.byKey(const Key('event-TankService-levelEvent')), findsOneWidget);
        expect(
          createdServices.map((s) => (s.initializedNamespace, s.initializedEvent)).toList(),
          [('tankservice', 'levelevent'), ('tankservice', 'gainevent')],
        );

        await tester.pumpWidget(const MaterialApp(home: SizedBox.shrink()));
        expect(createdServices.every((s) => s.disposed), isTrue);
      },
    );

    testWidgets('admin mode shows the control each method asks for', (tester) async {
      await tester.pumpWidget(buildService(sampleService, readOnly: false));

      expect(find.byType(MethodWidget), findsNWidgets(3));
      expect(find.byKey(const Key('btn-TankService-SetLevel-low')), findsOneWidget);
      expect(find.byKey(const Key('btn-TankService-SetLevel-send')), findsNothing);
      expect(find.byKey(const Key('input-TankService-SetGain')), findsOneWidget);
      expect(find.byKey(const Key('btn-TankService-SetGain-send')), findsOneWidget);
      expect(find.byKey(const Key('input-TankService-Reset')), findsNothing);
      expect(find.byKey(const Key('btn-TankService-Reset-send')), findsOneWidget);
    });

    testWidgets('a service without methods or events renders just its card', (tester) async {
      await tester.pumpWidget(buildService(makeService(name: 'EmptyService'), readOnly: false));

      expect(find.byKey(const Key('service-card-EmptyService')), findsOneWidget);
      expect(find.byType(MethodWidget), findsNothing);
      expect(find.byType(EventWidget), findsNothing);
    });
  });
}
