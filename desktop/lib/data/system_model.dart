enum MethodControl { send, buttons, text }

class OptionDef {
  final String label;
  final num value;
  final bool confirm;

  const OptionDef({required this.label, required this.value, required this.confirm});

  String get keySuffix => label.toLowerCase().replaceAll(' ', '-');
}

class MethodDef {
  final String name;
  final String slug;
  final String inType;
  final MethodControl control;
  final bool confirm;
  final List<OptionDef> options;

  const MethodDef({
    required this.name,
    required this.slug,
    required this.inType,
    required this.control,
    required this.confirm,
    required this.options,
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
