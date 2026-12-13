import 'package:flutter_test/flutter_test.dart';
import 'package:desktop/data/system_model.dart';
import 'package:desktop/generated/system.g.dart';

void main() {
  test('generated services are non-empty, ordered by id, and slugs are lowercase names', () {
    expect(serviceDefinitions, isNotEmpty);

    final ids = serviceDefinitions.map((s) => s.id).toList();
    expect(ids, [...ids]..sort());

    for (final service in serviceDefinitions) {
      expect(service.slug, service.name.toLowerCase());
      for (final method in service.methods) {
        expect(method.slug, method.name.toLowerCase());
      }
      for (final event in service.events) {
        expect(event.slug, event.name.toLowerCase());
      }
    }
  });

  test('option key suffix is the label lowercased with spaces as dashes', () {
    const option = OptionDef(label: 'FULL OPEN', value: 3, confirm: false);

    expect(option.keySuffix, 'full-open');
  });
}
