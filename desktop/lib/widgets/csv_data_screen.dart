import 'dart:math' as math;
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:desktop/services/csv_download.dart';
import 'package:desktop/utils/format_utils.dart';

class CsvDataScreen extends StatelessWidget {
  static const double _minColumnWidth = 130.0;

  final List<List<dynamic>> csvRows;
  final VoidCallback? onDownloadCsv;

  const CsvDataScreen({
    super.key,
    required this.csvRows,
    this.onDownloadCsv,
  });

  @override
  Widget build(BuildContext context) {
    List<String> headers = [];
    List<List<dynamic>> data = [];
    int columnCount = 0;

    if (csvRows.isNotEmpty) {
      headers = csvRows[0].map((e) => formatDisplayValue(e)).toList();
      data = csvRows.skip(1).toList();
      columnCount = headers.length;
      for (final row in data) {
        if (row.length > columnCount) {
          columnCount = row.length;
        }
      }
      if (headers.length < columnCount) {
        headers = [
          ...headers,
          ...List<String>.filled(columnCount - headers.length, ''),
        ];
      }
    }

    return Scaffold(
      appBar: AppBar(
        title: const Text('Dane CSV'),
        backgroundColor: Theme.of(context).primaryColor,
        actions: [
          IconButton(
            key: const Key('csv-screen-download'),
            tooltip: 'Pobierz CSV',
            icon: const Icon(Icons.download),
            onPressed: () {
              try {
                if (onDownloadCsv != null) {
                  onDownloadCsv!();
                } else {
                  downloadCsvFile();
                }
              } catch (e) {
                ScaffoldMessenger.of(context).showSnackBar(
                  SnackBar(content: Text('Błąd pobierania: $e')),
                );
              }
            },
          ),
        ],
      ),
      body: Padding(
        padding: const EdgeInsets.all(8.0),
        child: Container(
          color: Colors.white,
          child: Column(
            children: [
              const SizedBox(height: 10),
              if (csvRows.isEmpty)
                const Center(child: Text("No data available in the CSV file."))
              else
                Expanded(
                  child: LayoutBuilder(
                    builder: (context, constraints) {
                      final tableWidth = math.max(
                        constraints.maxWidth,
                        columnCount * _minColumnWidth,
                      );
                      return SingleChildScrollView(
                        scrollDirection: Axis.horizontal,
                        child: SizedBox(
                          width: tableWidth,
                          height: constraints.maxHeight,
                          child: CustomScrollView(
                            key: const Key('csv-data-table'),
                            slivers: [
                              SliverPersistentHeader(
                                pinned: true,
                                delegate: _StickyHeaderDelegate(
                                  headers: headers,
                                ),
                              ),
                              SliverList(
                                delegate: SliverChildBuilderDelegate(
                                  (context, index) {
                                    return _buildDataRow(
                                      data[index],
                                      columnCount,
                                    );
                                  },
                                  childCount: data.length,
                                ),
                              ),
                            ],
                          ),
                        ),
                      );
                    },
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildDataRow(List<dynamic> row, int columnCount) {
    final normalizedCells = List<dynamic>.generate(
      columnCount,
      (index) => index < row.length ? row[index] : '',
    );

    return Container(
      decoration: BoxDecoration(
        border: Border(
          bottom: BorderSide(color: Colors.black.withValues(alpha: 0.1)),
        ),
      ),
      child: Row(
        children: normalizedCells.map((cell) {
          return Expanded(
            child: Container(
              padding: const EdgeInsets.all(8.0),
              decoration: BoxDecoration(
                border: Border(
                  right:
                      BorderSide(color: Colors.black.withValues(alpha: 0.1)),
                ),
              ),
              child: Text(
                formatDisplayValue(cell),
                style: const TextStyle(fontSize: 14),
                overflow: TextOverflow.ellipsis,
                maxLines: 2,
              ),
            ),
          );
        }).toList(),
      ),
    );
  }
}

class _StickyHeaderDelegate extends SliverPersistentHeaderDelegate {
  final List<String> headers;

  _StickyHeaderDelegate({required this.headers});

  @override
  double get maxExtent => 60.0;

  @override
  double get minExtent => 60.0;

  @override
  Widget build(
    BuildContext context,
    double shrinkOffset,
    bool overlapsContent,
  ) {
    return Container(
      color: Theme.of(context).primaryColor,
      child: Row(
        children: headers.map((header) {
          return Expanded(
            child: Container(
              alignment: Alignment.center,
              padding: const EdgeInsets.all(8.0),
              decoration: BoxDecoration(
                border: Border(
                  right:
                      BorderSide(color: Colors.black.withValues(alpha: 0.1)),
                ),
              ),
              child: Text(
                header,
                style: const TextStyle(
                  color: Colors.white,
                  fontWeight: FontWeight.bold,
                ),
                overflow: TextOverflow.ellipsis,
                maxLines: 2,
              ),
            ),
          );
        }).toList(),
      ),
    );
  }

  @override
  bool shouldRebuild(covariant _StickyHeaderDelegate oldDelegate) {
    return !listEquals(oldDelegate.headers, headers);
  }
}
