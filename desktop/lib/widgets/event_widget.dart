import 'package:flutter/material.dart';
import 'package:desktop/data/system_model.dart';
import 'package:desktop/services/event_service.dart';
import 'package:desktop/utils/format_utils.dart';
import 'package:desktop/utils/moving_average.dart';

class EventWidget extends StatefulWidget {
  final String serviceName;
  final String serviceSlug;
  final EventDef event;
  final EventService? eventService;

  @visibleForTesting
  static EventService Function()? serviceFactory;

  const EventWidget({
    super.key,
    required this.serviceName,
    required this.serviceSlug,
    required this.event,
    this.eventService,
  });

  @override
  State<EventWidget> createState() => _EventWidgetState();
}

class _EventWidgetState extends State<EventWidget> {
  static const _noValue = '-';

  late final EventService _eventService;
  String _eventValue = _noValue;
  MovingAverage? _movingAverage;
  bool _isConnected = false;
  bool _hasDisconnected = false;

  bool get _isOffline => _hasDisconnected && !_isConnected;

  @override
  void initState() {
    super.initState();
    _eventService = widget.eventService ??
        EventWidget.serviceFactory?.call() ??
        EventService();
    _resetMovingAverage();
    _eventService.initializeSocket(widget.serviceSlug, widget.event.slug);
    _eventService.onConnectionStateChanged((connected) {
      if (!mounted) {
        return;
      }
      setState(() {
        _isConnected = connected;
        if (!connected) {
          _hasDisconnected = true;
          _resetMovingAverage();
        }
      });
    });
    _eventService.onEventResponse((msg) {
      if (!mounted) {
        return;
      }
      setState(() {
        _eventValue = _withUnit(_formatEventValue(msg));
      });
    });
    _eventService.connect();
  }

  /// Samples from before an outage must not blend into the first values after it.
  void _resetMovingAverage() {
    final smoothing = widget.event.smoothing;
    _movingAverage = smoothing == null ? null : MovingAverage(smoothing);
  }

  @override
  void dispose() {
    _eventService.dispose();
    super.dispose();
  }

  String _formatEventValue(String msg) {
    final fields = widget.event.fields;
    if (fields != null) {
      return _formatStruct(msg, fields);
    }
    final movingAverage = _movingAverage;
    if (movingAverage != null) {
      final parsed = parseNumericValue(msg);
      if (parsed != null) {
        return formatDisplayValue(movingAverage.add(parsed));
      }
    }
    return formatDisplayValue(msg);
  }

  /// The backend sends a struct as a list of field values in definition order,
  /// which reaches us as `[a, b, c]`. Anything else is shown as received.
  /// Field values are shown raw: rounding would hide precision that matters,
  /// such as GPS coordinates.
  static String _formatStruct(String msg, List<String> fields) {
    final trimmed = msg.trim();
    if (!trimmed.startsWith('[') || !trimmed.endsWith(']')) {
      return formatDisplayValue(msg);
    }
    final values = trimmed.substring(1, trimmed.length - 1).split(',');
    if (values.length != fields.length) {
      return formatDisplayValue(msg);
    }
    return [
      for (var i = 0; i < fields.length; i++)
        '${fields[i]}: ${_rawField(values[i])}',
    ].join(', ');
  }

  static String _rawField(String value) {
    final trimmed = value.trim();
    return trimmed == 'null' ? _noValue : trimmed;
  }

  String _withUnit(String value) {
    final unit = widget.event.unit;
    if (unit == null || value == _noValue) {
      return value;
    }
    return '$value $unit';
  }

  @override
  Widget build(BuildContext context) {
    final serviceName = widget.serviceName;
    final eventName = widget.event.name;

    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
      child: Row(
        key: Key('event-$serviceName-$eventName'),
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
                        ? '$serviceName $eventName: $_eventValue (offline)'
                        : '$serviceName $eventName: $_eventValue',
                    excludeSemantics: true,
                    child: Text(
                      _eventValue,
                      key: Key('event-value-$serviceName-$eventName'),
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
                    key: Key('event-offline-$serviceName-$eventName'),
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
