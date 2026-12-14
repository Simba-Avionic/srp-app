import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'base.dart';

class MethodRequestException implements Exception {
  final int statusCode;
  final bool sent;

  /// The backend's `error` text, with its `code` appended when it gave one.
  final String? error;

  /// The SOME/IP return code of an ECU error message (502 without `sent`).
  final String? returnCode;

  /// Optional machine-readable reason from the backend (e.g. `client_not_started`).
  final String? reason;

  const MethodRequestException(
    this.statusCode, {
    this.sent = false,
    this.error,
    this.returnCode,
    this.reason,
  });

  /// 503 with `reason == 'client_not_started'`: the local SOME/IP client failed to start.
  bool get clientNotStarted =>
      statusCode == 503 && reason == 'client_not_started';

  /// 503: the backend could not find the ECU and did not send the command.
  bool get notSent => statusCode == 503;

  /// 504: the command went out but the ECU did not confirm it.
  bool get sentNotConfirmed => statusCode == 504;

  /// 502 with `"sent": true`: the ECU confirmed, but its reply does not decode.
  bool get sentReplyUnreadable => statusCode == 502 && sent;

  /// 4xx: the backend or the ECU refused the command.
  bool get rejected => statusCode >= 400 && statusCode < 500;

  @override
  String toString() => 'Exception: Error: $statusCode${error == null ? '' : ': $error'}';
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
    required String serviceSlug,
    required String methodSlug,
    String? input,
    http.Client? client,
    Duration? timeout,
  }) async {
    final Uri url = Uri.parse(apiUrl('/$serviceSlug/$methodSlug'));
    final Map<String, dynamic> body = input == null ? {} : {methodSlug: input};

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
      throw _requestException(response);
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

  static MethodRequestException _requestException(http.Response response) {
    final Object? decoded;
    try {
      decoded = json.decode(response.body);
    } on FormatException {
      return MethodRequestException(response.statusCode);
    }
    if (decoded is! Map) {
      return MethodRequestException(response.statusCode);
    }
    final error = decoded['error'];
    final code = decoded['code'];
    final returnCode = decoded['return_code'];
    final reason = decoded['reason'];
    return MethodRequestException(
      response.statusCode,
      sent: decoded['sent'] == true,
      error: error == null ? null : (code == null ? '$error' : '$error ($code)'),
      returnCode: returnCode?.toString(),
      reason: reason is String ? reason : null,
    );
  }
}
