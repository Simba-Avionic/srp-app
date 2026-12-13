import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'base.dart';

class MethodRequestException implements Exception {
  final int statusCode;
  final bool sent;

  const MethodRequestException(this.statusCode, {this.sent = false});

  /// 503: the backend could not find the ECU and did not send the command.
  bool get notSent => statusCode == 503;

  /// 504: the command went out but the ECU did not confirm it.
  bool get sentNotConfirmed => statusCode == 504;

  /// 502 with `"sent": true`: the ECU confirmed, but its reply does not decode.
  bool get sentReplyUnreadable => statusCode == 502 && sent;

  @override
  String toString() => 'Exception: Error: $statusCode';
}

class MethodService {
  @visibleForTesting
  static http.Client? httpClient;

  /// Optional client-side HTTP timeout, off by default: the backend itself answers
  /// 503 (not sent) or 504 (sent, not confirmed) within a few seconds, and a
  /// client-only timeout could not tell the operator which of the two happened.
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
      throw MethodRequestException(
        response.statusCode,
        sent: _bodySaysSent(response.body),
      );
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

  static bool _bodySaysSent(String body) {
    try {
      final decoded = json.decode(body);
      return decoded is Map && decoded['sent'] == true;
    } on FormatException {
      return false;
    }
  }
}
