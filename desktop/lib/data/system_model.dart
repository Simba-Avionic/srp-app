enum MethodControl { send, buttons, text, form }

class OptionDef {
  final String label;
  final num value;
  final bool confirm;

  const OptionDef({required this.label, required this.value, required this.confirm});

  String get keySuffix => label.toLowerCase().replaceAll(' ', '-');
}

/// One member of a struct input. [length] is set for a fixed-length array of [type].
class FieldDef {
  final String name;
  final String type;
  final int? length;

  const FieldDef({required this.name, required this.type, required this.length});
}

class MethodDef {
  final String name;
  final String slug;
  final String inType;
  final String outType;
  final MethodControl control;
  final bool confirm;
  final List<OptionDef> options;

  /// The struct members a [MethodControl.form] asks for, in definition order.
  final List<FieldDef> inFields;

  /// Field names of a struct result, which the backend sends as a list of values.
  final List<String>? resultFields;

  const MethodDef({
    required this.name,
    required this.slug,
    required this.inType,
    required this.outType,
    required this.control,
    required this.confirm,
    required this.options,
    this.inFields = const [],
    this.resultFields,
  });
}

class EventDef {
  final String name;
  final String slug;
  final List<String>? fields;
  final String? unit;
  final int? smoothing;

  const EventDef({
    required this.name,
    required this.slug,
    required this.fields,
    required this.unit,
    required this.smoothing,
  });
}

class ServiceDef {
  final String name;
  final String slug;
  final int id;
  final List<MethodDef> methods;
  final List<EventDef> events;

  const ServiceDef({
    required this.name,
    required this.slug,
    required this.id,
    required this.methods,
    required this.events,
  });
}
