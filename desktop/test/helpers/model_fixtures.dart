import 'package:desktop/data/system_model.dart';

/// Small hand-built model objects, so widget tests do not depend on what the
/// generated system definition happens to contain today.
MethodDef makeMethod({
  String name = 'SetLevel',
  String inType = 'uint8',
  MethodControl control = MethodControl.text,
  bool confirm = false,
  List<OptionDef> options = const [],
}) {
  return MethodDef(
    name: name,
    slug: name.toLowerCase(),
    id: 1,
    inType: inType,
    outType: 'bool',
    control: control,
    confirm: confirm,
    options: options,
  );
}

MethodDef makeButtonsMethod({
  String name = 'SetLevel',
  List<OptionDef> options = const [
    OptionDef(label: 'LOW', value: 1, confirm: false),
    OptionDef(label: 'HIGH', value: 2, confirm: false),
  ],
}) {
  return makeMethod(
    name: name,
    control: MethodControl.buttons,
    options: options,
  );
}

MethodDef makeVoidMethod({String name = 'Reset', bool confirm = false}) {
  return makeMethod(
    name: name,
    inType: 'void',
    control: MethodControl.send,
    confirm: confirm,
  );
}

EventDef makeEvent({
  String name = 'levelEvent',
  String type = 'int16',
  List<String>? fields,
  String? unit,
  int? smoothing,
}) {
  return EventDef(
    name: name,
    slug: name.toLowerCase(),
    id: 32769,
    type: type,
    fields: fields,
    divisor: null,
    unit: unit,
    smoothing: smoothing,
  );
}

ServiceDef makeService({
  String name = 'TankService',
  int id = 600,
  List<MethodDef> methods = const [],
  List<EventDef> events = const [],
}) {
  return ServiceDef(
    name: name,
    slug: name.toLowerCase(),
    id: id,
    methods: methods,
    events: events,
  );
}
