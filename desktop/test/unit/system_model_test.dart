import 'package:flutter_test/flutter_test.dart';
import 'package:desktop/data/system_model.dart';
import 'package:desktop/generated/system.g.dart';

void main() {
  test('should list services ordered by id when the system definition is generated', () {
    // given
    final expected = [for (final service in serviceDefinitions) service.id]..sort();

    // when
    final ids = [for (final service in serviceDefinitions) service.id];

    // then
    expect(ids, expected);
  });

  test('should use the lowercase name as slug when the system definition is generated', () {
    // given
    final expected = [
      for (final service in serviceDefinitions) ...[
        service.name.toLowerCase(),
        for (final method in service.methods) method.name.toLowerCase(),
        for (final event in service.events) event.name.toLowerCase(),
      ],
    ];

    // when
    final slugs = [
      for (final service in serviceDefinitions) ...[
        service.slug,
        for (final method in service.methods) method.slug,
        for (final event in service.events) event.slug,
      ],
    ];

    // then
    expect(slugs, expected);
  });

  test('should lowercase the label and turn spaces into dashes when building the option key suffix', () {
    // given
    const option = OptionDef(label: 'FULL OPEN', value: 3, confirm: false);
    const expected = 'full-open';

    // when
    final keySuffix = option.keySuffix;

    // then
    expect(keySuffix, expected);
  });
}
