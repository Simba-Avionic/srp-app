import 'package:desktop/services/event_service.dart';

class FakeEventService extends EventService {
  String? initializedNamespace;
  String? initializedEvent;
  bool connected = false;
  bool disconnected = false;
  bool disposed = false;
  int disposeCount = 0;
  void Function(dynamic)? _callback;
  void Function(dynamic)? lastRegisteredCallback;
  void Function(bool)? _connectionCallback;
  void Function(bool)? lastRegisteredConnectionCallback;

  @override
  void initializeSocket(String namespace, String event) {
    initializedNamespace = namespace;
    initializedEvent = event;
  }

  @override
  void connect() {
    connected = true;
  }

  @override
  void disconnect() {
    disconnected = true;
    connected = false;
  }

  @override
  void dispose() {
    disposed = true;
    connected = false;
    disposeCount++;
    _callback = null;
    _connectionCallback = null;
  }

  @override
  void onEventResponse(void Function(dynamic) callback) {
    _callback = callback;
    lastRegisteredCallback = callback;
  }

  @override
  void onConnectionStateChanged(void Function(bool connected) callback) {
    _connectionCallback = callback;
    lastRegisteredConnectionCallback = callback;
  }

  void emitEvent(dynamic value) {
    _callback?.call(value);
  }

  void emitConnectionState(bool isConnected) {
    connected = isConnected;
    disconnected = !isConnected;
    _connectionCallback?.call(isConnected);
  }

  /// Invokes the last callback registered by [EventWidget] even after
  /// [dispose] has been called, genuinely exercising the widget's `!mounted`
  /// guard against late asynchronous callbacks.
  void emitLateEventAfterDispose(dynamic value) {
    lastRegisteredCallback?.call(value);
  }

  /// Invokes the last connection-state callback registered by [EventWidget]
  /// even after [dispose], exercising the widget's `!mounted` guard.
  void emitLateConnectionStateAfterDispose(bool isConnected) {
    lastRegisteredConnectionCallback?.call(isConnected);
  }
}
