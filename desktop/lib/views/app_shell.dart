import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:desktop/services/admin_session.dart';
import 'package:desktop/services/base.dart';
import 'package:desktop/views/home.dart';
import 'package:desktop/widgets/sidebar_widget.dart';

class AppShell extends StatefulWidget {
  final bool readOnly;
  final http.Client? httpClient;
  final VoidCallback? onDownloadCsv;

  @visibleForTesting
  static http.Client? defaultHttpClient;

  const AppShell({
    super.key,
    required this.readOnly,
    this.httpClient,
    this.onDownloadCsv,
  });

  @override
  State<AppShell> createState() => _AppShellState();
}

class _AppShellState extends State<AppShell> {
  bool isSaving = false;
  bool _isTogglingSave = false;

  http.Client? get _client => widget.httpClient ?? AppShell.defaultHttpClient;

  Future<http.Response> _get(Uri url) {
    final client = _client;
    return client != null ? client.get(url) : http.get(url);
  }

  Future<http.Response> _post(
    Uri url, {
    Map<String, String>? headers,
    Object? body,
  }) {
    final client = _client;
    return client != null
        ? client.post(url, headers: headers, body: body)
        : http.post(url, headers: headers, body: body);
  }

  @override
  void initState() {
    super.initState();
    if (!widget.readOnly) {
      _syncSaveStatus();
    }
  }

  Future<void> _syncSaveStatus() async {
    try {
      final response = await _get(Uri.parse(apiUrl('/save/status')));
      if (response.statusCode == 200) {
        final data = json.decode(response.body) as Map<String, dynamic>;
        if (mounted) {
          setState(() {
            isSaving = data['collecting'] == true || data['task_running'] == true;
          });
        }
      }
    } catch (_) {}
  }

  Future<void> toggleSaving() async {
    if (_isTogglingSave) {
      return;
    }
    _isTogglingSave = true;
    try {
      if (isSaving) {
        final confirmStop = await showDialog<bool>(
          context: context,
          builder: (context) {
            return AlertDialog(
              title: const Text('Zatrzymać zapis danych?'),
              content: const Text('Czy na pewno chcesz zatrzymać zapis danych?'),
              actions: [
                TextButton(
                  key: const Key('csv-stop-confirm'),
                  onPressed: () => Navigator.of(context).pop(true),
                  child: const Text('Tak', style: TextStyle(color: Colors.red)),
                ),
                TextButton(
                  key: const Key('csv-stop-cancel'),
                  onPressed: () => Navigator.of(context).pop(false),
                  child: const Text('Nie', style: TextStyle(color: Colors.green)),
                ),
              ],
            );
          },
        );

        if (confirmStop != true || !mounted) {
          return;
        }

        try {
          final response = await _post(
            Uri.parse(apiUrl('/save/stop')),
            headers: {'Content-Type': 'application/json'},
            body: json.encode({}),
          );
          if (!mounted) {
            return;
          }
          if (response.statusCode == 200) {
            setState(() => isSaving = false);
          } else {
            ScaffoldMessenger.of(context).showSnackBar(
              SnackBar(
                content: Text(
                  'Błąd zatrzymywania zapisu (${response.statusCode}): ${response.body}',
                ),
              ),
            );
          }
        } catch (e) {
          if (mounted) {
            ScaffoldMessenger.of(context).showSnackBar(
              SnackBar(content: Text('Błąd zatrzymywania zapisu: $e')),
            );
          }
        }
        return;
      }

      try {
        final response = await _post(
          Uri.parse(apiUrl('/save/start')),
          headers: {'Content-Type': 'application/json'},
          body: json.encode({}),
        );
        if (!mounted) {
          return;
        }
        if (response.statusCode == 200) {
          final data = json.decode(response.body) as Map<String, dynamic>;
          final status = data['status'] as String? ?? '';
          setState(() {
            isSaving = status == 'Started collecting data' ||
                status == 'Already collecting data';
          });
          if (status == 'Already collecting data') {
            ScaffoldMessenger.of(context).showSnackBar(
              const SnackBar(content: Text('Zapis już trwa w tle')),
            );
          }
        } else {
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(
              content: Text(
                'Błąd uruchamiania zapisu (${response.statusCode}): ${response.body}',
              ),
            ),
          );
        }
      } catch (e) {
        if (mounted) {
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(content: Text('Błąd uruchamiania zapisu: $e')),
          );
        }
      }
    } finally {
      _isTogglingSave = false;
    }
  }

  void _logout() {
    AdminSession.logout();
    Navigator.of(context).pushNamedAndRemoveUntil('/', (route) => false);
  }

  @override
  Widget build(BuildContext context) {
    final isAdmin = !widget.readOnly;

    return Scaffold(
      appBar: AppBar(
        automaticallyImplyLeading: false,
        centerTitle: true,
        title: Text(
          isAdmin ? 'SRP-APP (Admin)' : 'SRP-APP (Podgląd)',
          key: const Key('app-bar-title'),
          style: const TextStyle(color: Colors.white, fontSize: 24),
        ),
        actions: [
          if (isAdmin)
            IconButton(
              key: const Key('auth-toggle-button'),
              tooltip: 'Wyloguj z trybu Admin',
              onPressed: _logout,
              icon: const Icon(Icons.logout),
            )
          else
            IconButton(
              key: const Key('auth-toggle-button'),
              tooltip: 'Zaloguj jako Admin',
              onPressed: () => Navigator.of(context)
                  .pushNamedAndRemoveUntil('/admin', (route) => false),
              icon: const Icon(Icons.admin_panel_settings),
            ),
        ],
      ),
      body: SizedBox(
        width: MediaQuery.of(context).size.width,
        child: Row(
          children: [
            SizedBox(
              width: 250,
              child: Sidebar(
                readOnly: widget.readOnly,
                httpClient: widget.httpClient,
                onDownloadCsv: widget.onDownloadCsv,
              ),
            ),
            Expanded(
              child: Align(
                alignment: Alignment.topCenter,
                child: SingleChildScrollView(
                  child: Home(readOnly: widget.readOnly),
                ),
              ),
            ),
          ],
        ),
      ),
      floatingActionButton: isAdmin
          ? FloatingActionButton.extended(
              key: const Key('csv-recording-fab'),
              onPressed: toggleSaving,
              label: Text(
                isSaving ? 'Zatrzymaj zapis' : 'Zapisz dane',
                style: const TextStyle(color: Colors.white),
              ),
              icon: Icon(
                isSaving ? Icons.stop : Icons.save,
                color: Colors.white,
              ),
              backgroundColor: Theme.of(context).colorScheme.secondary,
            )
          : null,
    );
  }
}
