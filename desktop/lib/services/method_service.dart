import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'base.dart';

class MethodService {
  @visibleForTesting
  static http.Client? httpClient;

  /// Optional client-side HTTP timeout. Defaults to `null` (disabled) so the UI
  /// never reports a premature client-only "Error" while the backend's unbounded
  /// `find_service()` still holds and fires queued commands when an ECU returns.
  /// Callers/tests may still pass an explicit `timeout` once backend timeouts exist.
  @visibleForTesting
  static Duration? defaultTimeout;

  static Future<Map<String, dynamic>> sendRequest({
    required String namespace,
    required String methodName,
    required String inType,
    String? input,
    http.Client? client,
    Duration? timeout,
  }) async {
    final Uri url = Uri.parse(
      apiUrl('/${namespace.toLowerCase()}/${methodName.toLowerCase()}'),
    );

    final Map<String, dynamic> body =
        inType != 'void' ? {methodName.toLowerCase(): input} : {};

    final effectiveClient = client ?? httpClient;
    final effectiveTimeout = timeout ?? defaultTimeout;

    final http.Response response;
    try {
      final requestFuture = effectiveClient != null
          ? effectiveClient.post(
              url,
              headers: {
                'Content-Type': 'application/json',
              },
              body: json.encode(body),
            )
          : http.post(
              url,
              headers: {
                'Content-Type': 'application/json',
              },
              body: json.encode(body),
            );
      response = effectiveTimeout != null
          ? await requestFuture.timeout(effectiveTimeout)
          : await requestFuture;
    } catch (e) {
      throw Exception('Request failed: $e');
    }

    if (response.statusCode != 200) {
      throw Exception('Error: ${response.statusCode}');
    }

    try {
      final decoded = json.decode(response.body);
      if (decoded is! Map<String, dynamic>) {
        throw const FormatException('Expected JSON object');
      }
      return decoded;
    } catch (e) {
      throw Exception('Invalid response: $e');
    }
  }
}
