const double _maxSafeIntDouble = 9007199254740991.0;

double? parseNumericValue(dynamic value) {
  if (value == null) {
    return null;
  }

  if (value is num) {
    final parsed = value.toDouble();
    return parsed.isFinite ? parsed : null;
  }

  final str = value.toString().trim();
  if (str.isEmpty) {
    return null;
  }

  final parsed = double.tryParse(str);
  if (parsed == null || !parsed.isFinite) {
    return null;
  }
  return parsed;
}

String formatDisplayValue(dynamic value) {
  if (value == null) {
    return '-';
  }

  if (value is int) {
    return value.toString();
  }

  if (value is double) {
    return _formatFloatingPoint(value);
  }

  if (value is num) {
    return _formatFloatingPoint(value.toDouble());
  }

  final str = value.toString().trim();
  if (str.isEmpty) {
    return str;
  }

  final parsed = double.tryParse(str);
  if (parsed != null) {
    if (!parsed.isFinite) {
      return '-';
    }
    if (_looksLikeFloatingPoint(str, parsed)) {
      return _formatFloatingPoint(parsed);
    }
  }

  return str;
}

bool _looksLikeFloatingPoint(String raw, double parsed) {
  if (raw.contains('.') || raw.toLowerCase().contains('e')) {
    return true;
  }
  return parsed % 1 != 0;
}

String _formatFloatingPoint(double value) {
  if (!value.isFinite) {
    return '-';
  }
  if (value == 0) {
    return '0';
  }
  if (value % 1 == 0) {
    if (value.abs() <= _maxSafeIntDouble) {
      return value.toInt().toString();
    }
    return value.toString();
  }
  final formatted = value.toStringAsFixed(2);
  return formatted == '-0.00' ? '0.00' : formatted;
}

/// How many leading values of an array member a struct shows before its length.
const int shownArrayValues = 8;

/// A struct the backend sent as a list of values in definition order, shown as
/// `name: value` pairs. Values are shown as received, unrounded; an array member
/// shows its first [shownValues] values and how many it has, or all of them
/// when [shownValues] is null.
String formatStructValue(
  List<String> fields,
  List<dynamic> values, {
  String missing = '-',
  int? shownValues = shownArrayValues,
}) {
  return [
    for (var i = 0; i < fields.length; i++)
      '${fields[i]}: ${_formatMember(values[i], missing, shownValues)}',
  ].join(', ');
}

String _formatMember(dynamic value, String missing, int? shownValues) {
  if (value == null) {
    return missing;
  }
  if (value is List) {
    final limit = shownValues ?? value.length;
    final shown = value.take(limit).map((item) => item ?? missing).join(', ');
    return value.length > limit
        ? '[$shown, … (${value.length} values)]'
        : '[$shown]';
  }
  return '$value';
}
