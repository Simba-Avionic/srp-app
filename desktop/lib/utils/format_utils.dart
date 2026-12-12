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
