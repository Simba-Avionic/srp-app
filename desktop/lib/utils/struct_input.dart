import 'package:desktop/data/system_model.dart';

/// The element type whose arrays are byte buffers: they also take `0x` hex,
/// and values left out at the end are sent as 0. A blank one is an error, so
/// pressing SEND on an empty form cannot write a buffer of zeros.
const String byteType = 'uint8';

const String _hexPrefix = '0x';
const String _arraySeparator = ',';
const String _fillValue = '0';
const int _hexDigitsPerByte = 2;
const int _hexRadix = 16;

final RegExp _integerText = RegExp(r'^-?[0-9]+$');
// The same forms the backend accepts (proxy/app/codec.py FLOAT_TEXT).
final RegExp _floatText =
    RegExp(r'^-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?$');
final RegExp _hexText = RegExp(r'^(?:[0-9a-fA-F]{2})*$');
const Set<String> _boolText = {'true', 'false', '0', '1'};
const double _float32Max = 3.4028234663852886e38;

final Map<String, (BigInt, BigInt)> _integerRanges = {
  'uint8': (BigInt.zero, BigInt.from(255)),
  'uint16': (BigInt.zero, BigInt.from(65535)),
  'uint32': (BigInt.zero, BigInt.parse('4294967295')),
  'uint64': (BigInt.zero, BigInt.parse('18446744073709551615')),
  'int8': (BigInt.from(-128), BigInt.from(127)),
  'int16': (BigInt.from(-32768), BigInt.from(32767)),
  'int32': (BigInt.parse('-2147483648'), BigInt.parse('2147483647')),
  'int64': (
    BigInt.parse('-9223372036854775808'),
    BigInt.parse('9223372036854775807'),
  ),
};

/// The hint under a form field: its type, and for an array how to write it.
String fieldHint(FieldDef field) {
  final length = field.length;
  if (length == null) {
    return field.type;
  }
  if (field.type == byteType) {
    return '${field.type}[$length]: 1 to $length values, comma-separated or 0x hex; the rest are 0';
  }
  return '${field.type}[$length]: $length comma-separated values';
}

/// Turns one form field into what the backend takes: the trimmed text for a
/// scalar member, a list of texts for an array. Values stay text, as the other
/// controls send them, so a 64-bit integer is not rounded on the web.
/// Throws a [FormatException] whose message names the field.
Object parseFieldInput(FieldDef field, String text) {
  final length = field.length;
  if (length == null) {
    return _checkedValue(field.type, text.trim(), field.name);
  }
  final values = _arrayValues(field, text.trim());
  final isBytes = field.type == byteType;
  if (values.length > length ||
      values.isEmpty ||
      (values.length < length && !isBytes)) {
    throw FormatException(
      '${field.name}: needs ${isBytes ? '1 to' : 'exactly'} '
      '$length values, got ${values.length}',
    );
  }
  return [
    for (var i = 0; i < values.length; i++)
      _checkedValue(field.type, values[i], '${field.name}[$i]'),
    for (var i = values.length; i < length; i++) _fillValue,
  ];
}

List<String> _arrayValues(FieldDef field, String text) {
  if (text.isEmpty) {
    return const [];
  }
  if (field.type == byteType && text.toLowerCase().startsWith(_hexPrefix)) {
    final digits = text.substring(_hexPrefix.length).replaceAll(' ', '');
    if (!_hexText.hasMatch(digits)) {
      throw FormatException(
        '${field.name}: hex needs two digits per byte, got $text',
      );
    }
    return [
      for (var i = 0; i < digits.length; i += _hexDigitsPerByte)
        int.parse(
          digits.substring(i, i + _hexDigitsPerByte),
          radix: _hexRadix,
        ).toString(),
    ];
  }
  return [for (final item in text.split(_arraySeparator)) item.trim()];
}

String _checkedValue(String type, String text, String where) {
  final range = _integerRanges[type];
  if (range != null) {
    final number = _integerText.hasMatch(text) ? BigInt.parse(text) : null;
    if (number == null || number < range.$1 || number > range.$2) {
      throw FormatException('$where: not a $type (${range.$1} to ${range.$2})');
    }
    return text;
  }
  if (type == 'float32' || type == 'float64') {
    final number = _floatText.hasMatch(text) ? double.parse(text) : null;
    final limit = type == 'float32' ? _float32Max : double.maxFinite;
    if (number == null || !number.isFinite || number.abs() > limit) {
      throw FormatException('$where: not a $type');
    }
    return text;
  }
  if (type == 'bool') {
    if (!_boolText.contains(text)) {
      throw FormatException('$where: not a bool (true, false, 0 or 1)');
    }
    return text;
  }
  throw FormatException('$where: type $type is not supported');
}
