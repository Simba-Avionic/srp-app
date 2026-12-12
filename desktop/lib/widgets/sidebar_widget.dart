import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:desktop/services/base.dart';
import 'package:desktop/services/csv_download.dart';

import 'csv_data_screen.dart';

class Sidebar extends StatefulWidget {
  final bool readOnly;
  final http.Client? httpClient;
  final VoidCallback? onDownloadCsv;

  @visibleForTesting
  static http.Client? defaultHttpClient;

  const Sidebar({
    super.key,
    this.readOnly = true,
    this.httpClient,
    this.onDownloadCsv,
  });

  @override
  State<Sidebar> createState() => _SidebarState();
}

class _SidebarState extends State<Sidebar> {
  bool _isLoadingCsv = false;

  Future<List<List<dynamic>>> _fetchCsvFileContent() async {
    final client = widget.httpClient ?? Sidebar.defaultHttpClient;
    final url = Uri.parse(apiUrl('/save/data'));
    final response =
        client != null ? await client.get(url) : await http.get(url);
    if (response.statusCode != 200) {
      throw Exception('HTTP ${response.statusCode}: ${response.body}');
    }
    final data = json.decode(response.body);
    if (data is! Map<String, dynamic>) {
      throw const FormatException('Invalid CSV response payload');
    }
    final rows = data['rows'];
    if (rows is List) {
      return rows.map((row) => List<dynamic>.from(row as List)).toList();
    }
    return [];
  }

  Future<void> _openCsvPreview() async {
    if (_isLoadingCsv) {
      return;
    }
    _isLoadingCsv = true;
    try {
      final csvRows = await _fetchCsvFileContent();
      if (!mounted) {
        return;
      }
      await Navigator.push(
        context,
        MaterialPageRoute(
          builder: (context) => CsvDataScreen(
            csvRows: csvRows,
            onDownloadCsv: widget.onDownloadCsv,
          ),
        ),
      );
    } catch (e) {
      if (kDebugMode) {
        debugPrint('Error loading CSV: $e');
      }
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('Błąd wczytywania CSV: $e')),
        );
      }
    } finally {
      _isLoadingCsv = false;
    }
  }

  @override
  Widget build(BuildContext context) {
    return Container(
      width: 250,
      decoration: BoxDecoration(
        color: Theme.of(context).primaryColor,
        boxShadow: [
          BoxShadow(
            color: Colors.black.withValues(alpha: 0.2),
            blurRadius: 10,
            offset: const Offset(0, 2),
          ),
        ],
      ),
      child: Material(
        type: MaterialType.transparency,
        child: ListView(
          padding: EdgeInsets.zero,
          children: [
            ListTile(
              key: const Key('sidebar-role'),
              leading: Icon(
                widget.readOnly ? Icons.visibility : Icons.admin_panel_settings,
                color: Colors.white,
                size: 35,
              ),
              title: Text(
                widget.readOnly ? 'Podgląd' : 'Admin',
                style: const TextStyle(color: Colors.white, fontSize: 24),
              ),
            ),
            const SizedBox(height: 10),
            ListTile(
              key: const Key('btn-preview-csv'),
              leading: const Icon(Icons.file_open, color: Colors.white),
              title: const Text('Podgląd CSV',
                  style: TextStyle(color: Colors.white)),
              onTap: _openCsvPreview,
            ),
            ListTile(
              key: const Key('btn-download-csv'),
              leading: const Icon(Icons.download, color: Colors.white),
              title: const Text('Pobierz CSV',
                  style: TextStyle(color: Colors.white)),
              onTap: () {
                try {
                  if (widget.onDownloadCsv != null) {
                    widget.onDownloadCsv!();
                  } else {
                    downloadCsvFile();
                  }
                } catch (e) {
                  if (context.mounted) {
                    ScaffoldMessenger.of(context).showSnackBar(
                      SnackBar(content: Text('Błąd pobierania: $e')),
                    );
                  }
                }
              },
            ),
          ],
        ),
      ),
    );
  }
}
