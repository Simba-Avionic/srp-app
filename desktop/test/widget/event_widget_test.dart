import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:desktop/widgets/event_widget.dart';

import '../helpers/fake_event_service.dart';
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
      home: Scaffold(body: child),
    );
  }

  group('EventWidget', () {
    testWidgets(
      'connects to lowercased namespace & event, updates formatted value, and exposes keys & semantics',
      (tester) async {
        final fakeService = FakeEventService();

        await tester.pumpWidget(wrap(
          EventWidget(
            serviceName: 'EnvApp',
            namespace: 'envapp',
            eventName: 'newTempEvent_1',
            eventId: 32769,
            eventService: fakeService,
          ),
        ));

        expect(fakeService.initializedNamespace, 'envapp');
        expect(fakeService.initializedEvent, 'newtempevent_1');
        expect(fakeService.connected, isTrue);

        expect(
            find.byKey(const Key('event-EnvApp-newTempEvent_1')), findsOneWidget);
        expect(
          find.byKey(const Key('event-value-EnvApp-newTempEvent_1')),
          findsOneWidget,
        );
        expect(find.text('-'), findsOneWidget);

        fakeService.emitEvent('23.456');
        await tester.pump();

        expect(find.text('23.46'), findsOneWidget);
        expect(
          find.bySemanticsLabel('EnvApp newTempEvent_1: 23.46'),
          findsOneWidget,
        );
      },
    );

    testWidgets(
      'uses EventWidget.serviceFactory when eventService is omitted and falls back to namespace when serviceName is null',
      (tester) async {
        final created = <FakeEventService>[];
        EventWidget.serviceFactory = () {
          final svc = FakeEventService();
          created.add(svc);
          return svc;
        };

        await tester.pumpWidget(wrap(
          const EventWidget(
            namespace: 'engineservice',
            eventName: 'CurrentMode',
            eventId: 32769,
          ),
        ));

        expect(created.length, 1);
        expect(created.single.initializedNamespace, 'engineservice');
        expect(created.single.initializedEvent, 'currentmode');
        expect(
          find.byKey(const Key('event-engineservice-CurrentMode')),
          findsOneWidget,
        );

        created.single.emitEvent('64');
        await tester.pump();
        expect(
          find.bySemanticsLabel('engineservice CurrentMode: 64'),
          findsOneWidget,
        );
      },
    );

    testWidgets(
        'applies MovingAverage(40) smoothing to ALL 6 *PressEvent* channels (EnvApp & SecEnvApp)',
        (tester) async {
      const pressureChannels = [
        ('EnvApp', 'envapp', 'newOxidizerPressEvent', 32772),
        ('EnvApp', 'envapp', 'newPressureFeedPressEvent', 32773),
        ('EnvApp', 'envapp', 'newChamberPressEvent1', 32774),
        ('SecEnvApp', 'secenvapp', 'newEthanolPressEvent', 32772),
        ('SecEnvApp', 'secenvapp', 'newChamberPressEvent2', 32773),
        ('SecEnvApp', 'secenvapp', 'newChamberPressEvent3', 32774),
      ];

      for (final (serviceName, namespace, eventName, eventId)
          in pressureChannels) {
        final fakeService = FakeEventService();

        await tester.pumpWidget(wrap(
          EventWidget(
            key: ValueKey('$serviceName-$eventName'),
            serviceName: serviceName,
            namespace: namespace,
            eventName: eventName,
            eventId: eventId,
            eventService: fakeService,
          ),
        ));

        final valueFinder = find.byKey(Key('event-value-$serviceName-$eventName'));

        // First sample: 0.0 -> avg = 0
        fakeService.emitEvent('0');
        await tester.pump();
        expect(tester.widget<Text>(valueFinder).data, '0');

        // Second sample: 100.0 -> avg of [0, 100] = 50
        fakeService.emitEvent('100');
        await tester.pump();
        expect(tester.widget<Text>(valueFinder).data, '50');

        // Push 38 more zeros (window now has 39 zeros and one 100 -> mean = 2.50)
        for (int i = 0; i < 38; i++) {
          fakeService.emitEvent('0');
        }
        await tester.pump();
        expect(tester.widget<Text>(valueFinder).data, '2.50');

        // Push 2 more zeros: first 0 evicted, then 100 evicted -> mean = 0
        fakeService.emitEvent('0');
        fakeService.emitEvent('0');
        await tester.pump();
        expect(tester.widget<Text>(valueFinder).data, '0');
      }
    });

    testWidgets(
      'non-numeric, NaN, and Infinity pressure payloads do NOT poison MovingAverage(40)',
      (tester) async {
        final fakeService = FakeEventService();

        await tester.pumpWidget(wrap(
          EventWidget(
            serviceName: 'EnvApp',
            namespace: 'envapp',
            eventName: 'newOxidizerPressEvent',
            eventId: 32772,
            eventService: fakeService,
          ),
        ));

        final valueFinder =
            find.byKey(const Key('event-value-EnvApp-newOxidizerPressEvent'));

        fakeService.emitEvent('40');
        await tester.pump();
        expect(tester.widget<Text>(valueFinder).data, '40');

        // Corrupted / non-finite readings must NOT enter MovingAverage(40)
        fakeService.emitEvent('NaN');
        await tester.pump();
        expect(tester.widget<Text>(valueFinder).data, '-');

        fakeService.emitEvent('Infinity');
        await tester.pump();
        expect(tester.widget<Text>(valueFinder).data, '-');

        fakeService.emitEvent('-');
        await tester.pump();
        expect(tester.widget<Text>(valueFinder).data, '-');

        // Next valid reading averages cleanly with [40, 60] = 50 (unpoisoned!)
        fakeService.emitEvent('60');
        await tester.pump();
        expect(tester.widget<Text>(valueFinder).data, '50');
      },
    );

    testWidgets(
      'does NOT apply moving average lag to non-pressure events (newTempEvent_1, CurrentMode)',
      (tester) async {
        final tempService = FakeEventService();
        final modeService = FakeEventService();

        await tester.pumpWidget(wrap(
          Column(
            children: [
              EventWidget(
                serviceName: 'EnvApp',
                namespace: 'envapp',
                eventName: 'newTempEvent_1',
                eventId: 32769,
                eventService: tempService,
              ),
              EventWidget(
                serviceName: 'EngineService',
                namespace: 'engineservice',
                eventName: 'CurrentMode',
                eventId: 32769,
                eventService: modeService,
              ),
            ],
          ),
        ));

        tempService.emitEvent('10');
        await tester.pump();
        expect(find.text('10'), findsOneWidget);

        // Immediate jump without smoothing lag
        tempService.emitEvent('100');
        await tester.pump();
        expect(find.text('100'), findsOneWidget);

        modeService.emitEvent('1');
        await tester.pump();
        expect(find.text('1'), findsOneWidget);

        modeService.emitEvent('64');
        await tester.pump();
        expect(find.text('64'), findsOneWidget);
      },
    );

    testWidgets(
        'calls eventService.dispose() on unmount and truly exercises !mounted guard on late post-dispose callback',
        (tester) async {
      final fakeService = FakeEventService();

      await tester.pumpWidget(wrap(
        EventWidget(
          serviceName: 'EnvApp',
          namespace: 'envapp',
          eventName: 'newOxidizerPressEvent',
          eventId: 32772,
          eventService: fakeService,
        ),
      ));

      expect(fakeService.disposed, isFalse);
      expect(fakeService.lastRegisteredCallback, isNotNull);

      // Unmount EventWidget
      await tester.pumpWidget(const MaterialApp(home: SizedBox.shrink()));

      expect(fakeService.disposed, isTrue);
      expect(fakeService.disposeCount, 1);

      // ACTUALLY invoke the captured callbacks registered by EventWidget AFTER unmount
      // to genuinely exercise EventWidget's `if (!mounted) return;` guards!
      expect(
        () => fakeService.emitLateEventAfterDispose('999'),
        returnsNormally,
      );
      expect(
        () => fakeService.emitLateConnectionStateAfterDispose(false),
        returnsNormally,
      );
      await tester.pump();
      expect(tester.takeException(), isNull);
    });

    testWidgets(
      'flags stale telemetry with offline visual state on disconnect and clears it on reconnect',
      (tester) async {
        final fakeService = FakeEventService();

        await tester.pumpWidget(wrap(
          EventWidget(
            serviceName: 'EnvApp',
            namespace: 'envapp',
            eventName: 'newTempEvent_1',
            eventId: 32769,
            eventService: fakeService,
          ),
        ));

        final valueFinder =
            find.byKey(const Key('event-value-EnvApp-newTempEvent_1'));
        final offlineFinder =
            find.byKey(const Key('event-offline-EnvApp-newTempEvent_1'));

        // Initially not flagged offline before any disconnect occurs
        expect(offlineFinder, findsNothing);
        expect(find.byIcon(Icons.cloud_off), findsNothing);

        // Connected and receiving live telemetry
        fakeService.emitConnectionState(true);
        fakeService.emitEvent('23.456');
        await tester.pump();

        expect(tester.widget<Text>(valueFinder).data, '23.46');
        expect(tester.widget<Text>(valueFinder).style?.color, Colors.black54);
        expect(
          tester.widget<Text>(valueFinder).style?.fontStyle,
          FontStyle.normal,
        );
        expect(offlineFinder, findsNothing);
        expect(
          find.bySemanticsLabel('EnvApp newTempEvent_1: 23.46'),
          findsOneWidget,
        );

        // Socket disconnects -> offline indicator shown & value styled as stale
        fakeService.emitConnectionState(false);
        await tester.pump();

        expect(offlineFinder, findsOneWidget);
        expect(find.byIcon(Icons.cloud_off), findsOneWidget);
        expect(find.byTooltip('Offline'), findsOneWidget);
        expect(tester.widget<Text>(valueFinder).data, '23.46');
        expect(
          tester.widget<Text>(valueFinder).style?.color,
          Colors.red.shade700,
        );
        expect(
          tester.widget<Text>(valueFinder).style?.fontStyle,
          FontStyle.italic,
        );
        expect(
          find.bySemanticsLabel('EnvApp newTempEvent_1: 23.46 (offline)'),
          findsOneWidget,
        );

        // Socket reconnects -> offline indicator cleared & normal semantics restored
        fakeService.emitConnectionState(true);
        await tester.pump();

        expect(offlineFinder, findsNothing);
        expect(find.byIcon(Icons.cloud_off), findsNothing);
        expect(tester.widget<Text>(valueFinder).style?.color, Colors.black54);
        expect(
          tester.widget<Text>(valueFinder).style?.fontStyle,
          FontStyle.normal,
        );
        expect(
          find.bySemanticsLabel('EnvApp newTempEvent_1: 23.46'),
          findsOneWidget,
        );

        // Fresh value updates normally after reconnect
        fakeService.emitEvent('25.5');
        await tester.pump();
        expect(tester.widget<Text>(valueFinder).data, '25.50');
        expect(
          find.bySemanticsLabel('EnvApp newTempEvent_1: 25.50'),
          findsOneWidget,
        );
      },
    );
  });
}
