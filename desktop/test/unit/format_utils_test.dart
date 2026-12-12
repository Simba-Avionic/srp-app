import 'package:flutter_test/flutter_test.dart';
import 'package:desktop/utils/format_utils.dart';

void main() {
  group('parseNumericValue', () {
    test('returns null for null and empty/whitespace strings', () {
      expect(parseNumericValue(null), isNull);
      expect(parseNumericValue(''), isNull);
      expect(parseNumericValue('   '), isNull);
    });

    test('parses ints, doubles, and negative numbers', () {
      expect(parseNumericValue(0), 0.0);
      expect(parseNumericValue(42), 42.0);
      expect(parseNumericValue(-17), -17.0);
      expect(parseNumericValue(3.14159), closeTo(3.14159, 1e-9));
      expect(parseNumericValue(-0.005), closeTo(-0.005, 1e-9));
    });

    test('parses numeric strings including scientific notation and whitespace',
        () {
      expect(parseNumericValue('123'), 123.0);
      expect(parseNumericValue('  -45.67  '), closeTo(-45.67, 1e-9));
      expect(parseNumericValue('1.5e3'), 1500.0);
      expect(parseNumericValue('2.5E-2'), closeTo(0.025, 1e-9));
      expect(parseNumericValue('-3e2'), -300.0);
    });

    test('rejects NaN and Infinity as both doubles and strings', () {
      expect(parseNumericValue(double.nan), isNull);
      expect(parseNumericValue(double.infinity), isNull);
      expect(parseNumericValue(double.negativeInfinity), isNull);
      expect(parseNumericValue('NaN'), isNull);
      expect(parseNumericValue('Infinity'), isNull);
      expect(parseNumericValue('-Infinity'), isNull);
      expect(parseNumericValue('  NaN  '), isNull);
    });

    test('returns null for non-numeric strings, bools, and lists', () {
      expect(parseNumericValue('abc'), isNull);
      expect(parseNumericValue('12.34bar'), isNull);
      expect(parseNumericValue(true), isNull);
      expect(parseNumericValue(false), isNull);
      expect(parseNumericValue([1, 2]), isNull);
    });
  });

  group('formatDisplayValue', () {
    test('formats null as dash and empty string as empty', () {
      expect(formatDisplayValue(null), '-');
      expect(formatDisplayValue(''), '');
      expect(formatDisplayValue('   '), '');
    });

    test('formats integers without decimals', () {
      expect(formatDisplayValue(0), '0');
      expect(formatDisplayValue(1), '1');
      expect(formatDisplayValue(-42), '-42');
      expect(formatDisplayValue(64), '64');
    });

    test('formats doubles with 2 decimal places or integer if whole', () {
      expect(formatDisplayValue(10.0), '10');
      expect(formatDisplayValue(-5.0), '-5');
      expect(formatDisplayValue(-0.0), '0');
      expect(formatDisplayValue(-0.001), '0.00');
      expect(formatDisplayValue(3.14159), '3.14');
      expect(formatDisplayValue(3.146), '3.15');
      expect(formatDisplayValue(-0.125), '-0.13');
      expect(formatDisplayValue(0.1), '0.10');
    });

    test('formats non-finite values safely as dash and avoids int64 overflow',
        () {
      expect(formatDisplayValue(double.nan), '-');
      expect(formatDisplayValue(double.infinity), '-');
      expect(formatDisplayValue(double.negativeInfinity), '-');
      expect(formatDisplayValue('NaN'), '-');
      expect(formatDisplayValue('Infinity'), '-');
      expect(formatDisplayValue('-Infinity'), '-');

      // Large magnitude double >= 2^63 must not overflow to 9223372036854775807
      final largeFormatted = formatDisplayValue(1e25);
      expect(largeFormatted, isNot('9223372036854775807'));
      expect(largeFormatted, contains('e+25'));
    });

    test('formats numeric strings and scientific notation', () {
      expect(formatDisplayValue('42'), '42');
      expect(formatDisplayValue('42.0'), '42');
      expect(formatDisplayValue('  12.345  '), '12.35');
      expect(formatDisplayValue('-7.5'), '-7.50');
      expect(formatDisplayValue('1.234e2'), '123.40');
      expect(formatDisplayValue('1e3'), '1000');
      expect(formatDisplayValue('5e-3'), '0.01');
      expect(formatDisplayValue('1e-4'), '0.00');
    });

    test('preserves non-numeric strings, bools, and lists', () {
      expect(formatDisplayValue('ARM'), 'ARM');
      expect(formatDisplayValue('  OK  '), 'OK');
      expect(formatDisplayValue(true), 'true');
      expect(formatDisplayValue(false), 'false');
      expect(formatDisplayValue([1, 2, 3]), '[1, 2, 3]');
    });
  });
}
