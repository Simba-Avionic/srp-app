class MovingAverage {
  final int windowSize;
  final List<double> _values = [];

  MovingAverage(this.windowSize) {
    if (windowSize <= 0) {
      throw ArgumentError.value(
        windowSize,
        'windowSize',
        'Must be greater than 0',
      );
    }
  }

  double add(double value) {
    if (!value.isFinite) {
      throw ArgumentError.value(
        value,
        'value',
        'Must be a finite number (not NaN or Infinity)',
      );
    }
    _values.add(value);
    if (_values.length > windowSize) {
      _values.removeAt(0);
    }
    return _values.reduce((a, b) => a + b) / _values.length;
  }

  void reset() {
    _values.clear();
  }
}
