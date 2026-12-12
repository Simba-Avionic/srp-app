import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:desktop/services/method_service.dart';
import 'package:desktop/utils/format_utils.dart';

class MethodWidget extends StatefulWidget {
  final String methodName;
  final int methodId;
  final String inType;
  final String namespace;
  final String? serviceName;
  final http.Client? httpClient;

  const MethodWidget({
    super.key,
    required this.methodName,
    required this.methodId,
    required this.inType,
    required this.namespace,
    this.serviceName,
    this.httpClient,
  });

  @override
  State<MethodWidget> createState() => _MethodWidgetState();
}

class _MethodWidgetState extends State<MethodWidget> {
  String _result = '';
  int _requestSeq = 0;
  final TextEditingController _inputController = TextEditingController();

  String get _serviceLabel => widget.serviceName ?? widget.namespace;

  bool get _isValveMethod => widget.methodName.contains('Valve');

  bool get _isSetModeMethod => widget.methodName == 'SetMode';

  static const _modeOptions = [
    ['DISARM', '1'],
    ['ARM', '2'],
    ['LAUNCH', '3'],
    ['ABORT', '64'],
  ];

  @override
  void dispose() {
    _inputController.dispose();
    super.dispose();
  }

  Future<void> _sendRequest([String? input]) async {
    final seq = ++_requestSeq;
    setState(() {
      _result = 'Sending...';
    });

    try {
      final data = await MethodService.sendRequest(
        namespace: widget.namespace,
        methodName: widget.methodName,
        inType: widget.inType,
        input: input ?? _inputController.text,
        client: widget.httpClient,
      );

      if (!mounted || seq != _requestSeq) {
        return;
      }
      setState(() {
        _result = formatDisplayValue(data['result']);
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
      if (error.notSent) return 'Not sent (ECU offline)';
      if (error.sentNotConfirmed) return 'Sent, not confirmed';
    }
    return 'Error';
  }

  Widget _buildResultText(String serviceLabel, String methodName) {
    return Semantics(
      label: '$serviceLabel $methodName result: $_result',
      excludeSemantics: true,
      child: Text(
        _result,
        key: Key('result-$serviceLabel-$methodName'),
        style: const TextStyle(fontSize: 12, color: Colors.black54),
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

  @override
  Widget build(BuildContext context) {
    final serviceLabel = _serviceLabel;
    final methodName = widget.methodName;

    return Container(
      key: Key('method-$serviceLabel-$methodName'),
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
          if (_isValveMethod && widget.inType != "void") ...[
            Wrap(
              spacing: 8,
              runSpacing: 8,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                _buildSemanticActionButton(
                  context: context,
                  buttonKey: Key('btn-$serviceLabel-$methodName-open'),
                  semanticLabel: '$serviceLabel $methodName OPEN',
                  visibleLabel: 'OPEN (1)',
                  onPressed: () => _sendRequest('1'),
                ),
                _buildSemanticActionButton(
                  context: context,
                  buttonKey: Key('btn-$serviceLabel-$methodName-close'),
                  semanticLabel: '$serviceLabel $methodName CLOSE',
                  visibleLabel: 'CLOSE (0)',
                  onPressed: () => _sendRequest('0'),
                ),
                _buildResultText(serviceLabel, methodName),
              ],
            ),
          ] else if (_isSetModeMethod && widget.inType != "void") ...[
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                for (final mode in _modeOptions)
                  _buildSemanticActionButton(
                    context: context,
                    buttonKey: Key(
                      'btn-$serviceLabel-$methodName-${mode[0].toLowerCase()}',
                    ),
                    semanticLabel: '$serviceLabel $methodName ${mode[0]}',
                    visibleLabel: '${mode[0]} (${mode[1]})',
                    onPressed: () => _sendRequest(mode[1]),
                  ),
              ],
            ),
            const SizedBox(height: 8),
            _buildResultText(serviceLabel, methodName),
          ] else ...[
            if (widget.inType != "void")
              SizedBox(
                height: 34,
                child: Semantics(
                  label: '$serviceLabel $methodName input',
                  child: TextField(
                    key: Key('input-$serviceLabel-$methodName'),
                    controller: _inputController,
                    style: const TextStyle(color: Colors.black, fontSize: 13),
                    decoration: InputDecoration(
                      hint: ExcludeSemantics(
                        child: Text(
                          widget.inType,
                          style:
                              const TextStyle(color: Colors.grey, fontSize: 12),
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
              ),
            const SizedBox(height: 8),
            Row(
              children: [
                _buildSemanticActionButton(
                  context: context,
                  buttonKey: Key('btn-$serviceLabel-$methodName-send'),
                  semanticLabel: '$serviceLabel $methodName SEND',
                  visibleLabel: 'SEND',
                  onPressed: () => _sendRequest(),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: _buildResultText(serviceLabel, methodName),
                ),
              ],
            ),
          ],
        ],
      ),
    );
  }
}
