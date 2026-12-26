import 'dart:async';
import 'dart:convert';

import 'package:flutter/gestures.dart' show kDoubleTapTimeout;
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:desktop/data/system_model.dart';
import 'package:desktop/services/method_service.dart';
import 'package:desktop/utils/format_utils.dart';
import 'package:desktop/utils/struct_input.dart';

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
  static const _doneLabel = 'Done';

  String _result = '';

  /// The whole struct result when [_result] shortens an array, shown on request.
  String? _fullResult;
  int _requestSeq = 0;
  String? _lastSentInput;
  Timer? _repeatWindow;
  final TextEditingController _inputController = TextEditingController();
  late final Map<String, TextEditingController> _fieldControllers = {
    for (final field in widget.method.inFields)
      field.name: TextEditingController(),
  };
  Map<String, String> _fieldErrors = const {};

  @override
  void dispose() {
    _repeatWindow?.cancel();
    _inputController.dispose();
    for (final controller in _fieldControllers.values) {
      controller.dispose();
    }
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
    if (method.control == MethodControl.form) {
      await _onFormSendPressed();
      return;
    }
    final input =
        method.control == MethodControl.text ? _inputController.text : null;
    if (method.confirm && !await _confirm(input)) {
      return;
    }
    await _sendRequest(input);
  }

  /// Checks every field before anything is sent, and shows each error at its field.
  Future<void> _onFormSendPressed() async {
    final fields = widget.method.inFields;
    final value = <String, Object>{};
    final errors = <String, String>{};
    for (final field in fields) {
      try {
        value[field.name] =
            parseFieldInput(field, _fieldControllers[field.name]!.text);
      } on FormatException catch (error) {
        errors[field.name] = error.message;
      }
    }
    setState(() {
      _fieldErrors = errors;
    });
    if (errors.isNotEmpty) {
      return;
    }
    final label = formatStructValue(
      [for (final field in fields) field.name],
      [for (final field in fields) value[field.name]],
    );
    if (widget.method.confirm && !await _confirm('{$label}')) {
      return;
    }
    await _sendRequest(value);
  }

  Future<void> _onOptionPressed(OptionDef option) async {
    final value = option.value.toString();
    if (option.confirm && !await _confirm('${option.label} ($value)')) {
      return;
    }
    await _sendRequest(value);
  }

  Future<void> _sendRequest(Object? input) async {
    if (!mounted || _isRepeatTap(input)) {
      return;
    }
    final seq = ++_requestSeq;
    setState(() {
      _result = 'Sending...';
      _fullResult = null;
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
        _result = _formatResult(result);
        _fullResult = _formatFullResult(result);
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
  bool _isRepeatTap(Object? input) {
    // Encoded, because two maps with the same struct members are not equal in Dart.
    final sentInput = json.encode(input);
    if (sentInput == _lastSentInput && (_repeatWindow?.isActive ?? false)) {
      return true;
    }
    _lastSentInput = sentInput;
    _repeatWindow?.cancel();
    _repeatWindow = Timer(kDoubleTapTimeout, () {});
    return false;
  }

  String _formatResult(dynamic result) {
    if (widget.method.outType == 'void') {
      return _doneLabel;
    }
    if (result == false) {
      return _rejectedLabel;
    }
    final fields = widget.method.resultFields;
    if (fields != null && result is List && result.length == fields.length) {
      return formatStructValue(fields, result);
    }
    return formatDisplayValue(result);
  }

  String? _formatFullResult(dynamic result) {
    final fields = widget.method.resultFields;
    if (fields == null || result is! List || result.length != fields.length) {
      return null;
    }
    final full = formatStructValue(fields, result, shownValues: null);
    return full == _result ? null : full;
  }

  Future<void> _showFullResult(String serviceName, String methodName) {
    return showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        key: Key('result-dialog-$serviceName-$methodName'),
        title: Text('$serviceName $methodName result'),
        content: SingleChildScrollView(
          child: SelectableText(
            _fullResult ?? '',
            key: Key('result-full-$serviceName-$methodName'),
          ),
        ),
        actions: [
          TextButton(
            key: Key('result-close-$serviceName-$methodName'),
            onPressed: () => Navigator.of(dialogContext).pop(),
            child: const Text('CLOSE'),
          ),
        ],
      ),
    );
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

  /// The result line, with an ALL button when it shortens an array.
  Widget _buildResult(String serviceName, String methodName) {
    final text = _buildResultText(serviceName, methodName);
    if (_fullResult == null) {
      return text;
    }
    return Row(
      children: [
        Expanded(child: text),
        TextButton(
          key: Key('result-all-$serviceName-$methodName'),
          onPressed: () => _showFullResult(serviceName, methodName),
          child: Semantics(
            label: '$serviceName $methodName show the whole result',
            excludeSemantics: true,
            child: const Text('ALL', style: TextStyle(fontSize: 12)),
          ),
        ),
      ],
    );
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
      _buildResult(serviceName, methodName),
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

  Widget _buildFieldInput(
    String serviceName,
    String methodName,
    FieldDef field,
  ) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Semantics(
        label: '$serviceName $methodName ${field.name} input',
        child: TextField(
          key: Key('input-$serviceName-$methodName-${field.name}'),
          controller: _fieldControllers[field.name],
          style: const TextStyle(color: Colors.black, fontSize: 13),
          decoration: InputDecoration(
            labelText: field.name,
            helperText: fieldHint(field),
            errorText: _fieldErrors[field.name],
            isDense: true,
            border: const OutlineInputBorder(),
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
      if (widget.method.control == MethodControl.form)
        for (final field in widget.method.inFields)
          _buildFieldInput(serviceName, methodName, field),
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
            child: _buildResult(serviceName, methodName),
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
            MethodControl.text ||
            MethodControl.form =>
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
