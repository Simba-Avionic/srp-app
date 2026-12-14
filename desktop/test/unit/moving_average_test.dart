import 'package:flutter_test/flutter_test.dart';
import 'package:desktop/utils/moving_average.dart';

void main() {
  group('MovingAverage', () {
    test('rejects invalid windowSize <= 0 with ArgumentError', () {
      expect(() => MovingAverage(0), throwsArgumentError);
      expect(() => MovingAverage(-1), throwsArgumentError);
      expect(() => MovingAverage(-40), throwsArgumentError);
    });

    test('window size 1 returns exact latest value with no smoothing', () {
      final ma = MovingAverage(1);
      expect(ma.add(10.0), closeTo(10.0, 1e-9));
      expect(ma.add(25.5), closeTo(25.5, 1e-9));
      expect(ma.add(-4.2), closeTo(-4.2, 1e-9));
    });

    test('window size 3 computes exact sliding window mean and evicts oldest',
        () {
      final ma = MovingAverage(3);
      expect(ma.add(3.0), closeTo(3.0, 1e-9)); // [3] -> 3
      expect(ma.add(6.0), closeTo(4.5, 1e-9)); // [3, 6] -> 4.5
      expect(ma.add(9.0), closeTo(6.0, 1e-9)); // [3, 6, 9] -> 6
      // Evicts 3.0 -> [6, 9, 12] -> 9.0
      expect(ma.add(12.0), closeTo(9.0, 1e-9));
      // Evicts 6.0 -> [9, 12, 0] -> 7.0
      expect(ma.add(0.0), closeTo(7.0, 1e-9));
    });

    test('handles non-dyadic decimals, mixed-sign cancellation, and impulse decay',
        () {
      final ma = MovingAverage(3);
      expect(ma.add(0.1), closeTo(0.1, 1e-12));
      expect(ma.add(0.2), closeTo(0.15, 1e-12));
      expect(ma.add(0.3), closeTo(0.2, 1e-12));

      final mixed = MovingAverage(4);
      expect(mixed.add(-10.3), closeTo(-10.3, 1e-9));
      expect(mixed.add(10.3), closeTo(0.0, 1e-9));
      expect(mixed.add(-5.7), closeTo(-1.9, 1e-9));
      expect(mixed.add(5.7), closeTo(0.0, 1e-9));

      // Impulse decay across window
      final impulse = MovingAverage(4);
      expect(impulse.add(100.0), closeTo(100.0, 1e-9));
      expect(impulse.add(0.0), closeTo(50.0, 1e-9));
      expect(impulse.add(0.0), closeTo(33.333333333, 1e-6));
      expect(impulse.add(0.0), closeTo(25.0, 1e-9));
      expect(impulse.add(0.0), closeTo(0.0, 1e-9));
    });

    test('rejects NaN and Infinity without poisoning accumulated window', () {
      final ma = MovingAverage(40);
      expect(ma.add(10.0), closeTo(10.0, 1e-9));
      expect(ma.add(20.0), closeTo(15.0, 1e-9));

      expect(() => ma.add(double.nan), throwsArgumentError);
      expect(() => ma.add(double.infinity), throwsArgumentError);
      expect(() => ma.add(double.negativeInfinity), throwsArgumentError);

      // Window must remain completely unpoisoned: [10, 20, 30] -> 20.0
      expect(ma.add(30.0), closeTo(20.0, 1e-9));
    });

    test(
        'window size 40 exhibits exact step-response lag and settles at 40 samples',
        () {
      final ma = MovingAverage(40);

      // Prime window with 40 zeros
      for (int i = 0; i < 40; i++) {
        expect(ma.add(0.0), closeTo(0.0, 1e-9));
      }

      // Step input to 100.0: after k samples (1 <= k <= 40), mean must equal (100 * k) / 40
      for (int k = 1; k <= 40; k++) {
        final avg = ma.add(100.0);
        expect(avg, closeTo((100.0 * k) / 40.0, 1e-9));
      }

      // After 40 samples of 100.0, step response has fully settled at 100.0
      expect(ma.add(100.0), closeTo(100.0, 1e-9));
    });

    test('should clear prior samples when reset is called', () {
      // given
      final ma = MovingAverage(40);
      for (int i = 0; i < 40; i++) {
        ma.add(50.0);
      }
      const expected = 0.0;

      // when
      ma.reset();
      final afterReset = ma.add(0.0);

      // then
      expect(afterReset, closeTo(expected, 1e-9));
    });
  });
}
