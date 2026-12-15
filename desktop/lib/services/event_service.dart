import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:socket_io_client/socket_io_client.dart' as io;
import 'package:desktop/services/base.dart';

typedef SocketFactory = io.Socket Function(
  String uri,
  Map<String, dynamic> options,
);

class EventService {
  final SocketFactory _socketFactory;
  final Duration _pollInterval;

  io.Socket? _socket;
  void Function(dynamic)? _eventCallback;
  void Function(bool connected)? _connectionCallback;
  String? _event;
  bool _disposed = false;
  int _pollGeneration = 0;

  EventService({
    SocketFactory? socketFactory,
    Duration pollInterval = const Duration(milliseconds: 100),
  })  : _socketFactory = socketFactory ?? ((uri, opts) => io.io(uri, opts)),
        _pollInterval = pollInterval;

  @visibleForTesting
  int get pollGeneration => _pollGeneration;

  void initializeSocket(String namespace, String event) {
    if (_disposed) {
      return;
    }

    _disposeSocket();
    _event = event;

    final options = io.OptionBuilder()
        .setTransports(['websocket'])
        .disableAutoConnect()
        .enableForceNew()
        .build();

    final socket = _socketFactory(apiUrl('/$namespace'), options);
    _socket = socket;

    socket.onConnect((_) {
      if (_disposed) {
        return;
      }
      if (kDebugMode) {
        debugPrint('Connected to server at $namespace');
      }
      _connectionCallback?.call(true);
      final generation = ++_pollGeneration;
      _requestEvent(generation);
    });

    socket.onDisconnect((_) {
      _pollGeneration++;
      if (_disposed) {
        return;
      }
      if (kDebugMode) {
        debugPrint('Disconnected from server at $namespace');
      }
      _connectionCallback?.call(false);
    });

    socket.on(event, (msg) {
      if (_disposed) {
        return;
      }
      if (kDebugMode) {
        debugPrint('Received $event response: $msg');
      }

      try {
        final responseData = msg is String ? jsonDecode(msg) : msg;
        if (responseData is Map && responseData.containsKey('response')) {
          _eventCallback?.call(responseData['response']);
        } else if (kDebugMode) {
          debugPrint(
            'Response data is not in the expected format: $responseData',
          );
        }
      } catch (e) {
        if (kDebugMode) {
          debugPrint('Error parsing $event response: $e');
        }
      }
    });

    socket.onConnectError((err) {
      if (_disposed) {
        return;
      }
      if (kDebugMode) {
        debugPrint('Connection error: $err');
      }
      // A backend that is down at page load never connects, so no disconnect would ever mark it offline.
      _connectionCallback?.call(false);
    });

    socket.onError((err) {
      if (kDebugMode) {
        debugPrint('Socket error: $err');
      }
    });
  }

  void connect() {
    if (_disposed) {
      return;
    }
    final socket = _socket;
    if (socket == null) {
      return;
    }
    if (socket.connected) {
      final generation = ++_pollGeneration;
      _requestEvent(generation);
    } else {
      socket.connect();
    }
  }

  void disconnect() {
    _pollGeneration++;
    _socket?.disconnect();
  }

  void dispose() {
    _disposed = true;
    _pollGeneration++;
    _eventCallback = null;
    _connectionCallback = null;
    _disposeSocket();
  }

  void _disposeSocket() {
    final socket = _socket;
    _socket = null;
    if (socket != null) {
      socket.clearListeners();
      socket.disconnect();
      socket.dispose();
    }
  }

  void onEventResponse(void Function(dynamic) callback) {
    _eventCallback = callback;
  }

  void onConnectionStateChanged(void Function(bool connected) callback) {
    _connectionCallback = callback;
  }

  Future<void> _requestEvent(int generation) async {
    while (!_disposed &&
        generation == _pollGeneration &&
        (_socket?.connected ?? false)) {
      await Future.delayed(_pollInterval);
      if (_disposed ||
          generation != _pollGeneration ||
          !(_socket?.connected ?? false)) {
        break;
      }
      if (_event != null) {
        _socket?.emit(_event!, 'Requesting event data');
      }
    }
  }
}
