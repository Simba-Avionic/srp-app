import 'package:flutter/material.dart';
import 'package:desktop/services/event_service.dart';
import 'package:desktop/utils/format_utils.dart';
import 'package:desktop/utils/moving_average.dart';

class EventWidget extends StatefulWidget {
  final String eventName;
  final int eventId;
  final String namespace;
  final String? serviceName;
  final EventService? eventService;

  @visibleForTesting
  static EventService Function()? serviceFactory;

  const EventWidget({
    super.key,
    required this.eventName,
    required this.eventId,
    required this.namespace,
    this.serviceName,
    this.eventService,
  });

  @override
  State<EventWidget> createState() => _EventWidgetState();
}

class _EventWidgetState extends State<EventWidget> {
  late final EventService _eventService;
  String _eventValue = "-";
  MovingAverage? _movingAverage;
  bool _isConnected = false;
  bool _hasDisconnected = false;

  String get _serviceLabel => widget.serviceName ?? widget.namespace;

  bool get _isPressureEvent =>
      widget.eventName.toLowerCase().contains('pressevent');

  bool get _isOffline => _hasDisconnected && !_isConnected;

  @override
  void initState() {
    super.initState();
    _eventService =
        widget.eventService ?? EventWidget.serviceFactory?.call() ?? EventService();
    if (_isPressureEvent) {
      _movingAverage = MovingAverage(40);
    }
    _eventService.initializeSocket(
      widget.namespace,
      widget.eventName.toLowerCase(),
    );
    _eventService.onConnectionStateChanged((connected) {
      if (!mounted) {
        return;
      }
      setState(() {
        _isConnected = connected;
        if (!connected) {
          _hasDisconnected = true;
        }
      });
    });
    _eventService.onEventResponse((msg) {
      if (!mounted) {
        return;
      }
      setState(() {
        _eventValue = _formatEventValue(msg);
      });
    });
    _eventService.connect();
  }

  @override
  void dispose() {
    _eventService.dispose();
    super.dispose();
  }

  String _formatEventValue(dynamic msg) {
    if (_isPressureEvent) {
      final parsed = parseNumericValue(msg);
      if (parsed != null) {
        if (_movingAverage != null) {
          return formatDisplayValue(_movingAverage!.add(parsed));
        }
        return formatDisplayValue(parsed);
      }
    }
    return formatDisplayValue(msg);
  }

  @override
  Widget build(BuildContext context) {
    final serviceLabel = _serviceLabel;
    final eventName = widget.eventName;

    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
      child: Row(
        key: Key('event-$serviceLabel-$eventName'),
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Expanded(
            flex: 5,
            child: Text(
              eventName,
              style: const TextStyle(
                color: Colors.black87,
                fontSize: 12,
                fontWeight: FontWeight.w500,
              ),
            ),
          ),
          const SizedBox(width: 8),
          Expanded(
            flex: 4,
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Flexible(
                  child: Semantics(
                    label: _isOffline
                        ? '$serviceLabel $eventName: $_eventValue (offline)'
                        : '$serviceLabel $eventName: $_eventValue',
                    excludeSemantics: true,
                    child: Text(
                      _eventValue,
                      key: Key('event-value-$serviceLabel-$eventName'),
                      style: TextStyle(
                        color:
                            _isOffline ? Colors.red.shade700 : Colors.black54,
                        fontSize: 12,
                        fontStyle:
                            _isOffline ? FontStyle.italic : FontStyle.normal,
                      ),
                      overflow: TextOverflow.ellipsis,
                      maxLines: 2,
                    ),
                  ),
                ),
                if (_isOffline) ...[
                  const SizedBox(width: 4),
                  Tooltip(
                    key: Key('event-offline-$serviceLabel-$eventName'),
                    message: 'Offline',
                    child: Icon(
                      Icons.cloud_off,
                      size: 14,
                      color: Colors.red.shade700,
                    ),
                  ),
                ],
              ],
            ),
          ),
        ],
      ),
    );
  }
}
