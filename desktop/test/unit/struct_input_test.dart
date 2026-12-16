import 'package:flutter_test/flutter_test.dart';
import 'package:desktop/data/system_model.dart';
import 'package:desktop/utils/struct_input.dart';

const _bytes = FieldDef(name: 'value', type: 'uint8', length: 4);
const _floats = FieldDef(name: 'gains', type: 'float32', length: 2);

String _error(FieldDef field, String text) {
  try {
    parseFieldInput(field, text);
  } on FormatException catch (error) {
    return error.message;
  }
  return 'no error';
}

void main() {
  group('parseFieldInput', () {
    test('should keep the trimmed text when a scalar member fits its type', () {
      // given
      const field = FieldDef(name: 'timestamp', type: 'int64', length: null);
      const expected = '-9223372036854775808';

      // when
      final value = parseFieldInput(field, ' -9223372036854775808 ');

      // then
      expect(value, expected);
    });

    test('should fill a byte buffer with zeros when fewer values are given', () {
      // given
      const expected = ['1', '2', '0', '0'];

      // when
      final value = parseFieldInput(_bytes, '1, 2');

      // then
      expect(value, expected);
    });

    test('should read a byte buffer as bytes when it is written as 0x hex', () {
      // given
      const expected = ['222', '173', '190', '0'];

      // when
      final value = parseFieldInput(_bytes, '0xDEAD be');

      // then
      expect(value, expected);
    });

    test('should refuse a byte buffer when it is left blank', () {
      // given
      const expected = 'value: needs 1 to 4 values, got 0';

      // when
      final message = _error(_bytes, '  ');

      // then
      expect(message, expected);
    });

    test('should name the field when the input breaks a rule', () {
      // given
      const cases = {
        'value: needs 1 to 4 values, got 5': (_bytes, '1,2,3,4,5'),
        'value: hex needs two digits per byte, got 0xabc': (_bytes, '0xabc'),
        'value[1]: not a uint8 (0 to 255)': (_bytes, '1, -1'),
        'gains: needs exactly 2 values, got 1': (_floats, '1.5'),
        'gains[0]: not a float32': (_floats, '1e39, 1'),
        'tank_id: not a uint8 (0 to 255)': (FieldDef(name: 'tank_id', type: 'uint8', length: null), ''),
        'armed: not a bool (true, false, 0 or 1)': (FieldDef(name: 'armed', type: 'bool', length: null), 'yes'),
      };
      final expected = cases.keys.toList();

      // when
      final messages = [for (final (field, text) in cases.values) _error(field, text)];

      // then
      expect(messages, expected);
    });
  });
}
