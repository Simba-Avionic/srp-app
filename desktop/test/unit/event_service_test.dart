import 'dart:convert';
import 'package:flutter_test/flutter_test.dart';
import 'package:socket_io_client/socket_io_client.dart' as sio;
import 'package:socket_io_client/src/manager.dart' as io_manager;
import 'package:desktop/services/event_service.dart';

class _FakeManager implements io_manager.Manager {
  final Map<String, List<dynamic Function(dynamic)>> listeners = {};

  @override
  Function() on(String event, dynamic Function(dynamic) handler) {
    listeners.putIfAbsent(event, () => []).add(handler);
    return () => listeners[event]?.remove(handler);
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => null;
}

class _FakeSocket implements sio.Socket {
  final _FakeManager _manager = _FakeManager();
  final Map<String, List<dynamic Function(dynamic)>> listeners = {};
  final List<(String, dynamic)> emitted = [];

  @override
  bool connected = false;

  int connectCalls = 0;
  int disconnectCalls = 0;
  int disposeCalls = 0;
  int clearListenersCalls = 0;

  @override
  io_manager.Manager get io => _manager;

  @override
  Function() on(String event, dynamic Function(dynamic) handler) {
    listeners.putIfAbsent(event, () => []).add(handler);
    return () => listeners[event]?.remove(handler);
  }

  @override
  sio.Socket connect() {
    connectCalls++;
    connected = true;
    trigger('connect', null);
    return this;
  }

  @override
  sio.Socket disconnect() {
    disconnectCalls++;
    final wasConnected = connected;
    connected = false;
    if (wasConnected) {
      trigger('disconnect', 'io client disconnect');
    }
    return this;
  }

  @override
  void dispose() {
    disposeCalls++;
    connected = false;
  }

  @override
  void clearListeners() {
    clearListenersCalls++;
    listeners.clear();
  }

  @override
  void emit(String event, [dynamic data]) {
    emitted.add((event, data));
  }

  void trigger(String event, dynamic payload) {
    final handlers = List<dynamic Function(dynamic)>.from(
      listeners[event] ?? const [],
    );
    for (final handler in handlers) {
      handler(payload);
    }
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => null;
}

void main() {
  group('EventService', () {
    test('reports offline when the backend cannot be reached at page load',
        () {
      late _FakeSocket fakeSocket;
      final states = <bool>[];
      final service = EventService(
        socketFactory: (uri, opts) {
          fakeSocket = _FakeSocket();
          return fakeSocket;
        },
      );
      service.onConnectionStateChanged(states.add);
      service.initializeSocket('envapp', 'newtempevent_1');

      fakeSocket.trigger('connect_error', 'Connection refused');

      expect(states, [false]);
      service.dispose();
    });

    test(
        'configures websocket + disableAutoConnect + forceNew and registers listeners before connect',
        () {
      String? capturedUri;
      Map<String, dynamic>? capturedOpts;
      late _FakeSocket fakeSocket;

      final service = EventService(
        pollInterval: const Duration(milliseconds: 10),
        socketFactory: (uri, opts) {
          capturedUri = uri;
          capturedOpts = opts;
          fakeSocket = _FakeSocket();
          return fakeSocket;
        },
      );

      service.initializeSocket('envapp', 'newtempevent_1');

      expect(capturedUri, 'http://localhost:5000/envapp');
      expect(capturedOpts?['transports'], ['websocket']);
      expect(capturedOpts?['autoConnect'], isFalse);
      expect(capturedOpts?['forceNew'], isTrue);
      // Listeners registered BEFORE connect() is ever invoked
      expect(fakeSocket.connectCalls, 0);
      expect(fakeSocket.listeners['connect'], isNotEmpty);
      expect(fakeSocket.listeners['disconnect'], isNotEmpty);
      expect(fakeSocket.listeners['newtempevent_1'], isNotEmpty);

      service.connect();
      expect(fakeSocket.connectCalls, 1);

      service.dispose();
    });

    test(
        'parses String JSON, Map<String, dynamic>, Map<dynamic, dynamic>, null, and ignores malformed payloads',
        () {
      late _FakeSocket fakeSocket;
      final received = <dynamic>[];

      final service = EventService(
        pollInterval: const Duration(milliseconds: 50),
        socketFactory: (uri, opts) {
          fakeSocket = _FakeSocket();
          return fakeSocket;
        },
      );

      service.initializeSocket('envapp', 'newtempevent_1');
      service.onEventResponse(received.add);

      // 1. String JSON payload
      fakeSocket.trigger(
        'newtempevent_1',
        json.encode({'event_name': 'newtempevent_1', 'response': 23.5}),
      );
      // 2. Map<String, dynamic> payload
      fakeSocket.trigger(
        'newtempevent_1',
        <String, dynamic>{'event_name': 'newtempevent_1', 'response': 42},
      );
      // 3. Map<dynamic, dynamic> payload (real Socket.IO Dart decode shape)
      fakeSocket.trigger(
        'newtempevent_1',
        <dynamic, dynamic>{'event_name': 'newtempevent_1', 'response': 99.1},
      );
      // 4. response == null is passed on as null
      fakeSocket.trigger(
        'newtempevent_1',
        <String, dynamic>{'event_name': 'newtempevent_1', 'response': null},
      );
      // 5. Missing 'response' key -> ignored
      fakeSocket.trigger(
        'newtempevent_1',
        <String, dynamic>{'unexpected': 123},
      );
      // 6. Malformed JSON string -> ignored without throwing
      fakeSocket.trigger('newtempevent_1', '{not-valid-json');

      expect(received, [23.5, 42, 99.1, null]);

      service.dispose();
    });

    test(
        'reconnect does NOT spawn duplicate concurrent polling loops (pollGeneration guard)',
        () async {
      late _FakeSocket fakeSocket;
      final connectionStates = <bool>[];

      final service = EventService(
        pollInterval: const Duration(milliseconds: 20),
        socketFactory: (uri, opts) {
          fakeSocket = _FakeSocket();
          return fakeSocket;
        },
      );

      service.onConnectionStateChanged(connectionStates.add);
      service.initializeSocket('engineservice', 'currentmode');
      service.connect();

      // Simulate 5 rapid reconnect flaps without disposing
      for (int i = 0; i < 5; i++) {
        fakeSocket.trigger('connect', null);
      }

      // Wait ~70ms with 20ms poll interval: a single loop emits ~3 times;
      // 6 duplicate loops would emit ~18+ times!
      await Future<void>.delayed(const Duration(milliseconds: 70));
      final emitCount = fakeSocket.emitted.length;
      expect(emitCount, greaterThanOrEqualTo(2));
      expect(emitCount, lessThanOrEqualTo(5));

      service.dispose();
      final countAtDispose = fakeSocket.emitted.length;
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(fakeSocket.emitted.length, countAtDispose);
    });

    test(
        'disconnect() stops polling without permanently disposing, allowing reconnect via connect()',
        () async {
      late _FakeSocket fakeSocket;
      final connectionStates = <bool>[];

      final service = EventService(
        pollInterval: const Duration(milliseconds: 15),
        socketFactory: (uri, opts) {
          fakeSocket = _FakeSocket();
          return fakeSocket;
        },
      );

      service.onConnectionStateChanged(connectionStates.add);
      service.initializeSocket('servoservice', 'newoxidizermainvalveevent');
      service.connect();

      await Future<void>.delayed(const Duration(milliseconds: 40));
      expect(fakeSocket.emitted, isNotEmpty);

      // Disconnect stops polling cleanly
      service.disconnect();
      final countAfterDisconnect = fakeSocket.emitted.length;
      await Future<void>.delayed(const Duration(milliseconds: 45));
      expect(fakeSocket.emitted.length, countAfterDisconnect);

      // Reconnecting resumes polling because disconnect() did NOT set _disposed
      service.connect();
      await Future<void>.delayed(const Duration(milliseconds: 40));
      expect(fakeSocket.emitted.length, greaterThan(countAfterDisconnect));
      expect(connectionStates, [true, false, true]);

      service.dispose();
      expect(fakeSocket.clearListenersCalls, 1);
      expect(fakeSocket.disposeCalls, 1);
    });

    test('re-initializing socket disposes the previous socket cleanly', () {
      final createdSockets = <_FakeSocket>[];
      final service = EventService(
        pollInterval: const Duration(milliseconds: 50),
        socketFactory: (uri, opts) {
          final s = _FakeSocket();
          createdSockets.add(s);
          return s;
        },
      );

      service.initializeSocket('envapp', 'newtempevent_1');
      service.initializeSocket('envapp', 'newtempevent_2');

      expect(createdSockets.length, 2);
      expect(createdSockets[0].disposeCalls, 1);
      expect(createdSockets[0].clearListenersCalls, 1);
      expect(createdSockets[1].disposeCalls, 0);

      service.dispose();
      expect(createdSockets[1].disposeCalls, 1);
    });
  });
}
