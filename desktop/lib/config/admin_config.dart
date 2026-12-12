import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;

class AdminConfig {
  static String? _password;
  static bool _loaded = false;
  static Future<void>? _pendingLoad;

  @visibleForTesting
  static http.Client? httpClient;

  static Future<void> load({http.Client? client}) {
    if (_loaded) {
      return Future.value();
    }
    final inFlight = _pendingLoad;
    if (inFlight != null) {
      return inFlight;
    }

    var finished = false;
    late final Future<void> future;
    future = _fetchConfig(
      client: client,
      onFinally: () {
        finished = true;
        if (identical(_pendingLoad, future)) {
          _pendingLoad = null;
        }
      },
    );
    if (!finished) {
      _pendingLoad = future;
    }
    return future;
  }

  static Future<void> _fetchConfig({
    http.Client? client,
    required VoidCallback onFinally,
  }) async {
    try {
      final Uri configUri =
          (Uri.base.scheme == 'http' || Uri.base.scheme == 'https')
              ? Uri.parse('${Uri.base.origin}/config.json')
              : Uri.parse('http://localhost/config.json');
      final effectiveClient = client ?? httpClient;
      final response = effectiveClient != null
          ? await effectiveClient.get(configUri)
          : await http.get(configUri);
      if (response.statusCode == 200) {
        final decoded = json.decode(response.body);
        if (decoded is Map<String, dynamic>) {
          final fromFile = decoded['adminPassword'];
          _password = (fromFile is String && fromFile.isNotEmpty)
              ? fromFile
              : 'srp-admin';
          _loaded = true;
          return;
        }
      }
      // Transient failure (non-200 status or invalid JSON):
      // fall back to 'srp-admin' for this attempt without latching _loaded = true,
      // so subsequent attempts retry /config.json once the backend is reachable.
      _password = 'srp-admin';
    } catch (_) {
      // Transient failure (network error or malformed JSON):
      // fall back to 'srp-admin' for this attempt without latching _loaded = true.
      _password = 'srp-admin';
    } finally {
      onFinally();
    }
  }

  static String get password => _password ?? 'srp-admin';

  @visibleForTesting
  static void resetForTest({String? password}) {
    _password = password;
    _loaded = password != null;
    _pendingLoad = null;
    httpClient = null;
  }
}
