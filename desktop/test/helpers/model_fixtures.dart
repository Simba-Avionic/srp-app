import 'package:desktop/data/system_model.dart';

/// Small hand-built model objects, so widget tests do not depend on what the
/// generated system definition happens to contain today.
MethodDef makeMethod({
  String name = 'SetLevel',
  String inType = 'uint8',
  String outType = 'bool',
  MethodControl control = MethodControl.text,
  bool confirm = false,
  List<OptionDef> options = const [],
  List<String>? resultFields,
}) {
  return MethodDef(
    name: name,
    slug: name.toLowerCase(),
    inType: inType,
    outType: outType,
    control: control,
    confirm: confirm,
    options: options,
    resultFields: resultFields,
  );
}

/// A struct-input method shaped like FuelService.StartRefueling and
/// EepromService.SetConfig: scalar members and a uint8 byte buffer.
MethodDef makeFormMethod({
  String name = 'SetConfig',
  bool confirm = false,
  String outType = 'bool',
  List<FieldDef> fields = const [
    FieldDef(name: 'key', type: 'uint16', length: null),
    FieldDef(name: 'value', type: 'uint8', length: 4),
  ],
  List<String>? resultFields,
}) {
  return MethodDef(
    name: name,
    slug: name.toLowerCase(),
    inType: 'ConfigEntry',
    outType: outType,
    control: MethodControl.form,
    confirm: confirm,
    options: const [],
    inFields: fields,
    resultFields: resultFields,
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
  List<String>? fields,
  String? unit,
  int? smoothing,
}) {
  return EventDef(
    name: name,
    slug: name.toLowerCase(),
    fields: fields,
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
