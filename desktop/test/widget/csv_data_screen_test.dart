import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:desktop/widgets/csv_data_screen.dart';

import '../helpers/test_reset.dart';

void main() {
  setUp(() {
    resetAllAppTestState();
  });

  tearDown(() {
    resetAllAppTestState();
  });

  group('CsvDataScreen', () {
    testWidgets('empty CSV shows empty state message and hides table',
        (tester) async {
      await tester.pumpWidget(const MaterialApp(
        home: CsvDataScreen(csvRows: []),
      ));

      expect(find.text('Dane CSV'), findsOneWidget);
      expect(find.text('No data available in the CSV file.'), findsOneWidget);
      expect(find.byKey(const Key('csv-data-table')), findsNothing);
    });

    testWidgets('populated CSV renders headers and formatted data rows',
        (tester) async {
      await tester.pumpWidget(const MaterialApp(
        home: CsvDataScreen(
          csvRows: [
            ['Time', 'Temp', 'Press'],
            ['12:00:00', 21.556, 100.0],
            ['12:00:01', null, '45.678'],
          ],
        ),
      ));

      expect(find.byKey(const Key('csv-data-table')), findsOneWidget);
      expect(find.text('Time'), findsOneWidget);
      expect(find.text('Temp'), findsOneWidget);
      expect(find.text('Press'), findsOneWidget);

      expect(find.text('12:00:00'), findsOneWidget);
      expect(find.text('21.56'), findsOneWidget);
      expect(find.text('100'), findsOneWidget);

      expect(find.text('12:00:01'), findsOneWidget);
      expect(find.text('-'), findsOneWidget);
      expect(find.text('45.68'), findsOneWidget);
    });

    testWidgets('header-only CSV (1 row, 0 data rows) renders headers cleanly',
        (tester) async {
      await tester.pumpWidget(const MaterialApp(
        home: CsvDataScreen(
          csvRows: [
            ['timestamp', 'envapp_newtempevent_1'],
          ],
        ),
      ));

      expect(find.byKey(const Key('csv-data-table')), findsOneWidget);
      expect(find.text('timestamp'), findsOneWidget);
      expect(find.text('envapp_newtempevent_1'), findsOneWidget);
      expect(find.text('No data available in the CSV file.'), findsNothing);
    });

    testWidgets(
        'handles non-string header cells and ragged rows without TypeError or overflow',
        (tester) async {
      await tester.pumpWidget(const MaterialApp(
        home: CsvDataScreen(
          csvRows: [
            [123, null, 45.678], // non-string headers!
            ['short-row'], // shorter than header
            ['a', 'b', 'c', 'extra-cell'], // longer than header
          ],
        ),
      ));

      expect(tester.takeException(), isNull);
      expect(find.text('123'), findsOneWidget);
      expect(find.text('-'), findsOneWidget);
      expect(find.text('45.68'), findsOneWidget);
      expect(find.text('short-row'), findsOneWidget);
      expect(find.text('extra-cell'), findsOneWidget);
    });

    testWidgets(
        'wide 60+ column CSV renders horizontally scrollable without RenderFlex overflow and updates headers on rebuild',
        (tester) async {
      final wideHeaders = List<String>.generate(65, (i) => 'telemetry_col_$i');
      final wideRow = List<dynamic>.generate(65, (i) => i * 1.25);

      await tester.pumpWidget(MaterialApp(
        home: CsvDataScreen(csvRows: [wideHeaders, wideRow]),
      ));
      await tester.pumpAndSettle();

      expect(tester.takeException(), isNull);
      expect(find.text('telemetry_col_0'), findsOneWidget);

      // Rebuild with updated headers -> _StickyHeaderDelegate.shouldRebuild updates cleanly
      await tester.pumpWidget(const MaterialApp(
        home: CsvDataScreen(
          csvRows: [
            ['updated_header_a', 'updated_header_b'],
            ['val_a', 'val_b'],
          ],
        ),
      ));
      await tester.pumpAndSettle();

      expect(find.text('updated_header_a'), findsOneWidget);
      expect(find.text('updated_header_b'), findsOneWidget);
      expect(find.text('telemetry_col_0'), findsNothing);
    });

    testWidgets('download icon triggers onDownloadCsv callback',
        (tester) async {
      int downloadCount = 0;

      await tester.pumpWidget(MaterialApp(
        home: CsvDataScreen(
          csvRows: const [
            ['Col1'],
            ['Val1'],
          ],
          onDownloadCsv: () => downloadCount++,
        ),
      ));

      final downloadIcon = find.byKey(const Key('csv-screen-download'));
      expect(downloadIcon, findsOneWidget);

      await tester.tap(downloadIcon);
      await tester.pump();

      expect(downloadCount, 1);
    });

    testWidgets(
        'shows Błąd pobierania SnackBar when onDownloadCsv throws or when default VM stub throws UnsupportedError',
        (tester) async {
      // 1. Throwing onDownloadCsv callback
      await tester.pumpWidget(MaterialApp(
        home: CsvDataScreen(
          csvRows: const [
            ['Col1'],
            ['Val1'],
          ],
          onDownloadCsv: () => throw Exception('Disk full'),
        ),
      ));

      await tester.tap(find.byKey(const Key('csv-screen-download')));
      await tester.pump();
      expect(find.textContaining('Błąd pobierania:'), findsOneWidget);
      expect(find.textContaining('Disk full'), findsOneWidget);

      // 2. Null onDownloadCsv on VM triggers downloadCsvFile() stub -> caught SnackBar
      await tester.pumpWidget(const MaterialApp(
        home: CsvDataScreen(
          csvRows: [
            ['Col1'],
            ['Val1'],
          ],
        ),
      ));

      await tester.tap(find.byKey(const Key('csv-screen-download')));
      await tester.pump();
      expect(find.textContaining('Błąd pobierania:'), findsOneWidget);
    });
  });
}
