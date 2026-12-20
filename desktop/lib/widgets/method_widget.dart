import 'dart:async';

import 'package:flutter/gestures.dart' show kDoubleTapTimeout;
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:desktop/data/system_model.dart';
import 'package:desktop/services/method_service.dart';
import 'package:desktop/utils/format_utils.dart';

class MethodWidget extends StatefulWidget {
  final String serviceName;
  final String serviceSlug;
  final MethodDef method;
  final http.Client? httpClient;

  const MethodWidget({
    super.key,
    required this.serviceName,
    required this.serviceSlug,
    required this.method,
    this.httpClient,
  });

  @override
  State<MethodWidget> createState() => _MethodWidgetState();
}

class _MethodWidgetState extends State<MethodWidget> {
  static const _rejectedLabel = 'Rejected (false)';

  String _result = '';
  int _requestSeq = 0;
  String? _lastSentInput;
  Timer? _repeatWindow;
  final TextEditingController _inputController = TextEditingController();

  @override
  void dispose() {
    _repeatWindow?.cancel();
    _inputController.dispose();
    super.dispose();
  }

  /// Asks the operator before a command marked `confirm` in the system model.
  /// [valueLabel] is null for a method without input.
  Future<bool> _confirm(String? valueLabel) async {
    final service = widget.serviceName;
    final method = widget.method.name;
    final message = switch (valueLabel) {
      null => 'Send $service $method?',
      String label when label.trim().isEmpty => 'Send an empty value to $service $method?',
      _ => 'Send $valueLabel to $service $method?',
    };
    final confirmed = await showDialog<bool>(
      context: context,
      // A quick double tap on the button lands its second tap on the barrier; dismissing there would cancel a
      // parachute or primer command silently. Only CANCEL, SEND or Escape close the dialog.
      barrierDismissible: false,
      builder: (dialogContext) =>
          _ConfirmDialog(service: service, method: method, message: message),
    );
    return confirmed ?? false;
  }

  Future<void> _onSendPressed() async {
    final method = widget.method;
    final input =
        method.control == MethodControl.text ? _inputController.text : null;
    if (method.confirm && !await _confirm(input)) {
      return;
    }
    await _sendRequest(input);
  }

  Future<void> _onOptionPressed(OptionDef option) async {
    final value = option.value.toString();
    if (option.confirm && !await _confirm('${option.label} ($value)')) {
      return;
    }
    await _sendRequest(value);
  }

  Future<void> _sendRequest(String? input) async {
    if (!mounted || _isRepeatTap(input)) {
      return;
    }
    final seq = ++_requestSeq;
    setState(() {
      _result = 'Sending...';
    });

    try {
      final data = await MethodService.sendRequest(
        serviceSlug: widget.serviceSlug,
        methodSlug: widget.method.slug,
        input: input,
        client: widget.httpClient,
      );

      if (!mounted || seq != _requestSeq) {
        return;
      }
      setState(() {
        final result = data['result'];
        _result =
            result == false ? _rejectedLabel : formatDisplayValue(result);
      });
    } catch (e) {
      if (!mounted || seq != _requestSeq) {
        return;
      }
      setState(() {
        _result = _errorLabel(e);
      });
    }
  }

  // The flight software refuses a mode it is already in, so the second tap of a double tap on ABORT came back
  // false and the result read "Rejected (false)" although the first ABORT worked. Only the same value within a
  // double tap's time is ignored: another option (ABORT during LAUNCH) or a deliberate retry of a lost command
  // still goes out, which a guard held until the reply (up to 10 s) would block.
  bool _isRepeatTap(String? input) {
    if (input == _lastSentInput && (_repeatWindow?.isActive ?? false)) {
      return true;
    }
    _lastSentInput = input;
    _repeatWindow?.cancel();
    _repeatWindow = Timer(kDoubleTapTimeout, () {});
    return false;
  }

  ButtonStyle _actionButtonStyle(BuildContext context) {
    return TextButton.styleFrom(
      padding: const EdgeInsets.symmetric(horizontal: 12.0, vertical: 8.0),
      backgroundColor: Theme.of(context).colorScheme.secondary,
      foregroundColor: Colors.white,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(20.0),
      ),
    );
  }

  static String _errorLabel(Object error) {
    if (error is MethodRequestException) {
      if (error.clientNotStarted) {
        return 'Not sent (SOME/IP client failed to start)';
      }
      if (error.notSent) return 'Not sent (ECU offline)';
      if (error.sentNotConfirmed) return 'Sent, not confirmed';
      if (error.sentReplyUnreadable) return 'Sent, reply unreadable';
      if (error.returnCode != null) return 'ECU error: ${error.returnCode}';
      final text = error.error;
      if (text != null) return error.rejected ? 'Rejected: $text' : 'Error: $text';
    }
    return 'Error';
  }

  Widget _buildResultText(String serviceName, String methodName) {
    return Semantics(
      label: '$serviceName $methodName result: $_result',
      excludeSemantics: true,
      child: Text(
        _result,
        key: Key('result-$serviceName-$methodName'),
        style: TextStyle(
          fontSize: 12,
          color: _result == _rejectedLabel ? Colors.red.shade700 : Colors.black54,
        ),
        overflow: TextOverflow.ellipsis,
      ),
    );
  }

  Widget _buildSemanticActionButton({
    required BuildContext context,
    required Key buttonKey,
    required String semanticLabel,
    required String visibleLabel,
    required VoidCallback onPressed,
  }) {
    return TextButton(
      key: buttonKey,
      onPressed: onPressed,
      style: _actionButtonStyle(context),
      child: Semantics(
        label: semanticLabel,
        excludeSemantics: true,
        child: Text(visibleLabel, style: const TextStyle(fontSize: 12)),
      ),
    );
  }

  List<Widget> _buildButtonsControl(
    BuildContext context,
    String serviceName,
    String methodName,
  ) {
    return [
      Wrap(
        spacing: 8,
        runSpacing: 8,
        children: [
          for (final option in widget.method.options)
            _buildSemanticActionButton(
              context: context,
              buttonKey:
                  Key('btn-$serviceName-$methodName-${option.keySuffix}'),
              semanticLabel: '$serviceName $methodName ${option.label}',
              visibleLabel: '${option.label} (${option.value})',
              onPressed: () => _onOptionPressed(option),
            ),
        ],
      ),
      const SizedBox(height: 8),
      _buildResultText(serviceName, methodName),
    ];
  }

  Widget _buildInput(String serviceName, String methodName) {
    return SizedBox(
      height: 34,
      child: Semantics(
        label: '$serviceName $methodName input',
        child: TextField(
          key: Key('input-$serviceName-$methodName'),
          controller: _inputController,
          style: const TextStyle(color: Colors.black, fontSize: 13),
          decoration: InputDecoration(
            hint: ExcludeSemantics(
              child: Text(
                widget.method.inType,
                style: const TextStyle(color: Colors.grey, fontSize: 12),
              ),
            ),
            isDense: true,
            contentPadding: const EdgeInsets.symmetric(
              horizontal: 12.0,
              vertical: 8.0,
            ),
            border: OutlineInputBorder(
              borderRadius: BorderRadius.circular(20.0),
              borderSide: const BorderSide(color: Colors.black26),
            ),
            enabledBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(20.0),
              borderSide: const BorderSide(color: Colors.black26),
            ),
          ),
        ),
      ),
    );
  }

  List<Widget> _buildSendControl(
    BuildContext context,
    String serviceName,
    String methodName,
  ) {
    return [
      if (widget.method.control == MethodControl.text)
        _buildInput(serviceName, methodName),
      const SizedBox(height: 8),
      Row(
        children: [
          _buildSemanticActionButton(
            context: context,
            buttonKey: Key('btn-$serviceName-$methodName-send'),
            semanticLabel: '$serviceName $methodName SEND',
            visibleLabel: 'SEND',
            onPressed: _onSendPressed,
          ),
          const SizedBox(width: 8),
          Expanded(
            child: _buildResultText(serviceName, methodName),
          ),
        ],
      ),
    ];
  }

  @override
  Widget build(BuildContext context) {
    final serviceName = widget.serviceName;
    final methodName = widget.method.name;

    return Container(
      key: Key('method-$serviceName-$methodName'),
      margin: const EdgeInsets.only(bottom: 6),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(8.0),
        boxShadow: const [
          BoxShadow(
            color: Colors.black12,
            blurRadius: 2.0,
            offset: Offset(0, 1),
          ),
        ],
      ),
      padding: const EdgeInsets.all(10),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            methodName,
            style: const TextStyle(
              color: Colors.black87,
              fontSize: 13,
              fontWeight: FontWeight.w600,
            ),
          ),
          const SizedBox(height: 8),
          ...switch (widget.method.control) {
            MethodControl.buttons =>
              _buildButtonsControl(context, serviceName, methodName),
            MethodControl.send ||
            MethodControl.text =>
              _buildSendControl(context, serviceName, methodName),
          },
        ],
      ),
    );
  }
}

/// CANCEL and SEND stay disabled for a double tap's time after the dialog opens: the second tap of a quick double
/// tap on a command button could otherwise land on SEND and fire a parachute or primer command unseen.
class _ConfirmDialog extends StatefulWidget {
  final String service;
  final String method;
  final String message;

  const _ConfirmDialog({
    required this.service,
    required this.method,
    required this.message,
  });

  @override
  State<_ConfirmDialog> createState() => _ConfirmDialogState();
}

class _ConfirmDialogState extends State<_ConfirmDialog> {
  late final Timer _armTimer;
  bool _armed = false;

  @override
  void initState() {
    super.initState();
    _armTimer = Timer(kDoubleTapTimeout, () => setState(() => _armed = true));
  }

  @override
  void dispose() {
    _armTimer.cancel();
    super.dispose();
  }

  VoidCallback? _closeWith(bool confirmed) {
    return _armed ? () => Navigator.of(context).pop(confirmed) : null;
  }

  @override
  Widget build(BuildContext context) {
    final service = widget.service;
    final method = widget.method;
    return AlertDialog(
      key: Key('confirm-$service-$method'),
      title: const Text('Confirm command'),
      content: Text(widget.message),
      actions: [
        TextButton(
          key: Key('confirm-cancel-$service-$method'),
          onPressed: _closeWith(false),
          child: const Text('CANCEL'),
        ),
        TextButton(
          key: Key('confirm-send-$service-$method'),
          onPressed: _closeWith(true),
          child: const Text('SEND'),
        ),
      ],
    );
  }
}
