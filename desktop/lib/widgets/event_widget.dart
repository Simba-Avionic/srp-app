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
    final smoothing = widget.event.smoothing;
    _movingAverage = smoothing == null ? null : MovingAverage(smoothing);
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
    _eventService.onEventResponse((value) {
      if (!mounted) {
        return;
      }
      setState(() {
        _eventValue = _withUnit(_formatEventValue(value));
      });
    });
    _eventService.connect();
  }

  /// Samples from before an outage or telemetry fault must not blend into
  /// the first values after it.
  void _resetMovingAverage() {
    _movingAverage?.reset();
  }

  @override
  void dispose() {
    _eventService.dispose();
    super.dispose();
  }

  /// The backend sends a struct as a list of field values in definition order.
  /// Field values are shown raw: rounding would hide precision that matters,
  /// such as GPS coordinates. Anything else is shown as received.
  String _formatEventValue(dynamic value) {
    final fields = widget.event.fields;
    if (fields != null) {
      if (value is List && value.length == fields.length) {
        return [
          for (var i = 0; i < fields.length; i++)
            '${fields[i]}: ${value[i] ?? _noValue}',
        ].join(', ');
      }
      return formatDisplayValue(value);
    }
    final movingAverage = _movingAverage;
    if (movingAverage != null) {
      final parsed = parseNumericValue(value);
      if (parsed != null) {
        return formatDisplayValue(movingAverage.add(parsed));
      }
      movingAverage.reset();
    }
    return formatDisplayValue(value);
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
    final isStruct = widget.event.fields != null;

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
                      overflow: isStruct ? null : TextOverflow.ellipsis,
                      maxLines: isStruct ? null : 2,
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
