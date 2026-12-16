import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:desktop/data/system_model.dart';
import 'package:desktop/widgets/event_widget.dart';

import '../helpers/fake_event_service.dart';
import '../helpers/model_fixtures.dart';
import '../helpers/test_reset.dart';

void main() {
  setUp(() {
    resetAllAppTestState();
  });

  tearDown(() {
    resetAllAppTestState();
  });

  Widget eventWidget(EventDef event, FakeEventService service) {
    return MaterialApp(
      home: Scaffold(
        body: EventWidget(
          serviceName: 'TankService',
          serviceSlug: 'tankservice',
          event: event,
          eventService: service,
        ),
      ),
    );
  }

  String? shownValue(WidgetTester tester, String eventName) {
    return tester
        .widget<Text>(find.byKey(Key('event-value-TankService-$eventName')))
        .data;
  }

  group('EventWidget', () {
    testWidgets(
      'connects to the service and event slugs, shows the formatted value, and exposes keys and semantics',
      (tester) async {
        final fakeService = FakeEventService();

        await tester.pumpWidget(eventWidget(makeEvent(name: 'levelEvent'), fakeService));

        expect(fakeService.initializedNamespace, 'tankservice');
        expect(fakeService.initializedEvent, 'levelevent');
        expect(fakeService.connected, isTrue);
        expect(find.byKey(const Key('event-TankService-levelEvent')), findsOneWidget);
        expect(shownValue(tester, 'levelEvent'), '-');

        fakeService.emitEvent(23.456);
        await tester.pump();

        expect(shownValue(tester, 'levelEvent'), '23.46');
        expect(find.bySemanticsLabel('TankService levelEvent: 23.46'), findsOneWidget);
      },
    );

    testWidgets('uses EventWidget.serviceFactory when no eventService is given', (tester) async {
      final created = <FakeEventService>[];
      EventWidget.serviceFactory = () {
        final svc = FakeEventService();
        created.add(svc);
        return svc;
      };

      await tester.pumpWidget(MaterialApp(
        home: Scaffold(
          body: EventWidget(
            serviceName: 'TankService',
            serviceSlug: 'tankservice',
            event: makeEvent(name: 'modeEvent'),
          ),
        ),
      ));

      expect(created.single.initializedEvent, 'modeevent');
    });

    testWidgets('shows raw values when the model sets no smoothing', (tester) async {
      final fakeService = FakeEventService();
      await tester.pumpWidget(eventWidget(makeEvent(), fakeService));
      final shown = <String?>[];

      for (final value in [10, 100, 64]) {
        fakeService.emitEvent(value);
        await tester.pump();
        shown.add(shownValue(tester, 'levelEvent'));
      }

      expect(shown, ['10', '100', '64']);
    });

    testWidgets('averages over the smoothing window from the model', (tester) async {
      final fakeService = FakeEventService();
      await tester.pumpWidget(eventWidget(makeEvent(smoothing: 3), fakeService));
      final shown = <String?>[];

      for (final value in [0, 30, 60, 90]) {
        fakeService.emitEvent(value);
        await tester.pump();
        shown.add(shownValue(tester, 'levelEvent'));
      }

      // The fourth sample pushes the first one out of the 3-sample window.
      expect(shown, ['0', '15', '30', '60']);
    });

    testWidgets('should reset the moving average when non-numeric or non-finite samples arrive', (tester) async {
      // given
      final fakeService = FakeEventService();
      await tester.pumpWidget(eventWidget(makeEvent(smoothing: 40), fakeService));
      final shown = <String?>[];
      const expected = ['40', '-', '-', '-', '60'];

      // when
      for (final value in [40, double.nan, double.infinity, null, 60]) {
        fakeService.emitEvent(value);
        await tester.pump();
        shown.add(shownValue(tester, 'levelEvent'));
      }

      // then
      expect(shown, expected);
    });

    testWidgets('appends the unit after the value, not before the first value', (tester) async {
      final fakeService = FakeEventService();
      await tester.pumpWidget(eventWidget(makeEvent(unit: 'bar', smoothing: 2), fakeService));

      expect(shownValue(tester, 'levelEvent'), '-');

      fakeService.emitEvent(1.5);
      await tester.pump();
      fakeService.emitEvent(2.0);
      await tester.pump();

      expect(shownValue(tester, 'levelEvent'), '1.75 bar');
      expect(find.bySemanticsLabel('TankService levelEvent: 1.75 bar'), findsOneWidget);
    });

    testWidgets('should show struct fields raw in definition order when a struct event arrives', (tester) async {
      // given
      final fakeService = FakeEventService();
      await tester.pumpWidget(eventWidget(
        makeEvent(name: 'fixEvent', fields: ['latitude', 'longitude', 'altitude', 'satellites']),
        fakeService,
      ));
      const expected = 'latitude: 52.2296756, longitude: 21.0122287, altitude: -, satellites: 7';

      // when
      fakeService.emitEvent([52.2296756, 21.0122287, null, 7]);
      await tester.pump();

      // then
      expect(shownValue(tester, 'fixEvent'), expected);
    });

    testWidgets('should show the value as received when a struct event has the wrong number of fields', (tester) async {
      // given
      final fakeService = FakeEventService();
      await tester.pumpWidget(eventWidget(
        makeEvent(name: 'fixEvent', fields: ['latitude', 'longitude', 'satellites']),
        fakeService,
      ));
      const expected = '[1, 2]';

      // when
      fakeService.emitEvent([1, 2]);
      await tester.pump();

      // then
      expect(shownValue(tester, 'fixEvent'), expected);
    });

    testWidgets('should average only samples after the outage when the connection drops and returns', (tester) async {
      // given
      final fakeService = FakeEventService();
      await tester.pumpWidget(eventWidget(makeEvent(smoothing: 3), fakeService));
      fakeService.emitConnectionState(true);
      fakeService.emitEvent(100);
      await tester.pump();
      const expected = '10';

      // when
      fakeService.emitConnectionState(false);
      fakeService.emitConnectionState(true);
      fakeService.emitEvent(10);
      await tester.pump();

      // then
      expect(shownValue(tester, 'levelEvent'), expected);
    });

    testWidgets('disposes its event service on unmount and ignores late callbacks', (tester) async {
      final fakeService = FakeEventService();
      await tester.pumpWidget(eventWidget(makeEvent(smoothing: 40), fakeService));

      await tester.pumpWidget(const MaterialApp(home: SizedBox.shrink()));
      expect(fakeService.disposeCount, 1);

      fakeService.emitLateEventAfterDispose(999);
      fakeService.emitLateConnectionStateAfterDispose(false);
      await tester.pump();
      expect(tester.takeException(), isNull);
    });

    testWidgets(
      'flags stale telemetry as offline on disconnect and clears it on reconnect',
      (tester) async {
        final fakeService = FakeEventService();
        await tester.pumpWidget(eventWidget(makeEvent(), fakeService));

        final valueFinder = find.byKey(const Key('event-value-TankService-levelEvent'));
        final offlineFinder = find.byKey(const Key('event-offline-TankService-levelEvent'));

        expect(offlineFinder, findsNothing);

        fakeService.emitConnectionState(true);
        fakeService.emitEvent(23.456);
        await tester.pump();
        expect(offlineFinder, findsNothing);
        expect(tester.widget<Text>(valueFinder).style?.color, Colors.black54);

        fakeService.emitConnectionState(false);
        await tester.pump();
        expect(offlineFinder, findsOneWidget);
        expect(find.byTooltip('Offline'), findsOneWidget);
        expect(tester.widget<Text>(valueFinder).data, '23.46');
        expect(tester.widget<Text>(valueFinder).style?.color, Colors.red.shade700);
        expect(tester.widget<Text>(valueFinder).style?.fontStyle, FontStyle.italic);
        expect(
          find.bySemanticsLabel('TankService levelEvent: 23.46 (offline)'),
          findsOneWidget,
        );

        fakeService.emitConnectionState(true);
        await tester.pump();
        expect(offlineFinder, findsNothing);
        expect(tester.widget<Text>(valueFinder).style?.fontStyle, FontStyle.normal);
        expect(find.bySemanticsLabel('TankService levelEvent: 23.46'), findsOneWidget);
      },
    );

    testWidgets('should show a long struct in full when it arrives', (tester) async {
      // given
      final fakeService = FakeEventService();
      await tester.pumpWidget(eventWidget(
        makeEvent(
          name: 'radioEvent',
          fields: ['frequency', 'bandwidth', 'spreadingFactor', 'codingRate', 'txPower', 'rssi', 'snr'],
        ),
        fakeService,
      ));
      const expected = (
        'frequency: 4660, bandwidth: 1281, spreadingFactor: 180, codingRate: 175, txPower: 90, rssi: 40, snr: 42',
        null,
        null,
      );

      // when
      fakeService.emitEvent([4660, 1281, 180, 175, 90, 40, 42]);
      await tester.pump();

      // then
      final text = tester.widget<Text>(find.byKey(const Key('event-value-TankService-radioEvent')));
      expect((text.data, text.maxLines, text.overflow), expected);
    });

    testWidgets('should shorten an array member when a struct event carries one', (tester) async {
      // given
      final fakeService = FakeEventService();
      await tester.pumpWidget(eventWidget(makeEvent(name: 'blobEvent', fields: ['length', 'data']), fakeService));
      const expected = 'length: 2, data: [9, 8, 0, 0, 0, 0, 0, 0, … (16 values)]';

      // when
      fakeService.emitEvent([2, [9, 8, for (var i = 0; i < 14; i++) 0]]);
      await tester.pump();

      // then
      expect(shownValue(tester, 'blobEvent'), expected);
    });
  });
}
